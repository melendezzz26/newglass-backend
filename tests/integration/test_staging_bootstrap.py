"""Ensayo completo local de la cadena aprobada y seed; jamás un destino remoto."""
import os
import sys

from alembic.config import Config
from alembic.script import ScriptDirectory
import sqlalchemy as sa
from sqlalchemy.orm import sessionmaker

from .postgres_support import BACKEND, _run, new_database, upgrade


HEAD = "s3ops01a001"


def test_single_integrated_head_and_complete_history():
    config = Config(str(BACKEND / "alembic.ini"))
    scripts = ScriptDirectory.from_config(config)
    assert scripts.get_heads() == [HEAD]
    chain = list(scripts.walk_revisions())
    assert len(chain) == 24
    assert chain[0].down_revision == "s2sec02a001"
    assert chain[1].down_revision == "s2conc01a500"
    assert chain[2].down_revision == "s2conc01b400"
    assert chain[-1].down_revision is None
    assert all(not revision.is_merge_point for revision in chain)


def test_full_upgrade_current_and_idempotent_roles(isolated_postgres, monkeypatch):
    import seed
    with new_database(isolated_postgres) as engine:
        assert engine.url.host == "127.0.0.1" and engine.url.username == "r1_test"
        environment = {**os.environ, "DATABASE_URL": engine.url.render_as_string(hide_password=False), "PYTHON_DOTENV_DISABLED": "1"}
        def current():
            result = _run([sys.executable, "-B", "-m", "alembic", "current"], cwd=BACKEND, env=environment)
            assert result.returncode == 0, result.stderr
            return result.stdout.strip()
        assert current() == ""
        result = upgrade(engine, "head")
        assert result.returncode == 0, result.stderr
        assert current() == f"{HEAD} (head)"
        with engine.connect() as connection:
            assert connection.exec_driver_sql("SELECT count(*) FROM tipos_vidrio").scalar_one() == 6
            assert connection.exec_driver_sql("SELECT count(*) FROM tipos_vidrio_espesores").scalar_one() == 28
            assert connection.exec_driver_sql("SELECT count(*) FROM usuarios").scalar_one() == 0
        monkeypatch.setattr(seed, "SessionLocal", sessionmaker(bind=engine))
        seed.crear_roles()
        with engine.connect() as connection:
            before = connection.execute(sa.text("SELECT id_rol,nombre,descripcion FROM roles ORDER BY id_rol")).all()
        assert {row.nombre for row in before} == {"Administrador", "Almacenero", "Operario"}
        seed.crear_roles()
        result = upgrade(engine, "head")
        assert result.returncode == 0, result.stderr
        with engine.connect() as connection:
            assert connection.execute(sa.text("SELECT id_rol,nombre,descripcion FROM roles ORDER BY id_rol")).all() == before
        assert current() == f"{HEAD} (head)"


def test_scaling_revision_preserves_the_existing_slot_and_reaches_the_staging_schema(isolated_postgres):
    with new_database(isolated_postgres) as engine:
        result = upgrade(engine, "s2conc01b400")
        assert result.returncode == 0, result.stderr
        with engine.connect() as connection:
            assert connection.exec_driver_sql(
                "SELECT id FROM optimization_worker_slots ORDER BY id"
            ).scalars().all() == [1]

        result = upgrade(engine, "head")
        assert result.returncode == 0, result.stderr
        with engine.connect() as connection:
            assert connection.exec_driver_sql("SELECT version_num FROM alembic_version").scalar_one() == HEAD
            assert connection.exec_driver_sql(
                "SELECT id, lab, draining, ready_at FROM optimization_worker_slots ORDER BY id"
            ).all() == [(1, None, False, None)]
            assert connection.exec_driver_sql(
                "SELECT document FROM optimization_scaling_state WHERE id = 1"
            ).scalar_one() == {}
            policies = connection.exec_driver_sql("""
                SELECT relname, relrowsecurity FROM pg_class
                WHERE oid IN ('optimization_scaling_state'::regclass, 'optimization_scaling_event'::regclass)
            """).all()
            assert dict(policies) == {"optimization_scaling_state": True, "optimization_scaling_event": True}
