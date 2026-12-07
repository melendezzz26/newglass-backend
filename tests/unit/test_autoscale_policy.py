from uuid import uuid4
from datetime import datetime

import pytest

from scripts.autoscale_heroku import HerokuFormation
from scripts.autoscale_heroku_telemetry import STAGING_HOST, Telemetry
from scripts.autoscale_policy import Bounds, Formation, Queue, Web, decide


def test_axes_use_different_signals_and_obey_budget():
    now = 500
    web = Web(now, 60, 12, 850, 0)
    queued = Queue(8, 40, 2, 0, 2, 15, 11)
    limits = Bounds(budget_usd=250, high_samples=1)
    worker = decide(Formation(1, 2), queued, web, {}, limits, now)
    assert worker.axis == "worker" and worker.target == Formation(1, 3)
    http = decide(Formation(1, 2), Queue(0, 0, 1, 0, 2, 15, 11), web, {}, limits, now)
    assert http.axis == "web" and http.target == Formation(2, 2)
    assert decide(Formation(1, 2), queued, web, {}, Bounds(high_samples=1), now) is None
    assert limits.allows(Formation(2, 4)) and not limits.allows(Formation(2, 5))


def test_stale_or_saturated_metrics_and_untrusted_worker_pause_scaling():
    now = 500
    limits = Bounds(budget_usd=250, high_samples=1)
    web = Web(now - 60, 100, 50, 1000, 0)
    assert decide(Formation(1, 2), Queue(0, 0, 1, 0, 2, 20, 8), web, {}, limits, now) is None
    assert decide(Formation(1, 2), Queue(100, 50, 2, 1, 2, 20, 8), web, {}, limits, now) is None
    assert decide(Formation(1, 2), Queue(100, 50, 2, 0, 2, 20, 25), web, {}, limits, now) is None
    assert decide(Formation(1, 2), Queue(100, 50, 2, 0, 1, 20, 8), web, {}, limits, now) is None


def test_quiet_period_and_cooldown():
    limits = Bounds(budget_usd=250, cooldown_seconds=5, down_seconds=10, high_samples=1)
    queue = Queue(0, 0, 0, 0, 2, 0, 8)
    formation = Formation(1, 2)
    state = {"last_applied_at": 500}
    assert decide(formation, queue, None, state, limits, 501) is None
    assert decide(formation, queue, None, state, limits, 509) is None
    drained = decide(formation, queue, None, state, limits, 511)
    assert drained.target == Formation(1, 1)


def test_heroku_adapter_patches_only_requested_quantity_and_rejects_tier_drift(monkeypatch):
    provider = HerokuFormation(str(uuid4()), "qa-placeholder")
    calls = []
    web_size = "Standard-1X"
    worker_count = 2

    def imitate(path="", updates=None):
        if updates:
            calls.append((path, updates))
            return []
        response = {
            "": {"id": provider.app_id, "name": "newglass-api-staging", "space": None, "maintenance": False},
            "/formation": [{"type": "web", "quantity": 1, "size": web_size},
                           {"type": "worker", "quantity": worker_count, "size": "Standard-2X"}],
            "/dynos": [{"type": "web", "name": "web.1", "state": "up", "size": web_size}] + [
                {"type": "worker", "name": f"worker.{i}", "state": "up", "size": "Standard-2X"}
                for i in range(1, worker_count + 1)],
        }
        return response[path]

    monkeypatch.setattr(provider, "_request", imitate)
    provider.set_quantity("worker", Formation(1, 2), Formation(1, 3))
    assert calls == [("/formation", [{"type": "worker", "quantity": 3}])]
    worker_count = 3
    provider.set_quantity("worker", Formation(1, 2), Formation(1, 3))
    assert len(calls) == 1
    web_size = "Basic"
    with pytest.raises(RuntimeError, match="Unexpected Heroku formation"):
        provider.observe()


def test_heroku_router_and_dyno_metrics_have_separate_sources_and_freshness():
    stamp = "2026-11-26T04:49:43.957311+00:00"
    now = datetime.fromisoformat(stamp).timestamp()
    logs = Telemetry()
    logs.accept(f"{stamp} heroku[router]: host={STAGING_HOST} status=200 connect=3ms service=12ms")
    logs.accept(f"{stamp} heroku[router]: host={STAGING_HOST} status=503")
    logs.accept(f"{stamp} heroku[router]: host=production.example status=200 service=999ms")
    source = f"{stamp} heroku[worker.2]: "
    logs.accept(source + "sample#memory_rss=186.50MB sample#load_avg_1m=0.84")
    logs.accept(source + "Error R14 (Memory quota exceeded)")
    logs.accept(source + "Starting process with command …")
    logs.accept(source + "Starting process with command …")
    http, dynos = logs.latest(now)
    assert (http["samples"], http["p95_ms"], http["rps"], http["error_ratio"]) == (1, 15, .2, .5)
    assert (dynos[0]["rss_bytes"], dynos[0]["load_1m"], dynos[0]["r14"], dynos[0]["restarts"]) == (
        round(186.5*1024*1024), .84, 1, 1)
    http, dynos = logs.latest(now + 121)
    assert http is None and "rss_bytes" not in dynos[0] and dynos[0]["r14"] == 1
