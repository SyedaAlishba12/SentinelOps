"""The authenticated user-flow probe, tested against a small fake banking API on a real socket."""
import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from socketserver import ThreadingMixIn

import pytest

from monitor import api_probe
from monitor import health_checks as hc
from monitor.api_probe import UserFlowProbe


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Fake(ThreadingMixIn, HTTPServer):
    daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), Handler)
        self.mode = {"health": 200, "login": 200, "accounts": 200, "transactions": 200, "delay": 0.0,
                     "expire_first_token": False}
        self.logins, self.seen = 0, []
        self.valid = set()

    @property
    def port(self):
        return self.server_address[1]


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body=b"{}"):
        self.send_response(code)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        m = self.server.mode
        self.server.seen.append((self.path, self.headers.get("Authorization")))
        if self.path == "/health":
            return self._send(m["health"])
        token = (self.headers.get("Authorization") or "").removeprefix("Bearer ")
        if token not in self.server.valid:
            return self._send(401)
        time.sleep(m["delay"] if self.path == "/transactions" else 0)
        self._send(m[self.path.strip("/")])

    def do_POST(self):
        m = self.server.mode
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.logins += 1
        if m["login"] != 200:
            return self._send(m["login"])
        if body != {"username": "ali", "password": "pw"}:
            return self._send(401)
        token = f"tok{self.server.logins}"
        self.server.valid = {token}
        self._send(200, json.dumps({"access_token": token}).encode())


@pytest.fixture
def api():
    server = Fake()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()


def probe(api, **kw):
    return UserFlowProbe(f"http://127.0.0.1:{api.port}", "ali", "pw", **kw)


def test_healthy_flow_logs_in_once_and_reuses_the_token(api):
    p = probe(api)
    assert p.run()["ok"] is True and p.run()["ok"] is True
    assert api.logins == 1
    assert [path for path, _ in api.seen] == ["/accounts", "/transactions"] * 2


def test_bad_release_shows_up_as_5xx_although_login_works(api):
    api.mode.update(accounts=500, transactions=500)
    r = probe(api).run()
    assert (r["ok"], r["status"], r["http_status"]) == (False, "http_error", 500)


def test_slow_endpoint_is_reflected_in_latency(api):
    api.mode["delay"] = 0.3
    r = probe(api).run()
    assert r["ok"] and r["latency_ms"] >= 300


def test_server_busy_is_an_error(api):
    api.mode["accounts"] = 503
    assert probe(api).run()["http_status"] == 503


def test_failed_login_is_reported_without_credentials(api):
    api.mode["login"] = 503
    r = probe(api).run()
    assert r["status"] == "login_failed" and r["http_status"] == 503
    assert "pw" not in json.dumps(r) and "ali" not in json.dumps(r)


def test_wrong_password_means_login_failed():
    server = Fake()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        r = UserFlowProbe(f"http://127.0.0.1:{server.port}", "ali", "nope").run()
        assert r["status"] == "login_failed" and r["http_status"] == 401
    finally:
        server.shutdown()


def test_expired_token_triggers_one_new_login(api):
    p = probe(api)
    p.run()
    api.valid = set()                                   # the server forgets the token
    assert p.run()["ok"] is True and api.logins == 2


def test_unreachable_api():
    r = UserFlowProbe(f"http://127.0.0.1:{free_port()}", "ali", "pw", timeout=0.5).run()
    assert r["status"] == "unreachable" and r["ok"] is False and r["http_status"] is None


def test_only_the_local_api_may_be_contacted():
    for url in ("http://example.com", "https://127.0.0.1:8000", "http://10.0.0.5:8000"):
        with pytest.raises(ValueError):
            UserFlowProbe(url, "a", "b")


def test_token_and_password_never_appear_in_the_result(api):
    r = probe(api).run()
    assert "tok" not in json.dumps(r)


# ---------------------------------------------------------------- inside the API health check
@pytest.fixture
def wired(api, monkeypatch):
    monkeypatch.setattr(hc, "get_container_info", lambda n: {"found": True, "status": "running", "health": "healthy",
                                                             "image": "x", "started_at": None, "restart_count": 0,
                                                             "error": None})
    monkeypatch.setenv("API_HOST_PORT", str(api.port))
    monkeypatch.setattr(api_probe, "_probe", None)
    return api


def test_without_credentials_the_check_is_health_only(wired, monkeypatch):
    monkeypatch.delenv("API_PROBE_USER", raising=False)
    monkeypatch.delenv("API_PROBE_PASSWORD", raising=False)
    wired.mode["accounts"] = 500
    r = hc.check_api_health()
    assert r["healthy"] is True and "user_flow" not in r


def test_bad_release_makes_the_api_unhealthy_even_though_health_is_green(wired, monkeypatch):
    monkeypatch.setenv("API_PROBE_USER", "ali")
    monkeypatch.setenv("API_PROBE_PASSWORD", "pw")
    wired.mode.update(accounts=500, transactions=500)
    r = hc.check_api_health()
    assert r["healthy"] is False and r["http_status"] == 500 and r["user_flow"] == "http_error"


def test_healthy_flow_keeps_the_api_healthy_and_reports_the_slowest_latency(wired, monkeypatch):
    monkeypatch.setenv("API_PROBE_USER", "ali")
    monkeypatch.setenv("API_PROBE_PASSWORD", "pw")
    wired.mode["delay"] = 0.25
    r = hc.check_api_health()
    assert r["healthy"] is True and r["latency_ms"] >= 250 and r["user_flow"] == "ok"


def test_probe_credentials_never_appear_in_the_health_result(wired, monkeypatch):
    monkeypatch.setenv("API_PROBE_USER", "ali")
    monkeypatch.setenv("API_PROBE_PASSWORD", "pw")
    assert '"pw"' not in json.dumps(hc.check_api_health())
