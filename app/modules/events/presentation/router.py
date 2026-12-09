"""GET /api/events: notificaciones del servidor (Server-Sent Events).

Sustituye el sondeo de pedidos cada 15 s (retroalimentación del profesor del
02/12 y NG-18): el navegador abre UNA conexión y el servidor le envía un evento
solo cuando algo cambia. Contrato acordado con el frontend:

- Authorization: Bearer <token> (se lee con fetch en streaming; el token nunca
  va en la URL). Token inválido o cuenta inactiva: 401 antes de abrir el stream.
- Al conectar: ``retry: 5000`` y ``event: conectado``. Cada 20 s ``: ping``
  (el router de Heroku corta a los 55 s sin datos).
- ``event: pedido`` {id_pedido, estado, accion: creado|actualizado|cancelado|estado},
  solo con el permiso orders.view.
- ``event: comparacion`` {id, estado}, solo al dueño de la comparación y con
  optimization.view.
- ``event: inventario`` {tipo: plancha|retazo, id, accion}, con inventory.view.
- ``event: resync`` si el cliente se quedó atrás: debe recargar sus listas.
- La conexión se cierra al vencer el token o a los 15 min; el navegador se
  reconecta solo (vuelve a validar la cuenta y sus permisos).

La autenticación abre y cierra su propia sesión de base antes de transmitir:
una conexión SSE abierta nunca retiene una conexión del pool.
"""
import asyncio
import json
import os
import time
from dataclasses import dataclass

import jwt
from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import StreamingResponse

from app.shared.security import decode_access_token
from ..application.broker import EventBroker, ServerEvent, TooManyStreams

router = APIRouter(prefix="/api/events", tags=["Notificaciones"])

PING_SECONDS = 20
RETRY_MILLISECONDS = 5000
CHANNEL_PERMISSIONS = {"pedido": "orders.view", "comparacion": "optimization.view", "inventario": "inventory.view"}


def _max_stream_seconds() -> int:
    raw = os.getenv("NEWGLASS_EVENTS_MAX_SECONDS", "900").strip() or "900"
    value = int(raw)
    if not 60 <= value <= 3600:
        raise RuntimeError("NEWGLASS_EVENTS_MAX_SECONDS debe estar entre 60 y 3600.")
    return value


@dataclass(frozen=True)
class EventSession:
    user_id: int
    permissions: frozenset[str]
    expires_at: float  # Epoch seconds of the token's exp claim.


def _unauthorized(message: str) -> HTTPException:
    return HTTPException(status.HTTP_401_UNAUTHORIZED, message, headers={"WWW-Authenticate": "Bearer"})


def authorize_with_database(token: str) -> EventSession:
    """Valida token y cuenta con una sesión propia que se cierra al terminar."""
    from app.modules.authentication.application.use_cases import get_active_user
    from app.modules.authentication.domain.errors import SessionNotValidError
    from app.modules.authentication.infrastructure.sqlalchemy_permission_reader import SqlAlchemyPermissionReader
    from app.modules.authentication.infrastructure.sqlalchemy_user_reader import SqlAlchemyUserReader
    from app.shared.database import SessionLocal

    payload = _decode(token)
    with SessionLocal() as db:
        try:
            user = get_active_user(int(payload["sub"]), user_reader=SqlAlchemyUserReader(db),
                                   session_version=payload["sv"])
        except SessionNotValidError:
            raise _unauthorized("La cuenta no existe o está desactivada.")
        permissions = SqlAlchemyPermissionReader(db).permissions_for_role(user.role)
    return EventSession(user_id=user.user_id, permissions=frozenset(permissions), expires_at=float(payload["exp"]))


def _decode(token: str) -> dict:
    try:
        return decode_access_token(token)
    except jwt.ExpiredSignatureError:
        raise _unauthorized("Tu sesión expiró. Inicia sesión otra vez.")
    except jwt.InvalidTokenError:
        raise _unauthorized("Sesión no válida. Inicia sesión otra vez.")


def get_event_authorizer():
    return authorize_with_database


_broker: EventBroker | None = None


def get_event_broker() -> EventBroker:
    global _broker
    if _broker is None:
        from ..infrastructure.postgres_source import PostgresEventSource
        _broker = EventBroker(PostgresEventSource)
    return _broker


def _filter(session: EventSession):
    def accepts(event: ServerEvent) -> bool:
        if event.channel == "resync":
            return True
        needed = CHANNEL_PERMISSIONS.get(event.channel)
        if needed is None or needed not in session.permissions:
            return False
        if event.channel == "comparacion":
            return event.data.get("id_usuario") == session.user_id
        return True
    return accepts


def _public(event: ServerEvent) -> dict:
    if event.channel == "comparacion":
        return {"id": event.data.get("id"), "estado": event.data.get("estado")}
    return dict(event.data)


def format_event(event: ServerEvent) -> str:
    lines = []
    if event.event_id is not None:
        lines.append(f"id: {event.event_id}")
    lines.append(f"event: {event.channel}")
    lines.append("data: " + json.dumps(_public(event), ensure_ascii=False, separators=(",", ":")))
    return "\n".join(lines) + "\n\n"


@router.get("", summary="Notificaciones del servidor (Server-Sent Events)",
            responses={401: {"description": "Sin sesión válida"},
                       429: {"description": "Demasiadas conexiones abiertas"}})
async def events(request: Request, authorizer=Depends(get_event_authorizer),
                 broker: EventBroker = Depends(get_event_broker)):
    header = request.headers.get("authorization", "")
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise _unauthorized("Debes iniciar sesión.")
    session = await asyncio.to_thread(authorizer, token.strip())
    try:
        subscription = broker.subscribe(session.user_id, _filter(session))
    except TooManyStreams as error:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, str(error), headers={"Retry-After": "30"})

    deadline = min(session.expires_at, time.time() + _max_stream_seconds())

    async def stream():
        try:
            yield f"retry: {RETRY_MILLISECONDS}\n\n"
            yield "event: conectado\ndata: {}\n\n"
            last_write = time.monotonic()
            while time.time() < deadline:
                if await request.is_disconnected():
                    break
                try:
                    event = await asyncio.wait_for(subscription.queue.get(), timeout=1.0)
                except asyncio.TimeoutError:
                    if time.monotonic() - last_write >= PING_SECONDS:
                        last_write = time.monotonic()
                        yield ": ping\n\n"
                    continue
                last_write = time.monotonic()
                yield format_event(event)
                if event.channel == "resync":
                    break  # The client reconnects and reloads its lists.
        finally:
            broker.unsubscribe(subscription)

    return StreamingResponse(stream(), media_type="text/event-stream", headers={
        "Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no", "Connection": "keep-alive"})
