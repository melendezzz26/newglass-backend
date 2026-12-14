"""Two real Linux workers under one cgroup, with a disposable local database."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import signal
from statistics import quantiles
import subprocess
import sys
import time
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import create_engine, func, select, text, update
from sqlalchemy.exc import IntegrityError

from app.models import Configuracion, MovimientoInventario, OptimizationWorkerJob, OptimizationWorkerSlot, Plancha
from app.modules.optimization.application.errors import RunError
from app.modules.optimization.infrastructure.parallel_lab import ParallelLab
from app.modules.optimization.infrastructure.worker_jobs import WorkerClaim, configure_lab_capacity
from app.modules.orders.infrastructure.repositories import SQLAlchemyOrderRepository
from tests.integration.postgres_support import BACKEND
from .test_confirmation_rollback import failing_trigger
from .test_comparison_v2_http_restart import (BASE, accept, activate, cancellation, operational_attempt,
    queue_state, summary, wait_for, worker_db)  # noqa: F401

LAB = pytest.mark.skipif(os.environ.get("NEWGLASS_TEST_PARALLEL") != "1", reason="Requires an isolated Linux systemd user lab")
INV = "/api/inventory/planchas"


def test_default_capacity_is_one_and_slot_two_cannot_be_overallocated(worker_db):
    data = worker_db
    activate(data)
    # The test verifies the database capacity constraint, not worker process behavior.
    # Give admission a fresh synthetic heartbeat; T3 separately tests real worker discovery.
    with data.sessions.begin() as db:
        db.execute(update(OptimizationWorkerSlot).where(OptimizationWorkerSlot.id == 1)
                   .values(ready_at=func.clock_timestamp()))
    _, client = data.services.api("default-capacity")
    response = accept(client, data, "A")
    assert response.status_code == 201, response.text
    identifier = response.json()["comparison_id"]
    with data.sessions() as db:
        assert db.scalars(select(OptimizationWorkerSlot.id)).all() == [1]
    with pytest.raises(IntegrityError) as refused:
        with data.sessions.begin() as db:
            job = db.get(OptimizationWorkerJob, identifier)
            job.slot, job.owner_token, job.generation = 2, uuid4().hex, 1
            job.state, job.heartbeat_at = "RUNNING", datetime.now(timezone.utc)
    assert refused.value.orig.diag.constraint_name == "fk_optimization_worker_enabled_slot"
    assert queue_state(client, data, "A", identifier) == "WAITING"


def systemd(*args):
    result = subprocess.run(["systemctl", "--user", *args], capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


@contextmanager
def isolated_slice(data, capacity):
    suffix = uuid4().hex[:10]
    name = f"newglasslab-{suffix}.slice"
    anchor = f"newglass-anchor-{suffix}.service"
    subprocess.run(["systemd-run", "--user", "--quiet", f"--unit={anchor}", f"--slice={name}",
                    "/usr/bin/sleep", "1200"], check=True, timeout=15)
    workers = []
    try:
        systemd("set-property", "--runtime", name, "MemoryMax=1700M", "MemorySwapMax=0", "CPUQuota=200%", "TasksMax=64")
        location = systemd("show", name, "-p", "ControlGroup", "--value")
        path = Path("/sys/fs/cgroup") / Path(location).relative_to("/")
        lab = ParallelLab(name, path, ParallelLab.attest(path, Path(location)))
        if capacity == 2:
            result = subprocess.run(["systemd-run", "--user", "--scope", "--quiet", f"--slice={name}",
                sys.executable, "-B", "-m", "app.modules.optimization.worker_v2", "--lab-capacity", "2", "--lab-slice", name],
                cwd=BACKEND, env=data.services.environment, capture_output=True, text=True, timeout=25)
            assert result.returncode == 0, result.stderr
        def start(number, folder, *, partners=(), holds=()):
            unit = f"newglass-worker-{suffix}-{number}.scope"
            log = data.services.path / f"lab-worker-{number}.log"
            with log.open("w", encoding="utf-8") as output:
                worker = subprocess.Popen(["systemd-run", "--user", "--scope", "--quiet", f"--unit={unit}",
                    f"--slice={name}", sys.executable, "-B", "-m", "tests.e2e_parallel_worker", "--lab-worker", str(number),
                    "--lab-slice", name], cwd=BACKEND, env={**data.services.environment, "PGAPPNAME": f"lab-worker-{number}",
                    "QA_LAB_FILES": str(folder), "QA_LAB_PARTNERS": ",".join(map(str, partners)),
                    "QA_LAB_HOLDS": ",".join(map(str, holds))}, stdout=output, stderr=subprocess.STDOUT)
            workers.append(worker)
            def ready():
                content = log.read_text(encoding="utf-8")
                assert worker.poll() is None, content
                return "worker_v2_ready" in content
            wait_for(ready, bool, seconds=25)
            return worker
        yield lab, start
    finally:
        systemd("stop", name)
        for worker in workers:
            worker.wait(timeout=15)
        systemd("revert", name)


def orders_for(data, count):
    with data.sessions.begin() as db:
        stock = db.get(Plancha, 1)
        stock.ancho_mm, stock.alto_mm, stock.cantidad = 600, 450, 4
        db.scalar(select(Configuracion)).resolucion_raster_mm = 5
        db.execute(text("SELECT setval(pg_get_serial_sequence('planchas', 'id_plancha'), 1)"))
    rect = lambda w, h: dict(type="RECTANGULO", width_mm=w, height_mm=h)
    triangle = dict(type="POLIGONO_CONVEXO", vertices_mm=[[0, 0], [65, 0], [0, 55]])
    def piece(geometry, quantity, area):
        return dict(tipo_forma=geometry["type"], cantidad=quantity, dimensiones=geometry, geometria=geometry,
                    id_tipo_vidrio=7, espesor_mm=6, area_mm2=area)
    shapes = [piece(rect(120, 55), count // 3, 6600), piece(rect(85, 70), count // 3, 5950),
              piece(triangle, count - 2 * (count // 3), 1787.5)]
    with data.sessions() as db:
        repo = SQLAlchemyOrderRepository(db)
        return [repo.create_order(data.actors[actor], shapes, id_cliente=1) for actor in ("A", "O", "A")]


def start_pair(a, b, data, orders):
    with ThreadPoolExecutor(2) as workers:
        jobs = [workers.submit(accept, client, data, actor, order=order, key=f"qa-lab-pair-{actor}")
                for client, actor, order in zip((a, b), ("A", "O"), orders)]
        responses = [job.result() for job in jobs]
    assert all(r.status_code == 201 for r in responses), [r.text for r in responses]
    return [r.json()["comparison_id"] for r in responses]


def motor(folder, order):
    path = folder / f"motor-{order}.json"
    return json.loads(path.read_text()) if path.exists() else None


def progress(client, data, actor, identifier):
    response = client.get(f"{BASE}/{identifier}/progress", headers=data.headers[actor])
    assert response.status_code == 200, response.text
    return response.json()


def assert_overlap(motors):
    first, second = motors
    overlap_ns = min(a["end_ns"] for a in motors) - max(a["start_ns"] for a in motors)
    union_ns = max(a["end_ns"] for a in motors) - min(a["start_ns"] for a in motors)
    assert first["pid"] != second["pid"] and overlap_ns > 0, motors
    # CPU time only surrounds the native optimizer, excluding every test barrier.
    assert sum(a["cpu_ns"] for a in motors) > union_ns, motors
    return dict(overlap_ms=overlap_ns / 1e6, motors=motors)


def timing(values):
    cuts = quantiles(values, n=100, method="inclusive")
    return dict(samples=len(values), p50_ms=cuts[49], p95_ms=cuts[94], p99_ms=cuts[98])


@LAB
@pytest.mark.parametrize("pieces", [20, 40, 100])
@pytest.mark.parametrize("capacity", [1, 2])
def test_same_load_with_one_and_two_slots(worker_db, tmp_path, capacity, pieces):
    data = worker_db
    activate(data)
    orders = orders_for(data, pieces)
    _, a = data.services.api("bench-api-a")
    _, b = data.services.api("bench-api-b")
    warehouse = data.services.stack.enter_context(httpx.Client(base_url=b.base_url, timeout=8))
    with isolated_slice(data, capacity) as (lab, start):
        for number in (1, 2):
            start(number, tmp_path)
        began = time.monotonic()
        identifiers = start_pair(a, b, data, orders)

        def measure(client, actor, identifier):
            values, states = [], set()
            for _ in range(60):
                start_at = time.perf_counter()
                states.add(progress(client, data, actor, identifier)["state"])
                values.append((time.perf_counter() - start_at) * 1000)
                time.sleep(.045)
            return values, states

        def measure_warehouse():
            values = []
            for _ in range(120):
                start_at = time.perf_counter()
                assert warehouse.get(INV, headers=data.headers["L"]).status_code == 200
                values.append((time.perf_counter() - start_at) * 1000)
                time.sleep(.025)
            return values

        samples = []
        expected = list(zip(("A", "O"), identifiers))
        with ThreadPoolExecutor(3) as queries:
            p1 = queries.submit(measure, a, *expected[0])
            p2 = queries.submit(measure, b, *expected[1])
            p3 = queries.submit(measure_warehouse)
            def finished():
                snapshot = lab.sample(include_processes=True)
                with data.sessions() as db:
                    rows = db.execute(select(OptimizationWorkerJob.state, OptimizationWorkerJob.slot)
                                      .where(OptimizationWorkerJob.comparison_id.in_(identifiers))).all()
                    snapshot["active"] = sum(slot is not None for _, slot in rows)
                    snapshot["worker_connections"] = db.scalar(text("SELECT count(*) FROM pg_stat_activity "
                        "WHERE datname=current_database() AND application_name LIKE 'lab-worker-%'"))
                    snapshot["api_connections"] = db.scalar(text("SELECT count(*) FROM pg_stat_activity "
                        "WHERE datname=current_database() AND application_name LIKE 'bench-api-%'"))
                samples.append(snapshot)
                return len(rows) == 2 and all(state == "TERMINAL" for state, _ in rows)

            wait_for(finished, bool, seconds=150)
            paired_wall = (time.monotonic() - began) * 1000
            (a_lat, a_state), (b_lat, b_state) = p1.result(), p2.result()
            inventory_latency = p3.result()
        jobs = []
        for actor, identifier in expected:
            result = summary(a, data, actor, identifier)
            attempt = operational_attempt(data, identifier, 1)
            events = progress(a, data, actor, identifier)["events"]
            accepted_at = datetime.fromisoformat(events[0]["occurred_at"])
            jobs.append(dict(id=identifier, queue_ms=(attempt.started_at - accepted_at).total_seconds()*1000,
                run_ms=(attempt.closed_at - attempt.started_at).total_seconds()*1000, state=result["status"],
                engines=[dict(method=e["method"], complete=e["complete"], reason=e["diagnostic"]["termination_reason"])
                         for e in result["executions"]]))
        peak = {key: max(s[key] for s in samples) for key in ("memory_peak", "group_rss_bytes", "largest_process_rss",
            "pids_current", "group_processes", "group_cpu_throttled_us", "group_cpu_usage_us", "active",
            "worker_connections", "api_connections", "oom", "oom_kill", "host_cpu_pressure", "group_cpu_pressure")}
        peak["min_host_available"] = min(s["host_available"] for s in samples)
        assert peak["worker_connections"] <= 4 and peak["active"] <= capacity
        report = dict(capacity=capacity, pieces=pieces, wall_ms=paired_wall, jobs=jobs, peak=peak,
                      limits=lab.profile, progress=timing(a_lat+b_lat), inventory=timing(inventory_latency),
                      observed_states=sorted(a_state|b_state), ff=[motor(tmp_path, order) for order in orders[:2]],
                      worker_logs=[line.split("worker_v2_closed ", 1)[1]
                          for number in (1, 2) for line in data.services.read_log(f"lab-worker-{number}").splitlines()
                          if "worker_v2_closed " in line])
        if capacity == 1:
            ff_a, ff_b = report["ff"]
            assert max(ff_a["start_ns"], ff_b["start_ns"]) >= min(ff_a["end_ns"], ff_b["end_ns"])
        with data.sessions() as db:
            assert db.get(Plancha, 1).cantidad == 4
            assert db.scalar(select(func.count()).select_from(MovimientoInventario)) == 0
        print("parallel_benchmark " + json.dumps(report))


@LAB
@pytest.mark.parametrize("pieces", [20, 40, 100])
@pytest.mark.parametrize("capacity", [1, 2])
def test_same_load_with_one_and_two_slots(worker_db, tmp_path, capacity, pieces):
    data = worker_db
    activate(data)
    orders = orders_for(data, pieces)
    _, a = data.services.api("bench-api-a")
    _, b = data.services.api("bench-api-b")
    warehouse = data.services.stack.enter_context(httpx.Client(base_url=b.base_url, timeout=8))
    with isolated_slice(data, capacity) as (lab, start):
        for number in (1, 2):
            start(number, tmp_path)
        began = time.monotonic()
        identifiers = start_pair(a, b, data, orders)

        def measure(client, actor, identifier):
            values, states = [], set()
            for _ in range(60):
                start_at = time.perf_counter()
                states.add(progress(client, data, actor, identifier)["state"])
                values.append((time.perf_counter() - start_at) * 1000)
                time.sleep(.045)
            return values, states

        def measure_warehouse():
            values = []
            for _ in range(120):
                start_at = time.perf_counter()
                assert warehouse.get(INV, headers=data.headers["L"]).status_code == 200
                values.append((time.perf_counter() - start_at) * 1000)
                time.sleep(.025)
            return values

        samples = []
        expected = list(zip(("A", "O"), identifiers))
        with ThreadPoolExecutor(3) as queries:
            p1 = queries.submit(measure, a, *expected[0])
            p2 = queries.submit(measure, b, *expected[1])
            p3 = queries.submit(measure_warehouse)
            def finished():
                snapshot = lab.sample(include_processes=True)
                with data.sessions() as db:
                    rows = db.execute(select(OptimizationWorkerJob.state, OptimizationWorkerJob.slot)
                                      .where(OptimizationWorkerJob.comparison_id.in_(identifiers))).all()
                    snapshot["active"] = sum(slot is not None for _, slot in rows)
                    snapshot["worker_connections"] = db.scalar(text("SELECT count(*) FROM pg_stat_activity "
                        "WHERE datname=current_database() AND application_name LIKE 'lab-worker-%'"))
                    snapshot["api_connections"] = db.scalar(text("SELECT count(*) FROM pg_stat_activity "
                        "WHERE datname=current_database() AND application_name LIKE 'bench-api-%'"))
                samples.append(snapshot)
                return len(rows) == 2 and all(state == "TERMINAL" for state, _ in rows)

            wait_for(finished, bool, seconds=150)
            paired_wall = (time.monotonic() - began) * 1000
            (a_lat, a_state), (b_lat, b_state) = p1.result(), p2.result()
            inventory_latency = p3.result()

