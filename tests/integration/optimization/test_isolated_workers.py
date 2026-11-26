"""Separate real kernel cgroups, one PostgreSQL 17 queue, and no remote reads."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
import json
from math import ceil
import os
from pathlib import Path
from secrets import token_urlsafe
import signal
import subprocess
import sys
import time
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import func, select, text

from app.models import MovimientoInventario, OptimizationWorkerJob, Plancha, Usuario
from app.modules.optimization.application.errors import RunError
from app.modules.optimization.infrastructure.parallel_lab import counters
from app.modules.optimization.infrastructure.process_lifecycle import process_identity
from app.modules.optimization.infrastructure.worker_jobs import (WorkerClaim, configure_isolated_capacity,
                                                                   configure_lab_capacity, enable_pilot)
from app.modules.optimization.infrastructure.worker_profiles import PROCESS_PROFILE
from app.shared.security import hash_password
from .test_comparison_v2_http_restart import (BASE, accept, activate, cancellation, operational_attempt,
                                               queue_state, summary, wait_for, wait_running, worker_db)  # noqa: F401
from .test_parallel_lab import assert_overlap, motor, orders_for, progress, start_pair, systemd

ISOLATED = pytest.mark.skipif(os.environ.get("NEWGLASS_TEST_ISOLATED_WORKERS") != "1",
                             reason="Requires independent cgroups in a local Linux systemd user session")
METHODS = ["FF", "BF", "WF", "HF", "M5", "M6-BS"]


@contextmanager
def start_workers(data, folder, lanes, *, partners=(), holds=(), bounded=False):
    services = []
    scope_prefix = "newglass-separate-" + uuid4().hex[:10]
    try:
        for lane in lanes:
            name = f"{scope_prefix}-{lane}.scope"
            log = folder / (name + ".log")
            temp = folder / name
            temp.mkdir()
            limits = [] if bounded else ["--property=MemoryMax=512M", "--property=MemorySwapMax=0",
                                         "--property=CPUQuota=100%", "--property=TasksMax=96"]
            with log.open("w", encoding="utf8") as output:
                launcher = subprocess.Popen(["systemd-run", "--user", "--scope", "--quiet", f"--unit={name}",
                    *limits, sys.executable, "-B", "-m", "tests.e2e_parallel_worker",
                    "--bounded-worker" if bounded else "--isolated-worker", str(lane)],
                    cwd=Path(__file__).resolve().parents[3],
                    env={**data.services.environment, "PGAPPNAME": f"separated-{lane}", "QA_LAB_FILES": str(folder),
                         "TMPDIR": str(temp),
                         "QA_LAB_PARTNERS": ",".join(map(str, partners)), "QA_LAB_HOLDS": ",".join(map(str, holds))},
                    stdout=output, stderr=subprocess.STDOUT)
            services.append((name, launcher, log))

            def ready():
                content = log.read_text(encoding="utf8")
                assert launcher.poll() is None, content
                return "worker_v2_ready" in content

            wait_for(ready, bool, seconds=25)
        paths = [Path("/sys/fs/cgroup") / systemd("show", name, "-p", "ControlGroup", "--value").lstrip("/")
                 for name, _, _ in services]
        assert len({path.stat().st_ino for path in paths}) == len(lanes)
        yield paths, services
    finally:
        for name, proc, _ in services:
            if proc.poll() is None:
                systemd("stop", name)
            proc.wait(timeout=12)


def configure(data, capacity, *, bounded=False):
    with data.uow() as tx:
        if bounded:
            configure_isolated_capacity(tx, enabled=capacity == 2, profile=PROCESS_PROFILE)
        else:
            configure_isolated_capacity(tx, enabled=capacity == 2)


def sampling(paths, data):
    row = dict(rss=[], memory=[], cpu=[], oom=[], oom_kill=[], tasks=[])
    for path in paths:
        rss = 0
        for pid in (path / "cgroup.procs").read_text().split():
            try:
                rss += int(Path(f"/proc/{pid}/statm").read_text().split()[1]) * os.sysconf("SC_PAGE_SIZE")
            except (FileNotFoundError, ProcessLookupError):
                pass
        memory = counters(path / "memory.events")
        row["rss"].append(rss)
        row["memory"].append(int((path / "memory.peak").read_text()))
        row["cpu"].append(counters(path / "cpu.stat")["usage_usec"])
        row["oom"].append(memory["oom"])
        row["oom_kill"].append(memory["oom_kill"])
        row["tasks"].append(int((path / "pids.current").read_text()))
    with data.sessions() as db:
        row["connections"] = db.scalar(text("SELECT count(*) FROM pg_stat_activity "
            "WHERE datname=current_database() AND application_name LIKE 'separated-%'"))
        row["active"] = db.scalar(select(func.count()).select_from(OptimizationWorkerJob)
                                  .where(OptimizationWorkerJob.slot.is_not(None)))
    return row


def terminals(data, identifiers):
    with data.sessions() as db:
        return all(db.get(OptimizationWorkerJob, identifier).state == "TERMINAL" for identifier in identifiers)


def stock_unchanged(data, quantity):
    with data.sessions() as db:
        assert db.get(Plancha, 1).cantidad == quantity
        assert db.scalar(select(func.count()).select_from(MovimientoInventario)) == 0


@ISOLATED
@pytest.mark.parametrize("pieces", [20, 40, 100, 200, 300])
@pytest.mark.parametrize("capacity", [1, 2])
def test_isolated_load(worker_db, tmp_path, capacity, pieces):
    data = worker_db
    activate(data)
    configure(data, capacity)
    orders = orders_for(data, pieces)
    quantity = max(4, ceil(pieces / 30))
    with data.sessions.begin() as db:
        db.get(Plancha, 1).cantidad = quantity
    _, api = data.services.api("isolated-benchmark")
    a, b = operator_logins(data, api)
    with start_workers(data, tmp_path, tuple(range(1, capacity + 1))) as (paths, services):
        began = time.monotonic()
        identifiers = start_pair(a, b, data, orders)
        samples = []

        def measure():
            samples.append(sampling(paths, data))
            return terminals(data, identifiers)

        wait_for(measure, bool, seconds=240)
        wall_ms = (time.monotonic() - began) * 1000
        peaks = [max(row["rss"][i] for row in samples) for i in range(capacity)]
        peak_total = max(sum(row["rss"]) for row in samples)
        active = max(row["active"] for row in samples)
        connection_peak = max(row["connections"] for row in samples)
        assert active == capacity and connection_peak <= 2 * capacity
        native = [motor(tmp_path, order) for order in orders[:2]]
        assert all(native)
        overlap_ms = max(0, min(x["end_ns"] for x in native) - max(x["start_ns"] for x in native)) / 1e6
        if capacity == 1:
            assert overlap_ms == 0
        jobs = [summary(api, data, actor, identifier) for actor, identifier in zip(("A", "O"), identifiers)]
        attempts = [operational_attempt(data, identifier, 1) for identifier in identifiers]
        simultaneous_ms = max(0, (min(x.closed_at for x in attempts) -
                                   max(x.started_at for x in attempts)).total_seconds() * 1000)
        assert bool(simultaneous_ms) == (capacity == 2)
        for actor, identifier, job in zip(("A", "O"), identifiers, jobs):
            assert job["supervisor_stopped"]
            journal = progress(api, data, actor, identifier)
            assert [event["method"] for event in journal["events"] if event["kind"] == "ENGINE_FINISHED"] == METHODS
        stock_unchanged(data, quantity)
        assert all(not any(row["oom"] + row["oom_kill"]) for row in samples)
        results = [[(e["method"], e["placed_units"], e["diagnostic"]["termination_reason"]) for e in j["executions"]]
                   for j in jobs]
        report = dict(capacity=capacity, pieces=pieces, wall_ms=wall_ms, ff_overlap_ms=overlap_ms,
                      comparison_overlap_ms=simultaneous_ms,
                      ff=native, run_ms=[(x.closed_at-x.started_at).total_seconds()*1000 for x in attempts],
                      max_active=active, rss_per_worker=peaks, rss_total=peak_total, connections=connection_peak,
                      memory_cgroup=samples[-1]["memory"], cpu_us=samples[-1]["cpu"],
                      oom=samples[-1]["oom"], oom_kill=samples[-1]["oom_kill"], tasks=samples[-1]["tasks"],
                      worker_logs=[line for _, _, log in services for line in log.read_text().splitlines()
                                   if "worker_v2_closed" in line], results=results)
        print("isolated_benchmark " + json.dumps(report), flush=True)
        assert all(e["complete"] for j in jobs for e in j["executions"]), results


def operator_logins(data, api):
    """Use two real, independent logins under the same Operario role."""
    credentials = {}
    with data.sessions.begin() as db:
        for actor in ("A", "O"):
            user = db.get(Usuario, data.actors[actor])
            user.id_rol = data.role_ids["O"]
            password = token_urlsafe(18)
            user.password_hash = hash_password(password)
            credentials[actor] = {"username": user.usuario, "password": password}
    clients = [data.services.stack.enter_context(httpx.Client(base_url=api.base_url, timeout=8)) for _ in credentials]
    for (actor, credential), client in zip(credentials.items(), clients):
        login = client.post("/api/auth/login", json=credential)
        assert login.status_code == 200
        session = login.json()
        assert session["usuario"]["rol"] == "Operario"
        data.headers[actor] = {"Authorization": "Bearer " + session["access_token"]}
    return clients


@ISOLATED
@pytest.mark.parametrize("bounded", [False, True], ids=["cgroup", "bounded"])
def test_isolated_overlap_cancel_reconnect_and_crash(worker_db, tmp_path, bounded):
    data = worker_db
    activate(data)
    configure(data, 2, bounded=bounded)
    orders = orders_for(data, 100 if bounded else 20)
    _, api = data.services.api("isolated-users")
    a, b = operator_logins(data, api)
    first = accept(a, data, "A", order=orders[0], key="isolated-first")
    assert first.status_code == 201
    first_id = first.json()["comparison_id"]
    with start_workers(data, tmp_path, (1, 2), partners=orders[:2], holds=orders[:2], bounded=bounded) as (paths, _):
        wait_running(a, data, "A", first_id)
        second = accept(b, data, "O", order=orders[1], key="isolated-second")
        assert second.status_code == 201
        ids = [first_id, second.json()["comparison_id"]]
        wait_for(lambda: [motor(tmp_path, order) for order in orders[:2]], all, seconds=60)
        overlap = assert_overlap([motor(tmp_path, order) for order in orders[:2]])
        print("isolated_real_overlap " + json.dumps(overlap), flush=True)
        attempts = [operational_attempt(data, identifier, 1) for identifier in ids]
        assert all(any(str(x.owner_identity["pid"]) in (path / "cgroup.procs").read_text().split() for path in paths)
                   for x in attempts)
        assert {queue_state(a, data, "A", ids[0]), queue_state(b, data, "O", ids[1])} == {"RUNNING"}
        assert a.get(f"{BASE}/{ids[1]}", headers=data.headers["A"]).status_code == 404
        assert cancellation(b, data, "O", summary(a, data, "A", ids[0])).status_code == 404
        assert accept(b, data, "O", order=orders[0], key="isolated-same-order").status_code == 409
        with pytest.raises(RunError, match="cierre"):
            configure(data, 1, bounded=bounded)
        cursor = progress(b, data, "O", ids[1])["next_sequence"]
        assert cancellation(a, data, "A", summary(a, data, "A", ids[0])).status_code == 202
        wait_for(lambda: queue_state(a, data, "A", ids[0]), lambda state: state == "TERMINAL")
        assert summary(a, data, "A", ids[0])["cancellation_status"] == "CANCELLED"
        assert queue_state(b, data, "O", ids[1]) == "RUNNING"
        (tmp_path / f"resume-{orders[1]}").touch()
        wait_for(lambda: queue_state(b, data, "O", ids[1]), lambda state: state == "TERMINAL")
        assert all(e["complete"] for e in summary(b, data, "O", ids[1])["executions"])
        with httpx.Client(base_url=api.base_url, timeout=8) as reconnected:
            recovered = reconnected.get(f"{BASE}/{ids[1]}/progress", params={"after_sequence": cursor},
                                        headers=data.headers["O"])
            assert recovered.status_code == 200 and recovered.json()["state"] == "TERMINAL"
            assert recovered.json()["events"][-1]["kind"] == "TERMINAL"
        stock_unchanged(data, 4)

    # A second test-owned worker process is killed during FF. Its namespace
    # cannot prove a durable join and the surviving slot still has capacity.
    crash = accept(a, data, "A", order=orders[2], key="isolated-crash").json()["comparison_id"]
    with start_workers(data, tmp_path, (1,), holds=orders[2:], bounded=bounded):
        wait_for(lambda: motor(tmp_path, orders[2]), bool, seconds=60)
        attempt = operational_attempt(data, crash, 1)
        pid = attempt.owner_identity["pid"]
        assert process_identity(pid) == attempt.owner_identity
        os.kill(pid, signal.SIGKILL)
    with start_workers(data, tmp_path, (1, 2), bounded=bounded):
        wait_for(lambda: queue_state(a, data, "A", crash), lambda state: state == "RECOVERY_BLOCKED", seconds=25)
        with data.uow() as tx:
            with pytest.raises(RunError, match="cierre"):
                tx.worker_jobs.heartbeat(crash, WorkerClaim(attempt.owner_token, 1))
        with data.sessions() as db:
            blocked = db.get(OptimizationWorkerJob, crash)
            assert (blocked.slot, blocked.generation) == (1, 1)
        other = accept(b, data, "O", order=orders[0], key="isolated-after-crash").json()["comparison_id"]
        wait_for(lambda: queue_state(b, data, "O", other), lambda state: state == "TERMINAL")
        assert all(e["complete"] for e in summary(b, data, "O", other)["executions"])
        assert queue_state(a, data, "A", crash) == "RECOVERY_BLOCKED"
        stock_unchanged(data, 4)


@ISOLATED
@pytest.mark.parametrize("bounded", [False, True], ids=["cgroup", "bounded"])
def test_isolated_workers_do_not_double_consume_shared_stock(worker_db, tmp_path, bounded):
    data = worker_db
    activate(data)
    configure(data, 2, bounded=bounded)
    _, api = data.services.api("isolated-shared-stock")
    a, b = operator_logins(data, api)
    orders = [data.orders[actor] for actor in ("A", "O")]
    identifiers = start_pair(a, b, data, orders)
    with start_workers(data, tmp_path, (1, 2), bounded=bounded):
        wait_for(lambda: terminals(data, identifiers), bool)
        stock_unchanged(data, 1)
        selections = []
        for actor, identifier, client in zip(("A", "O"), identifiers, (a, b)):
            result = summary(client, data, actor, identifier)
            assert all(e["complete"] for e in result["executions"])
            selected = client.put(f"{BASE}/{identifier}/selection", headers=data.headers[actor], json={
                "execution_id": result["executions"][0]["execution_id"], "expected_version": result["version"]})
            assert selected.status_code == 200, selected.text
            selections.append(selected.json())

        def confirm(client, actor, identifier, selected):
            headers = {**data.headers[actor], "Idempotency-Key": "isolated-shared-confirm"}
            return client.post(f"{BASE}/{identifier}/confirm", headers=headers, json={
                "execution_id": selected["selected_execution_id"], "expected_version": selected["version"]})

        args = list(zip((a, b), ("A", "O"), identifiers, selections))
        with ThreadPoolExecutor(2) as requests:
            responses = list(requests.map(lambda values: confirm(*values), args))
        assert sorted(response.status_code for response in responses) == [200, 409]
        winner = next(i for i, response in enumerate(responses) if response.status_code == 200)
        replay = confirm(*args[winner])
        assert replay.status_code == 200 and replay.json() == responses[winner].json()
        with data.sessions() as db:
            assert db.get(Plancha, 1).cantidad == 0
            assert db.scalar(select(func.count()).select_from(MovimientoInventario)) == 1


def test_isolated_mode_rejects_legacy_switch_and_preserves_one_slot(worker_db):
    data = worker_db
    activate(data)
    configure(data, 2)
    with data.uow() as tx:
        with pytest.raises(RunError, match="acreditado"):
            tx.worker_jobs.next_waiting()
        with pytest.raises(RunError, match="solo admite V2"):
            enable_pilot(tx, mixed=True)
        with pytest.raises(RunError, match="workers aislados"):
            configure_lab_capacity(tx, None)
    configure(data, 1)
    with data.uow() as tx:
        assert [slot.id for slot in tx.worker_jobs.slots()] == [1]
