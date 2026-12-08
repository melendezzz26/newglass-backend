"""Dependencias de FastAPI: conectan las rutas con los casos de uso."""
import jwt
import os
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from ipaddress import IPv6Address, ip_address
from typing import Annotated
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.core.permissions import CODIGOS
from app.modules.authentication.application.ports import (
    LoginAttemptStore,
    PermissionReader,
    UserReader,
)
from app.modules.authentication.application.use_cases import get_active_user
from app.modules.authentication.domain.errors import SessionNotValidError
from app.modules.authentication.domain.login_attempts import AttemptPolicy
from app.modules.authentication.domain.user import AuthenticatedUser
from app.shared.config import login_attempt_limits
from app.shared.security import decode_access_token

bearer_scheme = HTTPBearer(auto_error=False)


def get_database_session():
    """Sesión de base de datos de la petición.

    La base se importa aquí y no al cargar el módulo, para que la API pueda
    arrancar sin abrir la conexión (regla que comprueba test_lazy_db_import).
    """
    from app.shared.database import get_db

    yield from get_db()


def get_user_reader(db: Session = Depends(get_database_session)) -> UserReader:
    """Único punto donde se elige la implementación real del lector de cuentas."""
    from app.modules.authentication.infrastructure.sqlalchemy_user_reader import (
        SqlAlchemyUserReader,
    )

    return SqlAlchemyUserReader(db)


def get_permission_reader(db: Session = Depends(get_database_session)) -> PermissionReader:
    """Único punto donde se elige la implementación real del lector de permisos."""
    from app.modules.authentication.infrastructure.sqlalchemy_permission_reader import (
        SqlAlchemyPermissionReader,
    )

    return SqlAlchemyPermissionReader(db)


def get_login_attempt_store(db: Session = Depends(get_database_session)) -> LoginAttemptStore:
    """Único punto donde se elige el almacén real de intentos de login (EN-SEC-001)."""
    from app.modules.authentication.infrastructure.sqlalchemy_login_attempt_store import (
        SqlAlchemyLoginAttemptStore,
    )

    return SqlAlchemyLoginAttemptStore(db)


def get_login_attempt_policy() -> AttemptPolicy:
    """Umbral, ventana y bloqueo leídos del entorno en cada petición (EN-SEC-001)."""
    max_failures, window_minutes, lockout_minutes = login_attempt_limits()
    return AttemptPolicy(
        max_failures=max_failures,
        window=timedelta(minutes=window_minutes),
        lockout=timedelta(minutes=lockout_minutes),
    )


def get_clock() -> Callable[[], datetime]:
    """Reloj UTC. Las pruebas lo sustituyen para simular el paso del tiempo."""
    return lambda: datetime.now(timezone.utc)


def get_client_ip(request: Request) -> str | None:
    """Select the login source at the configured ingress boundary."""
    if os.getenv("NEWGLASS_LOGIN_IP_SOURCE") != "heroku-common-router":
        return request.client.host if request.client else None

    # Common Runtime firewalls the dyno port. Its router appends the peer it
    # observed to the right of X-Forwarded-For. Only that last value is used.
    # Reject ambiguous lines instead of allowing a request to skip IP limits.
    forwarded = request.headers.getlist("x-forwarded-for")
    if len(forwarded) == 1:
        candidate = forwarded[0].rsplit(",", 1)[-1].strip()
        try:
            address = ip_address(candidate)
            if not isinstance(address, IPv6Address):
                return str(address)
            if address.scope_id is None:
                return str(address.ipv4_mapped or address)
        except ValueError:
            pass
    raise HTTPException(status.HTTP_400_BAD_REQUEST, "No se pudo validar el origen de la solicitud.")


FORBIDDEN_MESSAGE = "No tienes permiso para realizar esta acción."


def _unauthorized(message: str) -> HTTPException:
    return HTTPException(
        status.HTTP_401_UNAUTHORIZED, message, headers={"WWW-Authenticate": "Bearer"}
    )


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    user_reader: UserReader = Depends(get_user_reader),
) -> AuthenticatedUser:
    """Protege una ruta: exige un token válido y una cuenta que siga activa.

    Otros módulos la usan con ``Depends(get_current_user)`` y reciben la
    identidad con el rol vigente en la base.
    """
    if credentials is None:
        raise _unauthorized("Debes iniciar sesión.")
    try:
        payload = decode_access_token(credentials.credentials)
    except jwt.ExpiredSignatureError:
        raise _unauthorized("Tu sesión expiró. Inicia sesión otra vez.")
    except jwt.InvalidTokenError:
        raise _unauthorized("Sesión no válida. Inicia sesión otra vez.")

    try:
        return get_active_user(int(payload["sub"]), user_reader=user_reader)
    except SessionNotValidError:
        raise _unauthorized("La cuenta no existe o está desactivada.")


def require_permission(permission: str):
    """Protege una ruta: exige que el rol del usuario tenga el permiso indicado.

    Se usa con ``Depends(require_permission("users.manage"))``. Sin sesión
    responde 401 (lo decide get_current_user) y sin permiso, 403.
    Los permisos se leen de rol_permisos en cada petición (S1-RBAC, RN-01/02).
    """
    if permission not in CODIGOS:
        # RN-08: un código fuera del catálogo es un error de programación y
        # se detecta al importar la aplicación, es decir, en las pruebas.
        raise ValueError(f"Permiso desconocido: {permission}")

    def checker(
        user: AuthenticatedUser = Depends(get_current_user),
        permission_reader: PermissionReader = Depends(get_permission_reader),
        db: Annotated[Session | None, Depends(get_database_session)] = None,
    ) -> AuthenticatedUser:
        # El rol es el vigente en la base, no el que traía el token.
        try:
            if not permission_reader.role_has_permission(user.role, permission):
                # Mensaje genérico: no se revela qué permiso falta (PLAN §2.4).
                raise HTTPException(status.HTTP_403_FORBIDDEN, FORBIDDEN_MESSAGE)
            return user
        finally:
            # Authentication/permission reads precede endpoint writes. Return
            # their connection before a separate repository/UoW needs one.
            # The dependency still owns Session.close; shared-session endpoints
            # begin a fresh transaction normally. Direct port tests pass no DB.
            if db is not None:
                db.rollback()

    checker.permission = permission  # Lo usa la verificación de CA-11.
    return checker
