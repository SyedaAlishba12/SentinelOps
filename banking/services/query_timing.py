import logging
import time
from contextlib import contextmanager

from banking.fault_hooks.slow_query import apply_query_delay

logger = logging.getLogger("banking-api")

SLOW_QUERY_SECONDS = 1.0


@contextmanager
def query_scope(name: str):
    """Wrap a database query: apply any test delay and log queries that are slow."""
    start = time.monotonic()
    apply_query_delay(name)
    try:
        yield
    finally:
        elapsed = time.monotonic() - start
        if elapsed >= SLOW_QUERY_SECONDS:
            logger.warning("Slow query: %s took %.2fs", name, elapsed)