"""Deterministic policy. Quantities express desired formation, never increments over the API."""
from dataclasses import dataclass
from math import isfinite


@dataclass(frozen=True)
class Formation:
    web: int
    worker: int

    @property
    def monthly_usd(self):
        return 25 * self.web + 50 * self.worker


@dataclass(frozen=True)
class Bounds:
    minimum: Formation = Formation(1, 1)
    maximum: Formation = Formation(2, 4)
    budget_usd: int = 125
    connection_limit: int = 25
    cooldown_seconds: int = 120
    down_seconds: int = 600
    high_samples: int = 3
    oldest_seconds: int = 20
    waiting_threshold: int = 2
    web_p95_ms: int = 400
    web_rps: float = 5
    web_min_samples: int = 20

    def allows(self, formation):
        return (self.minimum.web <= formation.web <= self.maximum.web
                and self.minimum.worker <= formation.worker <= self.maximum.worker
                and 1 <= formation.worker <= 32 and 1 <= formation.web
                and formation.monthly_usd <= self.budget_usd
                and 7 * formation.web + 2 * formation.worker + 2 <= self.connection_limit)

    def __post_init__(self):
        if (not self.allows(self.minimum) or self.maximum.worker > 32 or self.maximum.web > 32
                or min(self.cooldown_seconds, self.down_seconds, self.high_samples,
                       self.oldest_seconds, self.waiting_threshold, self.web_p95_ms,
                       self.connection_limit, self.web_min_samples) <= 0
                or not isfinite(self.web_rps) or self.web_rps <= 0):
            raise ValueError("Invalid autoscaler bounds")


@dataclass(frozen=True)
class Queue:
    waiting: int
    oldest_seconds: float
    running: int
    blocked: int
    ready: int
    mean_runtime_seconds: float
    open_connections: int


@dataclass(frozen=True)
class Web:
    captured_at: float
    samples: int
    rps: float
    p95_ms: float
    error_ratio: float
    utilization: float | None = None

    def recent(self, now):
        stats = (self.captured_at, self.rps, self.p95_ms, self.error_ratio)
        return (all(isfinite(field) for field in stats) and 0 <= now - self.captured_at <= 45
                and self.samples >= 0 and self.rps >= 0 and self.p95_ms >= 0
                and 0 <= self.error_ratio <= 1
                and (self.utilization is None or 0 <= self.utilization <= 1))


@dataclass(frozen=True)
class Decision:
    axis: str
    before: Formation
    target: Formation
    cause: str


def decide(formation, queue, web, state, bounds, now):
    web_recent = web is not None and web.recent(now)
    web_loaded = web_recent and web.samples >= bounds.web_min_samples
    pressure = web_loaded and web.error_ratio < .20 and (
        (web.rps >= bounds.web_rps and web.p95_ms >= bounds.web_p95_ms)
        or (web.utilization is not None and web.utilization >= .8))
    web_idle = web_recent and web.rps <= bounds.web_rps / 2 and web.p95_ms < bounds.web_p95_ms / 2 and (
        web.error_ratio < .02 and (web.utilization is None or web.utilization <= .45))
    worker_busy = (queue.running >= formation.worker and
                   (queue.waiting >= bounds.waiting_threshold or queue.oldest_seconds >= bounds.oldest_seconds
                    or queue.waiting * queue.mean_runtime_seconds >= bounds.oldest_seconds * formation.worker))
    worker_idle = not (queue.waiting or queue.running or queue.blocked)
    new_web_sample = web_recent and web.captured_at > state.get("web_observed_at", 0)
    if new_web_sample:
        state["web_observed_at"] = web.captured_at
    for axis, high, idle in (("web", pressure, web_idle), ("worker", worker_busy, worker_idle)):
        if axis == "worker" or new_web_sample or not web_recent:
            state[axis + "_high"] = state.get(axis + "_high", 0) + 1 if high else 0
        if idle:
            state.setdefault(axis + "_idle_since", now)
        else:
            state.pop(axis + "_idle_since", None)
    if (queue.blocked or queue.ready != formation.worker
            or queue.open_connections >= bounds.connection_limit
            or now - state.get("last_applied_at", 0) < bounds.cooldown_seconds):
        return None
    # Keep axes independent and never introduce more than one new dyno per decision.
    candidates = (
        ("worker", Formation(formation.web, formation.worker + 1), "queue_pressure",
         state["worker_high"] >= bounds.high_samples),
        ("web", Formation(formation.web + 1, formation.worker), "http_pressure",
         state.get("web_high", 0) >= bounds.high_samples),
        ("worker", Formation(formation.web, formation.worker - 1), "queue_quiet",
         now - state.get("worker_idle_since", now) >= bounds.down_seconds),
        ("web", Formation(formation.web - 1, formation.worker), "http_quiet",
         now - state.get("web_idle_since", now) >= bounds.down_seconds),
    )
    return next((Decision(axis, formation, target, reason) for axis, target, reason, enabled in candidates
                 if enabled and bounds.allows(target)), None)
