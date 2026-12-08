"""Local browser-test server; never reads a shared DATABASE_URL or real users.

Run from backend: python -m tests.e2e_server
Requires the same PostgreSQL binaries as the integration suite.
"""
import os
import json
from pathlib import Path
import secrets
import subprocess
import tempfile
import sys
from datetime import datetime, timezone

import sqlalchemy as sa
import uvicorn

from tests.integration.postgres_support import temporary_postgres, new_database, upgrade, _run

STATE = Path(tempfile.gettempdir()) / "newglass-orders-e2e-8017.json"


def stop():
    """Playwright on Windows terminates Python without running finally blocks."""
    if not STATE.exists():
        return
    state = json.loads(STATE.read_text(encoding="utf-8"))
    root = Path(state["root"]).resolve()
    assert root.parent == Path(tempfile.gettempdir()).resolve()
    assert root.name.startswith("newglass-orders-e2e-")
    data = root / "data"
    if (data / "postmaster.pid").exists():
        options = (data / "postmaster.opts").read_text(encoding="utf-8")
        postgres = Path(options.split(' "-D"')[0].strip('" \n'))
        pg_ctl = postgres.with_name("pg_ctl" + postgres.suffix)
        status = _run([pg_ctl, "-D", data, "status"])
        assert status.returncode in (0, 3), status.stderr
        if status.returncode == 0:
            result = _run([pg_ctl, "-D", data, "-m", "fast", "-w", "stop"])
            assert result.returncode == 0, result.stderr
    STATE.unlink()


def main():
    for key in tuple(os.environ):
        if key.startswith("PG"):
            os.environ.pop(key)
    os.environ["PYTHON_DOTENV_DISABLED"] = "1"
    os.environ.setdefault("NEWGLASS_OPTIMIZATION_ADMISSIONS", "open")
    os.environ["CORS_ORIGINS"] = "http://localhost:5173,http://127.0.0.1:5173"
    root = Path(tempfile.mkdtemp(prefix="newglass-orders-e2e-"))
    with temporary_postgres(root) as cluster, new_database(cluster) as engine:
        os.environ["DATABASE_URL"] = engine.url.render_as_string(hide_password=False)
        # Only synthetic loopback connection details; useful for manual evidence.
        STATE.write_text(json.dumps({"root": str(root), "database_url": os.environ["DATABASE_URL"]}), encoding="utf-8")
        os.environ["SECRET_KEY"] = secrets.token_urlsafe(48)
        os.environ["TOKEN_MINUTOS"] = "480"
        schema_revision = os.environ.get("NEWGLASS_E2E_SCHEMA_REVISION", "head")
        if schema_revision not in ("head", "s2cmp01a1b2c"):
            raise ValueError("Unsupported isolated E2E schema revision")
        result = upgrade(engine, schema_revision)
        if result.returncode:
            raise RuntimeError(result.stderr)

        from app.shared.security import hash_password

        with engine.begin() as connection:
            connection.execute(sa.text(
                "INSERT INTO roles(id_rol,nombre) VALUES (1,'Operario'), (2,'Almacenero'), (3,'Administrador'), (4,'Sin funciones E2E')"
            ))
            connection.execute(sa.text("""
                INSERT INTO usuarios(dni,nombres,apellidos,usuario,password_hash,id_rol,fecha_creacion)
                VALUES ('70000001','Operario','Prueba','O70000001',:password,1,:now)
            """), {"password": hash_password("Orders-test-2026!"), "now": datetime.now(timezone.utc)})
            connection.execute(sa.text("""
                INSERT INTO usuarios(dni,nombres,apellidos,usuario,password_hash,id_rol,fecha_creacion)
                VALUES ('70000002','Almacenero','Prueba','A70000002',:password,2,:now)
            """), {"password": hash_password("Inventory-test-2026!"), "now": datetime.now(timezone.utc)})
            connection.execute(sa.text("""
                INSERT INTO usuarios(dni,nombres,apellidos,usuario,password_hash,id_rol,fecha_creacion)
                VALUES ('70000003','Administrador','Prueba','A70000003',:password,3,:now)
            """), {"password": hash_password("Admin-test-2026!"), "now": datetime.now(timezone.utc)})
            # HU-016: a real authenticated role with zero rol_permisos rows.
            # seed_permissions only assigns the three named operational roles.
            connection.execute(sa.text("""
                INSERT INTO usuarios(dni,nombres,apellidos,usuario,password_hash,id_rol,fecha_creacion)
                VALUES ('70000004','Sin funciones','Prueba','O70000004',:password,4,:now)
            """), {"password": hash_password("Dashboard-test-2026!"), "now": datetime.now(timezone.utc)})
            connection.execute(sa.text("INSERT INTO tipos_vidrio(id_tipo_vidrio,nombre,estado) VALUES (7,'Material de prueba',true)"))
            connection.execute(sa.text("INSERT INTO tipos_vidrio_espesores VALUES (7,5.5),(7,6)"))
            connection.execute(sa.text("""
                INSERT INTO planchas(
                    id_plancha, ancho_mm, alto_mm, espesor_mm, cantidad,
                    estado, fecha_registro, id_tipo_vidrio
                )
                VALUES (701, 1000, 500, 5.5, 2, true, :now, 7)
            """), {"now": datetime.now(timezone.utc)})

            connection.execute(sa.text("""
                INSERT INTO clientes(id_cliente,nombre_razon_social,tipo_documento,numero_documento,estado,fecha_registro)
                VALUES (41,'Vidrios Norte','DNI','71234567',true,:now),
                       (42,'Cliente inactivo','DNI','71234568',false,:now)
            """), {"now": datetime.now(timezone.utc)})
            connection.execute(sa.text("SELECT setval(pg_get_serial_sequence('clientes', 'id_cliente'), 42)"))


        # S1-RBAC: los roles se crean después de la migración, igual que con seed.py,
        # así que la asignación inicial de permisos se carga aquí.
        from sqlalchemy.orm import Session
        from app.modules.authentication.infrastructure.permission_seed import seed_permissions

        with Session(engine) as db:
            seed_permissions(db)

        for command in ("heads", "current"):
            result = _run([sys.executable, "-m", "alembic", command], env=os.environ)
            print(f"python -m alembic {command}\n{result.stdout}{result.stderr}", flush=True)
            if result.returncode:
                raise RuntimeError("Alembic inspection failed")
        print("Synthetic local database ready", flush=True)

        # Dedicated test-only control is registered on the isolated loopback
        # application instance, never in the production FastAPI router.
        from fastapi import HTTPException, Request
        from main import app
        from app.modules.optimization.infrastructure.comparison_v2_uow import SqlComparisonPersistenceUnitOfWork
        from app.modules.optimization.infrastructure.sequential_runner import SequentialProcessRunner
        from app.modules.optimization.presentation import comparison_supervision_v2
        from app.modules.optimization.presentation.comparison_http_runtime_v2 import HttpComparisonJob
        from app.modules.optimization.presentation.comparison_queue_v2 import QueuedComparisonV2Coordinator
        from app.modules.optimization.presentation.comparison_retention import COMPARISON_RETENTION
        from app.modules.optimization.presentation.run_routes import get_run_admission
        from app.shared.database.session import SessionLocal
        from tests.e2e_cancellation_worker import blocked_until_cancel
        from functools import partial

        if os.environ.get("NEWGLASS_E2E_ISOLATED_DISTRIBUTED") == "1":
            try:
                return run_distributed(app, SessionLocal, root)
            finally:
                STATE.unlink(missing_ok=True)

        # This loopback fixture still tests the 2A visual protocol. The production
        # provider delegates calculation to the standalone service in 2B.1.
        legacy_visual = QueuedComparisonV2Coordinator(
            partial(SqlComparisonPersistenceUnitOfWork, SessionLocal), get_run_admission(),
            retention=COMPARISON_RETENTION, job_factory=HttpComparisonJob,
        )
        app.dependency_overrides[comparison_supervision_v2.get_comparison_v2_coordinator] = lambda: legacy_visual
        comparison_supervision_v2.get_comparison_v2_coordinator = lambda: legacy_visual

        @app.post("/__e2e__/comparison-worker/{mode}", include_in_schema=False)
        def comparison_worker(mode: str, request: Request):
            if request.client.host not in ("127.0.0.1", "::1") or mode not in ("blocked", "normal"):
                raise HTTPException(status_code=404)
            coordinator = legacy_visual
            with coordinator.lock:
                if coordinator.job is not None and not coordinator.job.closed.is_set():
                    raise HTTPException(status_code=409, detail="Comparison still owns admission")
                coordinator.runner_factory = (partial(SequentialProcessRunner, worker_target=blocked_until_cancel)
                    if mode == "blocked" else SequentialProcessRunner)
            return {"worker_mode": mode}

        try:
            uvicorn.run(app, host="127.0.0.1", port=8017, log_level="warning")
        finally:
            STATE.unlink(missing_ok=True)


def run_distributed(app, sessions, root):
    from fastapi import HTTPException, Request
    from app.modules.optimization.infrastructure.comparison_v2_uow import SqlComparisonPersistenceUnitOfWork
    from app.modules.optimization.infrastructure.worker_jobs import enable_pilot

    with SqlComparisonPersistenceUnitOfWork(sessions) as tx:
        enable_pilot(tx)
    worker = None
    resume = root / "release-engine"

    def local(request):
        if request.client.host not in ("127.0.0.1", "::1"):
            raise HTTPException(status_code=404)

    @app.post("/__e2e__/distributed/{command}", include_in_schema=False)
    def control(command: str, request: Request, hold_order: int | None = None):
        nonlocal worker
        local(request)
        if command == "start" and worker is None:
            args = ["-m", "app.modules.optimization.worker_v2"]
            environment = dict(os.environ)
            if hold_order:
                args = ["-c", "from tests.e2e_cancellation_worker import run_gated_worker; run_gated_worker()"]
                environment.update(QA_HOLD_ORDER=str(hold_order), QA_RESUME_ENGINE=str(resume), QA_HOLD_METHOD="FF")
            worker = subprocess.Popen([sys.executable, *args], env=environment)
        elif command == "resume" and worker is not None:
            resume.touch()
        elif command in ("closed", "open"):
            os.environ["NEWGLASS_OPTIMIZATION_ADMISSIONS"] = command
        else:
            raise HTTPException(status_code=409)
        return {"command": command}

    try:
        uvicorn.run(app, host="127.0.0.1", port=8017, log_level="warning")
    finally:
        if worker is not None:
            worker.terminate()
            try:
                worker.wait(timeout=20)
            except subprocess.TimeoutExpired:
                worker.kill()
                worker.wait(timeout=5)
                raise RuntimeError("Distributed browser-test worker did not stop safely")


if __name__ == "__main__":
    stop() if "--stop" in sys.argv else main()
