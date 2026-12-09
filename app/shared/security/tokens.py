"""Creación y validación de los tokens JWT de acceso."""
from datetime import datetime, timedelta, timezone
import logging

import jwt

from app.shared.config import required_value, token_minutes

ALGORITHM = "HS256"
REQUIRED_CLAIMS = ["exp", "sub", "username", "rol"]
MAX_USER_ID = 2_147_483_647  # límite de INTEGER en PostgreSQL

SECRET_KEY = required_value("SECRET_KEY")
TOKEN_MINUTES = token_minutes()  # Por defecto, jornada de 8 h.
RECOMMENDED_SECRET_BYTES = 32
MAX_SESSION_VERSION = 2_147_483_647

if len(SECRET_KEY.encode("utf-8")) < RECOMMENDED_SECRET_BYTES:
    # NG-43: no se impide el arranque (rompería un despliegue existente), pero se avisa.
    logging.getLogger(__name__).warning(
        "SECRET_KEY tiene menos de %s bytes; genera una más larga, por ejemplo con "
        "python -c \"import secrets; print(secrets.token_urlsafe(48))\".", RECOMMENDED_SECRET_BYTES)


def create_access_token(user_id: int, username: str, role: str, session_version: int = 0) -> str:
    issued_at = datetime.now(timezone.utc)
    expires_at = issued_at + timedelta(minutes=TOKEN_MINUTES)
    # NG-22: "sv" ata el token a la versión de sesión vigente de la cuenta.
    payload = {"sub": str(user_id), "username": username, "rol": role, "exp": expires_at,
               "iat": issued_at, "sv": session_version}
    return jwt.encode(payload, SECRET_KEY, algorithm=ALGORITHM)


def decode_access_token(token: str) -> dict:
    """Devuelve el contenido del token.

    Lanza jwt.InvalidTokenError si el token expiró, fue alterado o le falta
    algún dato, de modo que quien lo llama solo necesita manejar ese error.
    """
    try:
        payload = jwt.decode(
            token,
            SECRET_KEY,
            algorithms=[ALGORITHM],
            options={"require": REQUIRED_CLAIMS},
        )
        subject = payload["sub"]
        if (
            not isinstance(subject, str)
            or not subject.isascii()
            or not subject.isdecimal()
            or len(subject) > 10
            or not 1 <= int(subject) <= MAX_USER_ID
        ):
            raise jwt.InvalidTokenError("Identificador de usuario inválido.")
        if type(payload["exp"]) is not int:
            raise jwt.InvalidTokenError("Expiración inválida.")
        version = payload.get("sv", 0)
        if type(version) is not int or not 0 <= version <= MAX_SESSION_VERSION:
            raise jwt.InvalidTokenError("Versión de sesión inválida.")
        payload["sv"] = version  # Tokens emitidos antes de NG-22 equivalen a la versión 0.
        for claim, max_length in (("username", 150), ("rol", 50)):
            value = payload[claim]
            if not isinstance(value, str) or not value.strip() or len(value) > max_length:
                raise jwt.InvalidTokenError(f"Campo {claim} inválido.")
        return payload
    except (TypeError, ValueError, OverflowError) as exc:
        raise jwt.InvalidTokenError("Contenido del token inválido.") from exc
