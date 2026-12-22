import logging
import time
from collections.abc import Callable

from starlette.responses import JSONResponse

logger = logging.getLogger("banking-api")

FALLBACK_LIMIT = 20  # used only if the setting cannot be read at all
RETRY_AFTER_FAILURE = 5.0  # seconds to wait before trying to read the setting again


class ConcurrencyLimitMiddleware:
    """
    Allow only N requests to be handled at the same moment.
    Extra requests are refused at once with 503 (server busy).
    N comes from the request_concurrency_limit setting.
    """

    def __init__(self, app, get_limit: Callable[[], int]):
        self.app = app
        self.get_limit = get_limit
        self.in_flight = 0
        self._last_log = 0.0
        self._retry_at = 0.0

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        limit = self._current_limit()

        if self.in_flight >= limit:
            self._log_rejection(limit)
            response = JSONResponse(
                {"detail": "Server busy, please try again shortly"},
                status_code=503,
                headers={"Retry-After": "1"},
            )
            await response(scope, receive, send)
            return

        self.in_flight += 1
        try:
            await self.app(scope, receive, send)
        finally:
            self.in_flight -= 1

    def _current_limit(self) -> int:
        now = time.monotonic()
        if now < self._retry_at:
            return FALLBACK_LIMIT
        try:
            return self.get_limit()
        except Exception:
            # Never let a settings problem take the API down, and do not
            # hammer a database that is already failing.
            self._retry_at = now + RETRY_AFTER_FAILURE
            return FALLBACK_LIMIT

    def _log_rejection(self, limit: int) -> None:
        now = time.monotonic()
        if now - self._last_log >= 1.0:  # at most one line per second
            self._last_log = now
            logger.warning(
                "Request rejected: server busy (in_flight=%d, limit=%d)", self.in_flight, limit
            )