"""Bounded reconnects for transactions whose replay checks durable state."""
from time import monotonic, sleep

from sqlalchemy.exc import OperationalError

from .worker_jobs import HEARTBEAT_LIMIT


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
            if not connection_lost(error) or remaining <= 0:
                raise
            sleep(min(.25, remaining))
