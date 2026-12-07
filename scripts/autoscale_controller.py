"""One durable controller for web and workers, with bounded idempotent provider updates."""
from dataclasses import asdict
from urllib.error import URLError
from uuid import uuid4

from .autoscale_policy import Decision, Formation, decide


class Controller:
    def __init__(self, store, provider, bounds, *, retry_seconds=20):
        self.store = store
        self.provider = provider
        self.bounds = bounds
        self.retry_seconds = retry_seconds

    def tick(self, web, *, fixed=False):
        with self.store.exclusive() as db:
            if db is None:
                return None
            observed = self.provider.observe()
            state, now = db.read()
            if not self.bounds.allows(observed.desired):
                raise RuntimeError("Observed formation exceeds the approved bounds")
            pending = state.get("pending")
            if fixed and pending:
                raise RuntimeError("Unfinished autoscaling decision in a fixed-capacity run")
            if pending:
                before, target = (Formation(**pending[key]) for key in ("before", "target"))
                queue = db.queue(max(before.worker, target.worker), target.worker, transitioning=True)
                event = self._advance(db, state, pending, before, target, observed, queue, now)
            else:
                if state.get("confirmed", asdict(observed.desired)) != asdict(observed.desired):
                    raise RuntimeError("Formation changed outside the autoscaler")
                queue = db.queue(observed.desired.worker)
                event = self._plan(db, state, observed, queue, web, now, fixed)
            return dict(at=now, desired=asdict(observed.desired), running=asdict(observed.running),
                        queue=asdict(queue), web=None if web is None else asdict(web), event=event)

    def _plan(self, db, state, observed, queue, web, now, fixed):
        if fixed or not observed.settled():
            return None
        state["confirmed"] = asdict(observed.desired)
        decision = decide(observed.desired, queue, web, state, self.bounds, now)
        if decision is None:
            db.write(state)
            return None
        drain = decision.axis == "worker" and decision.target.worker < decision.before.worker
        pending = dict(id=uuid4().hex, **asdict(decision), created_at=now,
                       phase="draining" if drain else "prepared", attempts=0)
        state["pending"] = pending
        event = dict(kind=pending["phase"], **pending)
        db.write(state, event, prepare=decision)
        return event

    def _advance(self, db, state, pending, before, target, observed, queue, now):
        if (not self.bounds.allows(target) or not self.bounds.allows(before)
                or observed.desired not in (before, target)):
            raise RuntimeError("Formation drift or pending target outside the approved budget")
        if pending["phase"] == "draining":
            if observed.desired != before or queue.blocked:
                raise RuntimeError("Unexpected formation or blocked work during drain")
            if queue.running:
                return None
            pending["phase"] = "prepared"
            event = dict(kind="drained", **pending)
            db.write(state, event, move_to_patch=True)
            return event
        if observed.desired == target:
            if not observed.settled() or queue.ready < target.worker:
                return None
            if queue.blocked:
                raise RuntimeError("Blocked work prevents capacity reconciliation")
            state.pop("pending")
            state["confirmed"] = asdict(target)
            state["last_applied_at"] = now
            state.pop(pending["axis"] + "_idle_since", None)
            state[pending["axis"] + "_high"] = 0
            event = dict(kind="applied", **pending)
            lanes = (before.worker, target.worker) if pending["axis"] == "worker" else None
            db.write(state, event, reconcile=lanes)
            return event
        if (not observed.settled() or queue.blocked or pending["attempts"] >= 3
                or now - pending.get("tried_at", 0) < self.retry_seconds):
            return None
        if target.worker < before.worker and queue.running:
            raise RuntimeError("Work resumed after the drain")
        if (target.worker > before.worker or target.web > before.web) and queue.open_connections >= self.bounds.connection_limit:
            return None
        pending.update(attempts=pending["attempts"] + 1, tried_at=now, phase="sending")
        event = dict(kind="patch_attempt", **pending)
        db.write(state, event, move_to_patch=target.worker < before.worker)
        try:
            self.provider.set_quantity(pending["axis"], before, target)
        except (URLError, OSError, RuntimeError):
            # The result may have been accepted. Reconcile from GET before ever retrying.
            event = dict(kind="patch_unconfirmed", **pending)
            db.write(state, event)
        return event
