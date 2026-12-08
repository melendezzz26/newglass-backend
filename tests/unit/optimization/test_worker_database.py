"""Lease signalling must not depend on a blocked heartbeat thread."""
from app.modules.optimization.infrastructure import worker_database


def test_lease_expires_without_another_database_round_trip(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(worker_database, "monotonic", lambda: now[0])
    cancel = worker_database.LeaseCancellation(now[0])
    now[0] = 5.0
    cancel.renew(now[0])
    now[0] = 12.0
    assert not cancel.is_set()
    now[0] = 15.0
    assert cancel.is_set()
    cancel.renew(20.0)
    assert cancel.is_set()
