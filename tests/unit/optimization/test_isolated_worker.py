from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

from app.modules.optimization.application.comparison_limits import MIB
from app.modules.optimization.application.errors import RunError
from app.modules.optimization.infrastructure import isolated_worker


@pytest.fixture
def worker_scope(tmp_path, monkeypatch):
    scope = tmp_path / "parent" / "worker"
    scope.mkdir(parents=True)
    readings = {
        "memory.max": str(512 * MIB),
        "memory.swap.max": "0",
        "memory.current": str(100 * MIB),
        "memory.peak": str(101 * MIB),
        "memory.events": "oom 0\noom_kill 0",
        "pids.max": "96",
        "pids.current": "2",
        "cpu.max": "100000 100000",
        "cpu.stat": "usage_usec 5\nthrottled_usec 0",
        "cpu.pressure": "some avg10=0.00 avg60=0.00 avg300=0.00 total=0",
    }
    for name, value in readings.items():
        (scope / name).write_text(value)
    monkeypatch.setattr(isolated_worker, "CGROUP_ROOT", tmp_path)
    monkeypatch.setattr(isolated_worker.ParallelLab, "membership", lambda: Path("/parent/worker"))
    monkeypatch.setattr(isolated_worker, "process_scope", lambda: "test-scope")
    monkeypatch.setattr(isolated_worker, "configured_policy",
                        lambda: SimpleNamespace(budget=SimpleNamespace(aggregate_rss_bytes=448 * MIB)))
    return scope


@pytest.mark.parametrize(("path", "value"), [
    ("memory.swap.max", "1"),
    ("cpu.max", "max 100000"),
    ("pids.max", "max"),
    ("../memory.max", str(768 * MIB)),
    ("../cpu.max", "100000 100000"),
])
def test_worker_refuses_unproven_isolation(worker_scope, path, value):
    (worker_scope / path).write_text(value)
    with pytest.raises(RunError) as refused:
        isolated_worker.IsolatedWorker.discover(1)
    assert refused.value.code == "RESOURCE_UNAVAILABLE"


def test_worker_stops_admission_on_pressure_and_invalidates_on_oom(worker_scope):
    worker = isolated_worker.IsolatedWorker.discover(1)
    (worker_scope / "memory.current").write_text(str(425 * MIB))
    assert worker.check()["memory_current"] == 425 * MIB
    with pytest.raises(RunError):
        worker.check(admission=True)
    (worker_scope / "memory.current").write_text(str(100 * MIB))
    (worker_scope / "memory.events").write_text("oom 1\noom_kill 1")
    with pytest.raises(RunError):
        worker.check()


@pytest.mark.skipif(sys.platform != "linux", reason="Requires Linux directory flock")
def test_two_lanes_cannot_share_one_resource_budget(worker_scope):
    first = isolated_worker.IsolatedWorker.discover(1)
    second = isolated_worker.IsolatedWorker.discover(2)
    with first.hold(), pytest.raises(RunError, match="ya tiene un worker"):
        with second.hold():
            pytest.fail("Both workers acquired the same resource budget")
    with second.hold():
        assert second.check()["pids_current"] == 2
