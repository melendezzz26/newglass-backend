"""Configuración desde el entorno; .env es opcional y solo complementa desarrollo."""
import logging
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import load_dotenv
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

load_dotenv(Path(__file__).resolve().parents[3] / ".env", override=False)

logger = logging.getLogger(__name__)


def required_value(name: str) -> str:
    value = os.getenv(name)
    if value is None or not value.strip():
        raise RuntimeError(f"Configura {name} en el entorno o en backend/.env.")
    return value


def integer_value(name: str, *, minimum: int = 1, default: int | None = None) -> int | None:
    raw = os.getenv(name)
    if raw is None:
        return default
    message = f"{name} debe ser un entero mayor o igual a {minimum}."
    try:
        value = int(raw)
    except ValueError:
        raise RuntimeError(message) from None
    if value < minimum:
        raise RuntimeError(message)
    return value


def token_minutes() -> int:
    minutes = integer_value("TOKEN_MINUTOS", default=480)
    try:
        datetime.now(timezone.utc) + timedelta(minutes=minutes)
    except OverflowError:
        raise RuntimeError("TOKEN_MINUTOS excede el rango de fechas admitido.") from None
    return minutes


def login_attempt_limits() -> tuple[int, int, int]:
    """EN-SEC-001: (intentos fallidos, ventana en minutos, bloqueo en minutos).

    Por defecto 5 intentos en 15 minutos provocan 15 minutos de bloqueo.
    """
    max_failures = integer_value("LOGIN_MAX_FAILED_ATTEMPTS", default=5)
    window = integer_value("LOGIN_ATTEMPT_WINDOW_MINUTES", default=15)
    lockout = integer_value("LOGIN_LOCKOUT_MINUTES", default=15)
    for name, minutes in (("LOGIN_ATTEMPT_WINDOW_MINUTES", window), ("LOGIN_LOCKOUT_MINUTES", lockout)):
        try:
            datetime.now(timezone.utc) + timedelta(minutes=minutes)
        except OverflowError:
            raise RuntimeError(f"{name} excede el rango de fechas admitido.") from None
    return max_failures, window, lockout


def cors_origins() -> list[str]:
    raw = os.getenv("CORS_ORIGINS")
    if raw is None:
        return ["http://localhost:5173", "http://127.0.0.1:5173"]
    origins = []
    for entry in raw.split(","):
        origin = entry.strip()
        if not origin:
            continue
        message = "CORS_ORIGINS debe contener orígenes HTTP/HTTPS sin wildcard, credenciales, ruta, query ni fragmento."
        try:
            parsed = urlsplit(origin)
            port = parsed.port  # Valida puertos malformados o fuera de rango.
            invalid = (
                parsed.scheme not in {"http", "https"}
                or not parsed.hostname
                or parsed.username is not None
                or parsed.password is not None
                or parsed.path or parsed.query or parsed.fragment
                or "*" in origin or "\\" in origin
                or any(character.isspace() for character in origin)
                or "?" in origin or "#" in origin
                or parsed.netloc.endswith(":") or port == 0
            )
        except ValueError:
            raise RuntimeError(message) from None
        if invalid:
            raise RuntimeError(message)
        if origin not in origins:
            origins.append(origin)
    return origins


# Heroku Postgres entrega ``postgres://`` y el panel de Supabase ``postgresql://``.
# SQLAlchemy no reconoce el primero y el segundo no fija el driver instalado.
_POSTGRES_SCHEMES = ("postgres://", "postgresql://")


def database_url() -> str:
    value = required_value("DATABASE_URL").strip()
    for scheme in _POSTGRES_SCHEMES:
        if value.startswith(scheme):
            value = "postgresql+psycopg://" + value[len(scheme):]
            break
    try:
        make_url(value)
    except (ArgumentError, ValueError):
        raise RuntimeError("DATABASE_URL debe ser una URL válida de SQLAlchemy.") from None
    return value


# NG-08: sin un plazo explícito SQLAlchemy espera 30 s por una conexión libre y
# luego responde 500. Con 5 s la API devuelve 503 con Retry-After a tiempo.
DEFAULT_POOL_TIMEOUT_SECONDS = 5
# Supavisor y PgBouncer cierran conexiones inactivas; reciclarlas antes evita
# el primer error tras un periodo ocioso.
DEFAULT_POOL_RECYCLE_SECONDS = 1800
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})
TLS_MODES = ("require", "verify-ca", "verify-full")


def database_tls_policy(url: str) -> dict:
    """NG-21: exige TLS hacia PostgreSQL remoto sin modificar la URL original.

    - Base local de loopback: sin cambios (pruebas y desarrollo).
    - Base remota sin sslmode, o con disable/allow/prefer: se fuerza
      ``sslmode=require`` en connect_args (nunca se conecta sin TLS).
    - ``DB_REQUIRE_TLS_VERIFY_FULL=1``: el arranque falla si la URL remota no
      declara ``sslmode=verify-full`` (y una CA con ``sslrootcert``).
    """
    target = make_url(url)
    if target.get_backend_name() != "postgresql" or (target.host or "localhost") in LOOPBACK_HOSTS:
        return {}
    mode = target.query.get("sslmode")
    if os.getenv("DB_REQUIRE_TLS_VERIFY_FULL") == "1" and (
            mode != "verify-full" or not target.query.get("sslrootcert")):
        raise RuntimeError(
            "DATABASE_URL debe usar sslmode=verify-full y sslrootcert cuando DB_REQUIRE_TLS_VERIFY_FULL=1.")
    if mode is None:
        return {"sslmode": "require"}
    if mode not in TLS_MODES:
        # disable/allow/prefer permitirían texto plano. En vez de impedir el
        # arranque (la API quedaba caída sin un mensaje visible en el
        # navegador), se eleva a ``require``: connect_args prevalece sobre la
        # query de la URL en psycopg.
        logger.warning("DATABASE_URL remota con sslmode=%s: se usa sslmode=require.", mode)
        return {"sslmode": "require"}
    return {}


def database_engine_options(url: str, *, pooled: bool = True) -> dict:
    """Una configuración por engine; no abre conexiones ni altera la URL."""
    options = {"pool_pre_ping": True}
    pool_options = {
        "pool_size": integer_value("DB_POOL_SIZE", default=5),
        "max_overflow": integer_value("DB_MAX_OVERFLOW", minimum=0, default=0),
        "pool_timeout": integer_value("DB_POOL_TIMEOUT", default=DEFAULT_POOL_TIMEOUT_SECONDS),
        "pool_recycle": integer_value("DB_POOL_RECYCLE", default=DEFAULT_POOL_RECYCLE_SECONDS),
    }
    connect_timeout = integer_value("DB_CONNECT_TIMEOUT")
    # SQLite de pruebas usa otro pool y no admite connect_timeout de psycopg.
    if make_url(url).get_backend_name() == "postgresql":
        if pooled:
            options.update({key: value for key, value in pool_options.items() if value is not None})
        connect_args = database_tls_policy(url)
        if connect_timeout is not None:
            connect_args["connect_timeout"] = connect_timeout
        if connect_args:
            options["connect_args"] = connect_args
    return options
