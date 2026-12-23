"""Authenticated "ordinary user" probe of the banking API (Member 3).

Why it exists: some failures leave /health green while real requests fail or crawl (a bad release
breaks every logged-in request; a slow query delays only one endpoint; a too-small concurrency limit
rejects parallel requests). A deterministic health check therefore also performs what a customer
does: log in, list accounts, list transactions.

Configured only when API_PROBE_USER and API_PROBE_PASSWORD are set (fake demo users from
`python -m banking.seed`; never real credentials). Not configured = the check stays /health only.

Safety: the token lives in memory only; the password and token are never returned, logged or put in
an error text; only the fixed local API address is contacted; only GET requests (and the login POST).
"""
from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request

from monitor import env

USER_ENV, PASSWORD_ENV = "API_PROBE_USER", "API_PROBE_PASSWORD"
PATHS = ("/accounts", "/transactions")      # one cheap read each; the second is the slow-query target
TIMEOUT = 3.0


def configured(environ=None) -> bool:
    source = environ if environ is not None else __import__("os").environ
    return bool(source.get(USER_ENV) and source.get(PASSWORD_ENV))


class UserFlowProbe:
    def __init__(self, base_url: str, username: str, password: str, timeout: float = TIMEOUT,
                 opener=urllib.request.urlopen, clock=time.perf_counter):
        if not base_url.startswith("http://127.0.0.1:") and not base_url.startswith("http://localhost:"):
            raise ValueError("The probe only contacts the local API.")
        self.base_url, self._user, self._password = base_url.rstrip("/"), username, password
        self.timeout, self._open, self._clock = timeout, opener, clock
        self._token: str | None = None
        self._lock = threading.Lock()

    # -- one HTTP call: (status or None, seconds)
    def _call(self, method: str, path: str, body: dict | None = None, token: str | None = None):
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(self.base_url + path, data=data, method=method)
        if data is not None:
            request.add_header("Content-Type", "application/json")
        if token:
            request.add_header("Authorization", f"Bearer {token}")
        started = self._clock()
        try:
            with self._open(request, timeout=self.timeout) as response:
                status, payload = response.status, response.read(65536)
        except urllib.error.HTTPError as exc:
            status, payload = exc.code, b""
        except (urllib.error.URLError, OSError, TimeoutError):
            return None, self._clock() - started, b""
        return status, self._clock() - started, payload

    def _login(self):
        status, seconds, payload = self._call("POST", "/login", {"username": self._user, "password": self._password})
        if status == 200:
            try:
                self._token = json.loads(payload).get("access_token")
            except (ValueError, AttributeError):
                self._token = None
            if self._token:
                return 200
            return 502
        self._token = None
        return status

    def run(self) -> dict:
        """{"ok", "status" ("ok"|"login_failed"|"http_error"|"unreachable"), "http_status", "latency_ms"}"""
        with self._lock:
            worst, slowest = 200, 0.0
            for path in PATHS:
                if not self._token:
                    code = self._login()
                    if code != 200:
                        return self._result(False, "unreachable" if code is None else "login_failed", code, slowest)
                status, seconds, _ = self._call("GET", path, token=self._token)
                if status == 401:                       # token expired or revoked: log in once more
                    self._token = None
                    if self._login() == 200:
                        status, seconds, _ = self._call("GET", path, token=self._token)
                slowest = max(slowest, seconds)
                if status is None:
                    return self._result(False, "unreachable", None, slowest)
                if status != 200:
                    worst = max(worst, status)
            return self._result(worst == 200, "ok" if worst == 200 else "http_error", worst, slowest)

    @staticmethod
    def _result(ok: bool, status: str, http_status, seconds: float) -> dict:
        return {"ok": ok, "status": status, "http_status": http_status, "latency_ms": round(seconds * 1000, 1)}


_probe: UserFlowProbe | None = None


def run_configured(environ=None) -> dict | None:
    """Result of the configured probe, or None when it is not configured."""
    global _probe
    source = environ if environ is not None else __import__("os").environ
    if not configured(source):
        return None
    base = f"http://127.0.0.1:{env.host_port('API_HOST_PORT', 8000)}"
    if _probe is None or _probe.base_url != base or _probe._user != source[USER_ENV]:
        _probe = UserFlowProbe(base, source[USER_ENV], source[PASSWORD_ENV])
    return _probe.run()
