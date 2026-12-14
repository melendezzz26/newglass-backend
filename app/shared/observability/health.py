"""Health público sin detalles internos ni cola de comprobaciones ilimitada."""
import asyncio
import logging
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import BoundedSemaphore

from alembic.config import Config
from alembic.script import ScriptDirectory
from fastapi import APIRouter
from fastapi.responses import JSONResponse
from sqlalchemy import text

router = APIRouter(prefix="/health", tags=["health"])
logger = logging.getLogger(__name__)
READINESS_TIMEOUT_SECONDS = 3
_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="readiness")
_available = BoundedSemaphore(1)


def _migration_heads() -> set[str]:
    backend = Path(__file__).resolve().parents[3]
    config = Config(str(backend / "alembic.ini"))
    config.set_main_option("script_location", str(backend / "alembic"))
    return set(ScriptDirectory.from_config(config).get_heads())


def schema_status(connection, *, expected_heads=None) -> str:
    """Devuelve un estado público sin exponer revisiones ni detalles de la BD."""
    try:
        current = set(connection.execute(
            text("SELECT version_num FROM alembic_version")
        ).scalars().all())
        expected = set(expected_heads) if expected_heads is not None else _migration_heads()
    except Exception:
        # Una base recién creada o una tabla de migraciones ausente aún no está al día.
        return "pendiente"
    return "ok" if current == expected and expected else "pendiente"


def check_database() -> tuple[bool, str]:
    # Import diferido: live no carga persistencia ni necesita DATABASE_URL.
    from app.shared.database import engine

    with engine.connect() as connection:
        if engine.dialect.name == "postgresql":
            connection.execute(
                text("SELECT set_config('statement_timeout', :timeout, true)"),
                {"timeout": str(int(READINESS_TIMEOUT_SECONDS * 1000))},
            )
        connected = connection.execute(text("SELECT 1")).scalar_one() == 1
        return connected, schema_status(connection)


def _check_and_release() -> tuple[bool, str]:
    try:
        return check_database()
    finally:
        _available.release()


def _consume_result(future):
    # Un fallo posterior al plazo tampoco debe generar logs con datos de BD.
    if not future.cancelled():
        future.exception()


@router.get("/live")
def live():
    return {"status": "ok"}


@router.get("/ready", responses={503: {"description": "Dependencia no disponible"}})
async def ready():
    if _available.acquire(blocking=False):
        try:
            future = _executor.submit(_check_and_release)
        except Exception:
            _available.release()
        else:
            pending = asyncio.wrap_future(future)
            pending.add_done_callback(_consume_result)
            try:
                # No bloquear la respuesta durante checkout, conexión o consulta.
                # El trabajador conserva el permiso hasta terminar, incluso tras
                # timeout/cancelación HTTP: nunca se acumulan probes en la cola.
                database_ready, schema = await asyncio.wait_for(
                    asyncio.shield(pending), READINESS_TIMEOUT_SECONDS
                )
                if database_ready:
                    return {"status": "ready", "schema": schema}
            except (TimeoutError, asyncio.TimeoutError):
                logger.debug("Readiness check timed out after %s s", READINESS_TIMEOUT_SECONDS)
            except Exception:
                # Sanitización estricta: omitir mensaje para no filtrar credenciales o URLs.
                logger.warning("Readiness check failed")
    return JSONResponse(
        status_code=503,
        content={"status": "not_ready", "schema": "pendiente"},
    )
