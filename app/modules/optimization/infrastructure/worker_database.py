"""Bounded reconnects for transactions whose replay checks durable state."""
from time import monotonic, sleep
from threading import Event, Lock

from sqlalchemy.exc import OperationalError

from ..application.errors import WorkerDatabaseOffline
from .worker_jobs import HEARTBEAT_LIMIT


class LeaseCancellation(Event):
    """A calculator can stop on expiry even if the heartbeat thread is in I/O."""

    def __init__(self, checked_at):
        super().__init__()
        self._renewal = Lock()
        self.renew(checked_at)

    def renew(self, checked_at):
        with self._renewal:
            self._deadline = checked_at + HEARTBEAT_LIMIT.total_seconds()

    def is_set(self):
        with self._renewal:
            if monotonic() >= self._deadline:
                self.set()  # Later communication cannot thaw a stopped calculation.
            return super().is_set()


def connection_lost(error):
    if not isinstance(error, OperationalError):
        return False
    state = getattr(error.orig, "sqlstate", None)
    return error.connection_invalidated or state is None or state.startswith("08") or state in {
        "57P01", "57P02", "57P03", "55000",  # shutdown/startup or database disallowing connections
    }


def retry_connection(operation):
    # Keep this budget within the existing lease. Every attempt must still
    # obtain the row lock and present a fresh token and generation.
    deadline = monotonic() + HEARTBEAT_LIMIT.total_seconds() / 2
    while True:
        try:
            return operation()
        except OperationalError as error:
            remaining = deadline - monotonic()
            if not connection_lost(error):
                raise
            if remaining <= 0:
                raise WorkerDatabaseOffline() from error
            sleep(min(.25, remaining))
