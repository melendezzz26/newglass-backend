"""Fuente de eventos de PostgreSQL para el broker SSE.

Modo preferido: LISTEN newglass_eventos en una conexión dedicada. Los
disparadores de la migración s3ops01a001 hacen pg_notify al confirmar cada
cambio, así que no hay consultas periódicas: la base empuja el evento.

Si LISTEN no funciona (por ejemplo, un pooler en modo transacción que no
entrega notificaciones), se detecta con una notificación de prueba y se pasa a
sondear la bandeja eventos_sistema: UNA consulta indexada cada
NEWGLASS_EVENTS_POLL_SECONDS (5 s) por proceso web, y solo mientras haya
alguna conexión SSE abierta. NEWGLASS_EVENTS_MODE=poll fuerza ese modo.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
import uuid

from sqlalchemy import text
from sqlalchemy.engine import make_url

from ..application.broker import CHANNELS, ServerEvent

logger = logging.getLogger(__name__)

NOTIFY_CHANNEL = "newglass_eventos"
RETENTION = "1 day"


def _float_env(name: str, default: float, minimum: float, maximum: float) -> float:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    value = float(raw)
    if not minimum <= value <= maximum:
        raise RuntimeError(f"{name} debe estar entre {minimum} y {maximum}.")
    return value


def _event(identifier, channel, data) -> ServerEvent | None:
    if channel not in CHANNELS or not isinstance(data, dict):
        return None
    return ServerEvent(channel=channel, data=data, event_id=int(identifier) if identifier is not None else None)


class ListenUnavailable(Exception):
    pass


class PostgresEventSource:
    def __init__(self, broker, *, url: str | None = None, session_factory=None):
        from app.shared.config import database_url
        self.broker = broker
        self.url = url or database_url()
        self._session_factory = session_factory
        self.mode = os.getenv("NEWGLASS_EVENTS_MODE", "listen").strip().lower() or "listen"
        if self.mode not in ("listen", "poll"):
            raise RuntimeError("NEWGLASS_EVENTS_MODE debe ser 'listen' o 'poll'.")
        self.poll_seconds = _float_env("NEWGLASS_EVENTS_POLL_SECONDS", 5.0, 1.0, 60.0)
        self.last_id = None
        self.queries = 0  # Exposed for the measurements in docs/.
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="newglass-events", daemon=True)
        self._purged_at = 0.0

    # --- lifecycle ---------------------------------------------------------
    def start(self):
        self._thread.start()

    def stop(self):
        self._stop.set()

    # --- database helpers --------------------------------------------------
    def _sessions(self):
        if self._session_factory is None:
            from app.shared.database import SessionLocal
            self._session_factory = SessionLocal
        return self._session_factory

    def _read_since(self, last_id):
        with self._sessions()() as session:
            self.queries += 1
            if last_id is None:
                return session.scalar(text("SELECT coalesce(max(id_evento), 0) FROM eventos_sistema")), []
            rows = session.execute(text(
                "SELECT id_evento, canal, datos FROM eventos_sistema WHERE id_evento > :last "
                "ORDER BY id_evento LIMIT 500"), {"last": last_id}).all()
            if time.monotonic() - self._purged_at > 3600:
                self._purged_at = time.monotonic()
                session.execute(text(f"DELETE FROM eventos_sistema WHERE fecha < now() - interval '{RETENTION}'"))
                session.commit()
                self.queries += 1
        newest = rows[-1][0] if rows else last_id
        return newest, rows

    def _catch_up(self):
        newest, rows = self._read_since(self.last_id)
        for identifier, channel, data in rows:
            event = _event(identifier, channel, data if isinstance(data, dict) else json.loads(data))
            if event is not None:
                self.broker.publish(event)
        self.last_id = newest

    def _libpq(self):
        from app.shared.config import database_tls_policy
        target = make_url(self.url).set(drivername="postgresql")
        return target.render_as_string(hide_password=False), database_tls_policy(self.url)

    # --- modes -------------------------------------------------------------
    def _listen(self):
        import psycopg
        dsn, extra = self._libpq()
        with psycopg.connect(dsn, autocommit=True, connect_timeout=10, application_name="newglass-events",
                             **extra) as connection:
            connection.execute(f"LISTEN {NOTIFY_CHANNEL}")
            probe = uuid.uuid4().hex
            connection.execute("SELECT pg_notify(%s, %s)", (NOTIFY_CHANNEL, json.dumps({"probe": probe})))
            if not any(json.loads(item.payload).get("probe") == probe
                       for item in connection.notifies(timeout=3, stop_after=1)):
                raise ListenUnavailable("LISTEN no entrega notificaciones en esta conexión")
            self._catch_up()  # Events committed while (re)connecting.
            logger.info("events_source mode=listen")
            idle_since = None
            while not self._stop.is_set():
                for item in connection.notifies(timeout=5):
                    payload = json.loads(item.payload)
                    if "probe" in payload:
                        continue
                    event = _event(payload.get("id"), payload.get("canal"), payload.get("datos"))
                    if event is not None:
                        self.last_id = max(self.last_id or 0, event.event_id or 0)
                        self.broker.publish(event)
                if self.broker.subscriber_count:
                    idle_since = None
                elif idle_since is None:
                    idle_since = time.monotonic()
                elif time.monotonic() - idle_since > 60:
                    return  # Free the dedicated connection while nobody listens.

    def _poll(self):
        logger.info("events_source mode=poll seconds=%s", self.poll_seconds)
        while not self._stop.is_set():
            if self.broker.subscriber_count:
                self._catch_up()
            elif self.last_id is not None:
                self.last_id = None  # Restart from "now" when someone connects again.
            self._stop.wait(self.poll_seconds)

    def _run(self):
        delay = 1.0
        while not self._stop.is_set():
            if not self.broker.subscriber_count:
                self._stop.wait(1)
                continue
            try:
                if self.mode == "listen":
                    try:
                        self._listen()
                        delay = 1.0
                        continue
                    except ListenUnavailable as error:
                        logger.warning("events_source listen_unavailable fallback=poll reason=%s", error)
                        self.mode = "poll"
                self._poll()
            except Exception as error:  # Database down: retry with backoff, never crash the API.
                logger.warning("events_source retry error=%s", type(error).__name__)
                self._stop.wait(delay)
                delay = min(delay * 2, 30.0)
