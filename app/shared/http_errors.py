"""NG-08: la indisponibilidad de la base responde 503 con Retry-After, nunca 500.

Cubre tres casos sin importar la sesión (la API arranca sin abrir conexiones):

- Pool agotado (``sqlalchemy.exc.TimeoutError``): todas las conexiones están
  ocupadas durante ``DB_POOL_TIMEOUT`` segundos.
- Base caída o inalcanzable (``OperationalError`` / ``InterfaceError``).
- Rutas que capturan ``Exception`` y responden 500 encadenando la causa
  (``raise HTTPException(500) from error``): si la causa es una de las
  anteriores, la respuesta pasa a 503 con el mismo formato ``{"detail": ...}``.

El mensaje es genérico: no expone la URL, el host ni el texto del driver.
"""
import logging

from fastapi import Request
from fastapi.exception_handlers import http_exception_handler
from fastapi.responses import JSONResponse
from sqlalchemy.exc import DBAPIError, InterfaceError, OperationalError, TimeoutError as PoolTimeoutError
from starlette.exceptions import HTTPException as StarletteHTTPException

logger = logging.getLogger(__name__)

RETRY_AFTER_SECONDS = 5
UNAVAILABLE_MESSAGE = "El servicio está ocupado o la base de datos no responde. Inténtalo de nuevo en unos segundos."
UNAVAILABLE_CODE = "DATABASE_UNAVAILABLE"


def is_database_unavailable(error: BaseException | None) -> bool:
    """True para pool agotado o conexión perdida; nunca para errores de datos."""
    seen = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        if isinstance(error, PoolTimeoutError):
            return True
        if isinstance(error, (OperationalError, InterfaceError)):
            return True
        if isinstance(error, DBAPIError) and error.connection_invalidated:
            return True
        error = error.__cause__ or error.__context__
    return False


def unavailable_response(path: str = "") -> JSONResponse:
    # Optimization routes use {"detail": {"code", "message"}}; the rest a string detail.
    detail = ({"code": UNAVAILABLE_CODE, "message": UNAVAILABLE_MESSAGE} if path.startswith("/api/optimization")
              else UNAVAILABLE_MESSAGE)
    return JSONResponse(status_code=503, headers={"Retry-After": str(RETRY_AFTER_SECONDS)},
                        content={"detail": detail, "code": UNAVAILABLE_CODE})


async def database_unavailable_handler(request: Request, error: Exception) -> JSONResponse:
    # Solo el tipo: el texto del driver puede contener host o usuario.
    logger.warning("database_unavailable path=%s error=%s", request.url.path, type(error).__name__)
    return unavailable_response(request.url.path)


async def http_exception_with_database_cause(request: Request, error: StarletteHTTPException):
    if error.status_code == 500 and is_database_unavailable(error.__cause__):
        return await database_unavailable_handler(request, error.__cause__)
    return await http_exception_handler(request, error)


def install_database_error_handlers(app) -> None:
    for kind in (PoolTimeoutError, OperationalError, InterfaceError):
        app.add_exception_handler(kind, database_unavailable_handler)
    app.add_exception_handler(StarletteHTTPException, http_exception_with_database_cause)
