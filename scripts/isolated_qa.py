"""Own the loopback PostgreSQL instance used by the stand-alone audit scripts."""
from contextlib import contextmanager
from datetime import datetime, timezone
import os
from pathlib import Path
from secrets import token_urlsafe
import sys
from tempfile import TemporaryDirectory


OPERATOR = "O70000001"
CLIENT_ID = 41
GLASS_ID = 7
STOCK_ID = 701
STOCK_WIDTH, STOCK_HEIGHT, STOCK_THICKNESS = 2240, 3300, 5.5


def _seed(engine, password):
    from sqlalchemy import text
    from sqlalchemy.orm import Session
    from app.modules.authentication.infrastructure.permission_seed import seed_permissions
    from app.shared.security import hash_password

    now = datetime.now(timezone.utc)
    with engine.begin() as db:
        db.execute(text("INSERT INTO roles(id_rol,nombre) VALUES "
                        "(1,'Operario'),(2,'Almacenero'),(3,'Administrador')"))
        db.execute(text(
            "INSERT INTO usuarios(dni,nombres,apellidos,usuario,password_hash,id_rol,fecha_creacion) "
            "VALUES ('70000001','Operario','Sintético',:username,:password,1,:now)"
        ), {"username": OPERATOR, "password": hash_password(password), "now": now})
        db.execute(text("INSERT INTO tipos_vidrio(id_tipo_vidrio,nombre,estado) "
                        "VALUES (:glass,'Material de prueba',true)"), {"glass": GLASS_ID})
        db.execute(text("INSERT INTO tipos_vidrio_espesores VALUES (:glass,:thickness)"),
                   {"glass": GLASS_ID, "thickness": STOCK_THICKNESS})
        db.execute(text(
            "INSERT INTO planchas(id_plancha,ancho_mm,alto_mm,espesor_mm,cantidad,estado,"
            "fecha_registro,id_tipo_vidrio) VALUES (:id,:width,:height,:thickness,12,true,:now,:glass)"
        ), {"id": STOCK_ID, "width": STOCK_WIDTH, "height": STOCK_HEIGHT,
            "thickness": STOCK_THICKNESS, "now": now, "glass": GLASS_ID})
        db.execute(text(
            "INSERT INTO clientes(id_cliente,nombre_razon_social,tipo_documento,numero_documento,"
            "estado,fecha_registro) VALUES (:id,'Vidrios de prueba','DNI','70000041',true,:now)"
        ), {"id": CLIENT_ID, "now": now})
    with Session(engine) as session:
        seed_permissions(session)


@contextmanager
def isolated_app(password):
    if "main" in sys.modules or "app.shared.database.session" in sys.modules:
        raise RuntimeError("Inicia la auditoría en un proceso Python nuevo.")
    # These commands own every connection. The caller never supplies a database or URL.
    saved = dict(os.environ)
    try:
        for key in saved:
            if key.startswith("PG") or key in {"DATABASE_URL", "SECRET_KEY"}:
                os.environ.pop(key, None)
        os.environ.update(PYTHON_DOTENV_DISABLED="1", NEWGLASS_REQUIRE_POSTGRES="1",
                          NEWGLASS_OPTIMIZATION_ADMISSIONS="open",
                          CORS_ORIGINS="http://127.0.0.1:5173",
                          SECRET_KEY=token_urlsafe(48), TOKEN_MINUTOS="30")
        from tests.integration.postgres_support import new_database, temporary_postgres, upgrade

        with TemporaryDirectory(prefix="newglass-isolated-audit-") as root:
            with temporary_postgres(Path(root)) as cluster, new_database(cluster) as engine:
                os.environ["DATABASE_URL"] = engine.url.render_as_string(hide_password=False)
                if upgrade(engine, "head").returncode:
                    raise RuntimeError("Falló la migración del PostgreSQL desechable.")
                _seed(engine, password)
                from app.shared.database.session import engine as app_engine
                from main import app

                try:
                    yield app
                finally:
                    app_engine.dispose()
    finally:
        os.environ.clear()
        os.environ.update(saved)
