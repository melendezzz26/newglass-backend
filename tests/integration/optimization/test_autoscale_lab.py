"""Real PostgreSQL, Uvicorn and workers; only the Heroku provider is replaced in laboratory load runs."""
import csv
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import count
import json
import os
from pathlib import Path
from secrets import token_urlsafe
import sys
from threading import Thread
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError

from app.models import (Configuracion, MovimientoInventario, OptimizationWorkerJob, OptimizationWorkerSlot,
                        Pedido, Plancha, TipoVidrio, TipoVidrioEspesor, Usuario)
from app.modules.orders.infrastructure.repositories import SQLAlchemyOrderRepository
from app.modules.optimization.infrastructure.worker_profiles import PROCESS_PROFILE
from app.modules.users.domain.rules import generate_access_username
from app.shared.security import hash_password
from scripts.autoscale_controller import Controller
from scripts.autoscale_heroku import Observed
from scripts.autoscale_policy import Bounds, Decision, Formation
from scripts.autoscale_postgres import PostgresScaleState
from scripts.autoscale_staging import sample
from .test_comparison_v2_http_restart import accept_2a, activate, wait_for, worker_db  # noqa: F401


def independent_fixtures(data, people, roles=("operario", "almacenero")):
    now = datetime.now(timezone.utc)
    users = []
    with data.sessions.begin() as db:
        stock = db.get(Plancha, 1)
        stock.ancho_mm, stock.alto_mm, stock.cantidad = 600, 450, 8
        db.scalar(select(Configuracion)).resolucion_raster_mm = 5
        db.add(TipoVidrio(id_tipo_vidrio=8, nombre="QA exclusivo almacén"))
        db.flush()
        db.add(TipoVidrioEspesor(id_tipo_vidrio=8, espesor_mm=6))
        db.flush()
        for role, letter in (("operario", "O"), ("almacenero", "L")):
            if role not in roles:
                continue
            for index in range(people):
                uid = 1000 + len(users)
                password = token_urlsafe(18)
                dni = f"{uid:08}"
                username = generate_access_username("Laboratorio", dni)
                db.add(Usuario(id_usuario=uid, dni=dni, usuario=username, nombres="Laboratorio", apellidos=letter,
                    password_hash=hash_password(password), estado=True, fecha_creacion=now, id_rol=data.role_ids[letter]))
                item = dict(role=role, uid=uid, credentials=dict(username=username, password=password))
                if letter == "L":
                    db.add(Plancha(id_plancha=uid, ancho_mm=200, alto_mm=100, espesor_mm=6, cantidad=2, estado=True,
                                   fecha_registro=now, id_tipo_vidrio=8))
                    item.update(stock_id=uid, quantity=2, new_stock=dict(
                        ancho_mm=200, alto_mm=100, espesor_mm=6, cantidad=1, id_tipo_vidrio=8))
                users.append(item)
        db.flush()
        db.execute(text("SELECT setval(pg_get_serial_sequence('planchas','id_plancha'), (SELECT max(id_plancha) FROM planchas))"))
    with data.sessions() as db:
        repo = SQLAlchemyOrderRepository(db)
        shapes = []
        for width, height, quantity in ((120, 55, 40), (85, 70, 30), (65, 55, 30)):
            dimensions = dict(width_mm=width, height_mm=height)
            shapes.append(dict(tipo_forma="RECTANGULO", geometria=dict(type="RECTANGULO", **dimensions),
                               dimensiones=dimensions, cantidad=quantity, id_tipo_vidrio=7,
                               espesor_mm=6, area_mm2=width * height))
        for user in users:
            if user["role"] == "operario":
                user["orders"] = [repo.create_order(user["uid"], shapes, id_cliente=1)]
    return users


def test_durable_fourth_slot_reconciles_uncertain_patch_and_serializes_controllers(worker_db):
    data = worker_db
    activate(data)
    store = PostgresScaleState(data.engine)
    before, target = Formation(1, 3), Formation(1, 4)
    with data.sessions.begin() as db:
        db.add_all(OptimizationWorkerSlot(id=lane, lab=PROCESS_PROFILE) for lane in (2, 3))
        db.flush()
        db.execute(text("UPDATE optimization_worker_slots SET ready_at=clock_timestamp()"))
    with store.exclusive() as db:
        with store.exclusive() as competing:
            assert competing is None
        state, now = db.read()
        pending = dict(id="experiment", axis="worker", before={"web": 1, "worker": 3},
                       target={"web": 1, "worker": 4}, phase="prepared", attempts=0)
        state["pending"] = pending
        db.write(state, prepare=Decision("worker", before, target, "queue_pressure"))

    class LostReply:
        actual = before
        patch_count = 0

        def observe(self):
            return Observed(self.actual, self.actual, frozenset(f"worker.{lane}"
                            for lane in range(1, self.actual.worker + 1)))

        def set_quantity(self, axis, old, new):
            assert (axis, old, new) == ("worker", before, target)
            self.patch_count += 1
            self.actual = new
            raise TimeoutError("patch accepted but response lost")

    provider = LostReply()
    bounds = Bounds(budget_usd=250)
    first = Controller(store, provider, bounds).tick(None)
    assert first["event"]["kind"] == "patch_unconfirmed"
    assert Controller(store, provider, bounds).tick(None)["event"] is None
    with data.sessions.begin() as db:
        db.execute(text("UPDATE optimization_worker_slots SET ready_at=clock_timestamp()"))
    finished = Controller(store, provider, bounds).tick(None)
    assert provider.patch_count == 1 and finished["event"]["kind"] == "applied"
    job = accept_2a(data, "O", "scale-4-proof").comparison_id
    with data.uow() as tx:
        assert [slot.id for slot in tx.worker_jobs.slots()] == [1, 2, 3, 4]
        tx.worker_jobs.enqueue(job, tx.comparisons_v2.get(job).problem)
        row, slot = tx.worker_jobs.next_waiting(PROCESS_PROFILE, lane=4)
        assert (row.comparison_id, slot) == (job, 4)
        tx.worker_jobs.claim(row, token_urlsafe(16), slot)
    legacy = accept_2a(data, "A", "scale-4-conflict").comparison_id
    with data.sessions() as db, pytest.raises(IntegrityError) as excluded:
        db.execute(text("""INSERT INTO optimization_worker_jobs (comparison_id, state, slot, kind, owner_token, heartbeat_at, generation)
            VALUES (:comparison,'RUNNING',1,'V1',:token,clock_timestamp(),1)"""),
            {"comparison": legacy, "token": token_urlsafe(16)})
    assert excluded.value.orig.sqlstate == "23P01"
    with store.exclusive() as db:
        _, now = db.read()
        with pytest.raises(RuntimeError, match="ambiguous"):
            db.write({"pending": {"created_at": now}}, move_to_patch=True)


class LocalFormation:
    def __init__(self, data, folder):
        self.data = data
        self.folder = folder
        self.web = []
        self.workers = []
        self.web_requests = count()
        self.update("web", 1)
        self.update("worker", 1)

    def update(self, axis, quantity):
        if axis == "web":
            while len(self.web) < quantity:
                self.web.append(self.data.services.api(f"autoscale-web-{len(self.web)+1}-{time.monotonic_ns()}"))
            while len(self.web) > quantity:
                process, _ = self.web.pop()
                self.data.services.stop(process)
            return
        while len(self.workers) < quantity:
            lane = len(self.workers) + 1
            location = self.folder / f"worker-{lane}"
            location.mkdir(exist_ok=True)
            name = f"autoscale-worker-{lane}-{time.monotonic_ns()}"
            process = self.data.services.start(name, ["-B", "-m", "app.modules.optimization.heroku_worker"],
                DYNO=f"worker.{lane}", TMPDIR=str(location), NEWGLASS_BOUNDED_DYNO_WORKERS="1")
            self.workers.append(process)
        while len(self.workers) > quantity:
            self.data.services.stop(self.workers.pop())

    def observe(self):
        active_workers = frozenset(f"worker.{lane}" for lane, proc in enumerate(self.workers, 1) if proc.poll() is None)
        return Observed(Formation(len(self.web), len(self.workers)),
                        Formation(sum(proc.poll() is None for proc, _ in self.web), len(active_workers)), active_workers)

    def set_quantity(self, axis, before, target):
        assert self.observe().desired == before
        self.update(axis, getattr(target, axis))

    def runtime(self):
        processes = [("web", lane, proc) for lane, (proc, _) in enumerate(self.web, 1)]
        processes += [("worker", lane, proc) for lane, proc in enumerate(self.workers, 1)]
        samples = []
        for axis, lane, process in processes:
            rss, cpu_ticks = self._tree(process.pid)
            samples.append(dict(axis=axis, lane=lane, pid=process.pid, rss_bytes=rss, cpu_ticks=cpu_ticks))
        return samples

    @staticmethod
    def _tree(pid):
        try:
            base = Path(f"/proc/{pid}")
            parts = (base / "stat").read_text().rsplit(")", 1)[1].split()
            rss = max(0, int(parts[21])) * os.sysconf("SC_PAGE_SIZE")
            ticks = sum(int(parts[index]) for index in (11, 12, 13, 14))
            children = set()
            for task in (base / "task").iterdir():
                try:
                    children.update(int(value) for value in (task / "children").read_text().split())
                except FileNotFoundError:
                    continue
            for child in children:
                pages, cpu = LocalFormation._tree(child)
                rss += pages
                ticks += cpu
            return rss, ticks
        except FileNotFoundError:
            return 0, 0

    def proxy(self, stack):
        formation = self

        class LoopbackProxy(BaseHTTPRequestHandler):
            def handle_http(self):
                fleet = list(formation.web)
                number = next(formation.web_requests) % len(fleet)
                _, client = fleet[number]
                body = self.rfile.read(int(self.headers.get("Content-Length", 0))) or None
                forwarded = {key: self.headers[key] for key in ("Authorization", "Idempotency-Key", "Content-Type")
                             if key in self.headers}
                target = str(client.base_url).rstrip("/") + self.path
                request = Request(target, method=self.command, data=body, headers=forwarded)
                try:
                    response = urlopen(request, timeout=9)
                except HTTPError as error:
                    response = error
                with response:
                    payload = response.read()
                    self.send_response(response.status)
                    self.send_header("Content-Type", response.headers.get("Content-Type", "application/json"))
                    self.send_header("Content-Length", str(len(payload)))
                    self.send_header("X-NewGlass-Lab-Web", f"web.{number + 1}")
                    self.end_headers()
                    self.wfile.write(payload)

            do_GET = do_POST = do_PATCH = handle_http

            def log_message(self, *_):
                pass

        class LabServer(ThreadingHTTPServer):
            request_queue_size = 128

        server = LabServer(("127.0.0.1", 0), LoopbackProxy)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        stack.callback(server.server_close)
        stack.callback(server.shutdown)
        return f"http://127.0.0.1:{server.server_port}"


@pytest.mark.skipif(os.getenv("NEWGLASS_TEST_AUTOSCALE_LOAD") != "1",
                    reason="Explicit local Locust lab with isolated PostgreSQL/real processes")
@pytest.mark.parametrize("fixed", [True, False], ids=["fixed", "adaptive"])
def test_autoscaling_real_load(worker_db, tmp_path, fixed):
    data = worker_db
    activate(data)
    users = independent_fixtures(data, 5)
    demo = LocalFormation(data, tmp_path)
    proxy = demo.proxy(data.services.stack)
    fixtures = tmp_path / "credentials.json"
    fd = os.open(fixtures, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as private:
        json.dump(dict(disposable=True, target=proxy, users=users), private)
    data.services.stack.callback(fixtures.unlink, missing_ok=True)
    artifact = Path(os.environ.get("NG_AUTOSCALE_ARTIFACTS", tmp_path))
    artifact.mkdir(exist_ok=True)
    mode = "fixed" if fixed else "adaptive"
    telemetry = artifact / (mode + "-locust.json")
    timeline = artifact / (mode + "-timeline.jsonl")
    bounds = Bounds(maximum=Formation(2, 2), budget_usd=150, high_samples=1, oldest_seconds=1,
                    waiting_threshold=1, cooldown_seconds=1, down_seconds=6,
                    web_p95_ms=2, web_min_samples=3, web_rps=.2)
    store = PostgresScaleState(data.engine)
    controller = Controller(store, demo, bounds)

    def ready():
        with store.exclusive() as db:
            return db.queue(1).ready == 1

    wait_for(ready, bool, seconds=25)
    load = data.services.start("locust-" + mode, ["-m", "locust", "-f", "scripts/locust_newglass.py",
        "--headless", "--host", proxy, "--only-summary"], NG_LOAD_FIXTURES=str(fixtures),
        NG_LOAD_TELEMETRY=str(telemetry), NG_LOAD_RUN=mode, NG_LOAD_STEPS="2,5,10",
        NG_LOAD_SPAWN_RATE="10", NG_LOAD_STAGE_SECONDS="28", NG_LOAD_DRAIN_SECONDS="12")
    states = []
    after_stop = None
    with timeline.open("w", encoding="utf-8") as output:
        for _ in range(210):
            row = controller.tick(sample(telemetry), fixed=fixed)
            assert row is not None
            row["dynos"] = demo.runtime()
            row["load"] = json.loads(telemetry.read_text()) if telemetry.exists() else None
            states.append(row)
            output.write(json.dumps(row) + "\n")
            output.flush()
            if load.poll() is not None:
                assert load.returncode == 0, data.services.read_log("locust-" + mode)
                after_stop = after_stop or time.monotonic()
                if time.monotonic() - after_stop >= 14 and not row["queue"]["running"] and not row["queue"]["waiting"]:
                    break
            time.sleep(.65)

    with data.sessions() as db:
        jobs = db.scalars(select(OptimizationWorkerJob).order_by(OptimizationWorkerJob.comparison_id)).all()
        assert len(jobs) == 5 and all(job.state == "TERMINAL" for job in jobs)
        assert all(db.get(Pedido, item["orders"][0]).estado == "PENDIENTE"
                   for item in users if item["role"] == "operario")
        assert db.get(Plancha, 1).cantidad == 8
        assert db.scalar(select(func.count()).select_from(MovimientoInventario)) == 0
        timing = db.execute(text("""SELECT j.comparison_id,
            extract(epoch from a.started_at-o.fecha_inicio),extract(epoch from a.closed_at-a.started_at),
            extract(epoch from a.closed_at-o.fecha_inicio) FROM optimization_worker_jobs j
            JOIN optimization_worker_attempts a USING(comparison_id)
            JOIN optimizaciones o ON o.id_optimizacion=j.comparison_id ORDER BY j.comparison_id""")).all()
        warehouse_writes = [db.get(Plancha, user["stock_id"]).cantidad for user in users if user["role"] == "almacenero"]
        assert all(qty in (2, 3) for qty in warehouse_writes)
        assert db.scalar(select(func.count()).select_from(Plancha).where(Plancha.id_tipo_vidrio == 8)) == 10
    events = [row["event"] for row in states if row["event"] and row["event"]["kind"] == "applied"]
    if not fixed:
        assert any(event["before"]["worker"] == 1 and event["target"]["worker"] == 2 for event in events)
        assert any(event["before"]["worker"] == 2 and event["target"]["worker"] == 1 for event in events)
        assert any(event["before"]["web"] == 1 and event["target"]["web"] == 2 for event in events)
        assert any(event["before"]["web"] == 2 and event["target"]["web"] == 1 for event in events)
    result = dict(mode=mode, jobs=[[float(field) for field in row] for row in timing], events=events,
                  maximum_running=max(row["queue"]["running"] for row in states),
                  peak_connections=max(row["queue"]["open_connections"] for row in states),
                  no_movements=True, warehouse_quantities=warehouse_writes)
    (artifact / (mode + "-summary.json")).write_text(json.dumps(result), encoding="utf-8")
    print("autoscale_local " + json.dumps(result), flush=True)


@pytest.mark.skipif(os.getenv("NEWGLASS_TEST_AUTOSCALE_LOAD") != "1", reason="Explicit local Locust lab")
@pytest.mark.parametrize(("role", "levels", "people", "duration", "adaptive"), [
    pytest.param("operario", "4", 4, 54, False, id="operario-burst"),
    pytest.param("almacenero", "2,5,10,20", 20, 12, False, id="almacenero-ramp"),
    pytest.param("almacenero", "20,50,100", 100, 14, False, id="almacenero-high",
                 marks=pytest.mark.skipif(os.getenv("NEWGLASS_TEST_AUTOSCALE_HIGH") != "1", reason="Opt-in stress")),
    pytest.param("almacenero", "20,50,100", 100, 14, True, id="almacenero-high-adaptive",
                 marks=pytest.mark.skipif(os.getenv("NEWGLASS_TEST_AUTOSCALE_HIGH") != "1", reason="Opt-in stress")),
])
def test_single_role_load(worker_db, tmp_path, role, levels, people, duration, adaptive):
    data = worker_db
    activate(data)
    users = independent_fixtures(data, people, roles=(role,))
    formation = LocalFormation(data, tmp_path)
    proxy = formation.proxy(data.services.stack)
    private = tmp_path / "credentials.json"
    fd = os.open(private, os.O_WRONLY | os.O_EXCL | os.O_CREAT, 0o600)
    with os.fdopen(fd, "w") as handle:
        json.dump(dict(disposable=True, target=proxy, users=users), handle)
    data.services.stack.callback(private.unlink, missing_ok=True)
    folder = Path(os.environ.get("NG_AUTOSCALE_ARTIFACTS", tmp_path))
    folder.mkdir(exist_ok=True)
    high = people > 20
    profile = role + ("-high-adaptive" if adaptive else "-high" if high else "-isolated")
    report = folder / (profile + ".json")
    user_class = "Operario" if role == "operario" else "Almacenero"
    runner = data.services.start("locust-" + role, ["-B", "-m", "locust", "-f", "scripts/locust_newglass.py",
        "--headless", "--host", proxy, "--only-summary", user_class], NG_LOAD_FIXTURES=str(private),
        NG_LOAD_TELEMETRY=str(report), NG_LOAD_RUN=role, NG_LOAD_STEPS=levels, NG_LOAD_SPAWN_RATE="20",
        NG_LOAD_STAGE_SECONDS=str(duration), NG_LOAD_DRAIN_SECONDS="7",
        NG_LOAD_MAX_SERVER_ERROR_RATIO=".05" if high else ".20", NG_LOAD_MAX_P95_MS="800" if high else "0")
    decisions = []
    if adaptive:
        store = PostgresScaleState(data.engine)
        controller = Controller(store, formation, Bounds(maximum=Formation(2, 1), budget_usd=100,
            high_samples=1, cooldown_seconds=1, web_rps=.2, web_p95_ms=2, web_min_samples=3))
        deadline = time.monotonic() + 120
        while runner.poll() is None and time.monotonic() < deadline:
            row = controller.tick(sample(report))
            if row and row["event"] and row["event"]["kind"] == "applied":
                decisions.append(row["event"])
            time.sleep(.5)
    runner.wait(timeout=4 if adaptive else 120)
    outcome = json.loads(report.read_text(encoding="utf-8"))
    interrupted = high and outcome["stop_reason"] in {"http_5xx_or_transport_saturation", "latency_saturation", "qa_login_failed"}
    assert runner.returncode == 0 or interrupted, data.services.read_log("locust-" + role)
    with report.with_suffix(".csv").open(newline="", encoding="utf-8") as handle:
        requests = list(csv.DictReader(handle))
    errors = [row for row in requests if row["failed"] == "1"]
    if not interrupted:
        assert not errors, errors[:5]
        assert len([row for row in requests if row["endpoint"] == "/api/auth/login" and row["status"] == "200"]) == people
    with data.sessions() as db:
        assert db.get(Plancha, 1).cantidad == 8
        assert db.scalar(select(func.count()).select_from(MovimientoInventario)) == 0
        if role == "operario":
            done = db.scalars(select(OptimizationWorkerJob)).all()
            assert len(done) == people and all(item.state == "TERMINAL" for item in done)
            assert all(db.get(Pedido, user["orders"][0]).estado == "PENDIENTE" for user in users)
        else:
            created = db.scalar(select(func.count()).select_from(Plancha).where(Plancha.id_tipo_vidrio == 8)) - people
            assert 0 <= created <= people
            if not interrupted:
                assert created == people
            assert any(row["method"] == "PATCH" for row in requests)
    samples = sorted(float(row["duration_ms"]) for row in requests)
    evidence = dict(role=role, levels=[int(level) for level in levels.split(",")], requests=len(requests),
                    p95_ms=samples[(len(samples)*95 + 99)//100-1], errors=len(errors), no_movements=True,
                    peak_users=outcome["peak_users"], stop_reason=outcome["stop_reason"],
                    adaptive=adaptive, scale_events=decisions)
    (folder / (profile + "-summary.json")).write_text(json.dumps(evidence), encoding="utf-8")
    print("autoscale_role " + json.dumps(evidence), flush=True)
