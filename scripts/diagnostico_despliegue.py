"""Diagnóstico de despliegue: dice en lenguaje claro por qué la API no levanta.

Uso en Heroku (no muestra contraseñas ni la URL completa):

    heroku run python -m scripts.diagnostico_despliegue -a <app>

Uso local: exportar DATABASE_URL y SECRET_KEY y ejecutar el mismo módulo.
Solo hace lecturas (SELECT); nunca escribe en la base.
Termina con código 0 si no hay FALLAS y 1 si hay al menos una.
"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timezone
from pathlib import Path

OK, AVISO, FALLA = "OK", "AVISO", "FALLA"
PAGES_ORIGIN = "https://melendezzz26.github.io"
WORKER_STALE_SECONDS = 120
ROOT = Path(__file__).resolve().parents[1]


class Report:
    def __init__(self):
        self.rows: list[tuple[str, str, str]] = []

    def add(self, level: str, topic: str, message: str) -> None:
        self.rows.append((level, topic, message))

    @property
    def failed(self) -> bool:
        return any(level == FALLA for level, _, _ in self.rows)

    def render(self) -> str:
        lines = [f"[{level:5}] {topic}: {message}" for level, topic, message in self.rows]
        verdict = "HAY FALLAS: corrige las líneas FALLA en orden." if self.failed else "Sin fallas bloqueantes."
        return "\n".join(lines + ["", verdict])


def _alembic_head() -> str | None:
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    heads = ScriptDirectory.from_config(Config(str(ROOT / "alembic.ini"))).get_heads()
    return heads[0] if len(heads) == 1 else None


def check_environment(report: Report):
    """Variables de entorno; devuelve la URL normalizada o None."""
    from sqlalchemy.engine import make_url

    from app.shared.config import cors_origins, database_tls_policy, database_url

    try:
        url = database_url()
    except RuntimeError as error:
        report.add(FALLA, "DATABASE_URL", str(error))
        return None
    target = make_url(url)
    host = target.host or ""
    report.add(OK, "DATABASE_URL", f"driver {target.drivername}, host {host or '(local)'}, puerto {target.port or 5432}")
    if host.startswith("db.") and host.endswith(".supabase.co"):
        report.add(FALLA, "DATABASE_URL",
                   "usa la conexión directa de Supabase (solo IPv6); Heroku no puede alcanzarla. "
                   "Usa la cadena del pooler (Connect > Session pooler, host *.pooler.supabase.com).")
    if host.endswith(".pooler.supabase.com") and target.port == 6543:
        report.add(AVISO, "DATABASE_URL",
                   "pooler en modo transacción (6543): /api/events usará sondeo cada 5 s. "
                   "Preferible el modo sesión (puerto 5432) o NEWGLASS_EVENTS_MODE=poll explícito.")
    try:
        database_tls_policy(url)
    except RuntimeError as error:
        report.add(FALLA, "TLS", str(error))
    if target.query.get("sslrootcert"):
        path = Path(target.query["sslrootcert"])
        if not (path if path.is_absolute() else ROOT / path).is_file():
            report.add(FALLA, "TLS", f"sslrootcert apunta a {path}, que no existe en el slug.")

    secret = os.getenv("SECRET_KEY") or ""
    if not secret.strip():
        report.add(FALLA, "SECRET_KEY", "no está configurada: la API no arranca.")
    elif len(secret.encode()) < 32:
        report.add(AVISO, "SECRET_KEY", "tiene menos de 32 bytes.")
    else:
        report.add(OK, "SECRET_KEY", "configurada.")

    try:
        origins = cors_origins()
    except RuntimeError as error:
        report.add(FALLA, "CORS_ORIGINS", str(error))
    else:
        if os.getenv("DYNO") and PAGES_ORIGIN not in origins:
            report.add(FALLA, "CORS_ORIGINS", f"no incluye {PAGES_ORIGIN}: el frontend de Pages no podrá llamar a la API.")
        else:
            report.add(OK, "CORS_ORIGINS", ", ".join(origins))

    admissions = os.getenv("NEWGLASS_OPTIMIZATION_ADMISSIONS")
    if admissions == "open":
        report.add(OK, "NEWGLASS_OPTIMIZATION_ADMISSIONS", "open: se aceptan optimizaciones nuevas.")
    else:
        report.add(AVISO, "NEWGLASS_OPTIMIZATION_ADMISSIONS",
                   f"{admissions or '(sin definir)'}: toda optimización nueva responde 503 "
                   "'no están disponibles temporalmente'. Para la demo: open.")
    if os.getenv("NEWGLASS_BOUNDED_DYNO_WORKERS") == "1" and (
            target.query.get("sslmode") != "verify-full" or not target.query.get("sslrootcert")):
        report.add(FALLA, "Worker",
                   "NEWGLASS_BOUNDED_DYNO_WORKERS=1 exige sslmode=verify-full&sslrootcert=certs/prod-ca-2021.crt "
                   "en DATABASE_URL; sin eso el dyno worker se cae al arrancar. "
                   "Para 1 worker Basic, quita NEWGLASS_BOUNDED_DYNO_WORKERS.")
    return url


def check_database(report: Report, url: str) -> None:
    from sqlalchemy import create_engine, text

    from app.shared.config import database_engine_options

    options = database_engine_options(url, pooled=False)
    options.setdefault("connect_args", {}).setdefault("connect_timeout", 5)
    engine = create_engine(url, **options)
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
            report.add(OK, "Conexión", "la base responde.")
            current = connection.execute(text(
                "SELECT version_num FROM alembic_version")).scalars().all() if connection.execute(text(
                "SELECT to_regclass('public.alembic_version')")).scalar() else []
            head = _alembic_head()
            if not current:
                report.add(FALLA, "Migraciones",
                           "la base está vacía (sin alembic_version). Ejecuta: python -m alembic upgrade head, "
                           "python seed.py y python -m scripts.create_first_admin.")
                return
            if head and current != [head]:
                report.add(AVISO, "Migraciones",
                           f"base en {', '.join(current)}; el código espera {head}. "
                           "La fase release del Procfile la sube al desplegar.")
            else:
                report.add(OK, "Migraciones", f"base al día ({head}).")
            roles = connection.execute(text("SELECT count(*) FROM roles")).scalar()
            admins = connection.execute(text(
                "SELECT count(*) FROM usuarios u JOIN roles r ON r.id_rol = u.id_rol "
                "WHERE r.nombre = 'Administrador' AND u.estado")).scalar()
            if not roles:
                report.add(FALLA, "Datos iniciales", "no hay roles: ejecuta python seed.py.")
            elif not admins:
                report.add(FALLA, "Datos iniciales", "no hay Administrador activo: python -m scripts.create_first_admin.")
            else:
                report.add(OK, "Datos iniciales", f"{roles} roles y {admins} Administrador(es) activo(s).")
            vigente = connection.execute(text("SELECT count(*) FROM configuraciones WHERE vigente")).scalar()
            if not vigente:
                report.add(AVISO, "Configuración de corte",
                           "no hay configuración vigente: las optimizaciones fallarán. "
                           "python seed.py --optimization-demo --responsable <usuario>.")
            check_worker(report, connection)
    except Exception as error:  # Se informa el tipo, nunca el texto del driver (puede llevar el host o el usuario).
        report.add(FALLA, "Conexión", f"no se pudo consultar la base ({type(error).__name__}). "
                   "Revisa que el proyecto de Supabase no esté pausado, la contraseña y el host del pooler.")
    finally:
        engine.dispose()


def check_worker(report: Report, connection) -> None:
    from sqlalchemy import text

    pilot = connection.execute(text("SELECT pilot FROM optimization_worker_policy WHERE id = 1")).scalar()
    if not pilot:
        report.add(FALLA, "Worker",
                   "pilot=false: el frontend publicado usa comparaciones V2 y la API las rechaza "
                   "('El servicio separado de comparación V2 aún no está habilitado'); el dyno worker "
                   "tampoco arranca. Ejecuta una vez: python -m scripts.activar_worker_v2.")
        return
    ready = connection.execute(text("SELECT max(ready_at) FROM optimization_worker_slots")).scalar()
    beat = connection.execute(text("SELECT max(heartbeat_at) FROM optimization_worker_jobs")).scalar()
    seen = max((moment for moment in (ready, beat) if moment is not None), default=None)
    pending = connection.execute(text(
        "SELECT count(*) FROM optimization_worker_jobs WHERE state IN ('WAITING', 'RUNNING', 'RECOVERY_BLOCKED')")).scalar()
    age = (datetime.now(timezone.utc) - seen).total_seconds() if seen else None
    if age is None or age > WORKER_STALE_SECONDS:
        when = seen.isoformat(timespec="seconds") if seen else "nunca"
        # Solo el perfil acotado registra señal en reposo; con el worker simple
        # la falta de señal no prueba que esté apagado.
        bounded = os.getenv("NEWGLASS_BOUNDED_DYNO_WORKERS") == "1"
        report.add(FALLA if bounded else AVISO, "Worker",
                   f"pilot=true: las comparaciones las ejecuta el dyno worker, y no hay señal reciente "
                   f"(última: {when}). Comprueba con 'heroku ps' que exista un dyno worker; si no: "
                   "heroku ps:scale worker=1.")
    else:
        report.add(OK, "Worker", f"última señal hace {int(age)} s.")
    if pending:
        report.add(AVISO, "Cola", f"{pending} trabajo(s) en espera, en curso o bloqueados.")


def main(argv=None) -> int:
    report = Report()
    url = check_environment(report)
    if url is not None:
        check_database(report, url)
    print(report.render())
    return 1 if report.failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
