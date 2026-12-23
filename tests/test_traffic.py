import json
import threading
import time
import types
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from socketserver import ThreadingMixIn

import pytest

from experiments import traffic


class Server(ThreadingMixIn, HTTPServer):
    daemon_threads = True


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body=b"[]"):
        self.send_response(code)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        type(self).logins.append(body)
        self._send(200, b'{"access_token": "t"}') if body["password"] == "pw" else self._send(401)

    def do_GET(self):
        type(self).paths.append((self.path, self.headers.get("Authorization")))
        self._send(type(self).status)


@pytest.fixture
def api():
    Handler.logins, Handler.paths, Handler.status = [], [], 200
    server = Server(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


def test_clients_log_in_and_read_only_authenticated_endpoints(api, tmp_path):
    stop = tmp_path / "s"
    threading.Timer(0.7, lambda: stop.write_text("x")).start()
    result = traffic.run_traffic(api, "ali", "pw", 3, 30, stop, think=0.05)
    assert result["errors"] == 0 and result["requests"] > 10 and result["clients"] == 3
    assert {p for p, _ in Handler.paths} == {"/accounts", "/transactions"}
    assert {a for _, a in Handler.paths} == {"Bearer t"} and len(Handler.logins) == 3


def test_errors_are_counted_not_raised(api, tmp_path):
    Handler.status = 503
    result = traffic.run_traffic(api, "ali", "pw", 2, 1, tmp_path / "s", think=0.05)
    assert result["errors"] == result["requests"] - 2          # every read failed; the two logins worked


def test_wrong_password_never_sends_other_requests(api, tmp_path):
    result = traffic.run_traffic(api, "ali", "nope", 1, 1.2, tmp_path / "s")
    assert Handler.paths == [] and result["errors"] == result["requests"]


def test_stops_at_the_deadline_and_survives_a_dead_server(tmp_path):
    began = time.monotonic()
    result = traffic.run_traffic("http://127.0.0.1:9", "a", "b", 2, 1, tmp_path / "s", timeout=0.3)
    assert time.monotonic() - began < 6 and result["errors"] == result["requests"]


def test_client_count_is_capped(api, tmp_path):
    stop = tmp_path / "s"
    stop.write_text("x")
    assert traffic.run_traffic(api, "a", "pw", 10_000, 5, stop)["clients"] == traffic.MAX_CLIENTS


@pytest.mark.parametrize("url", ["http://example.com", "https://127.0.0.1:8000", "http://10.0.0.1:8000", "file:///x"])
def test_only_this_machine_is_a_valid_target(url, tmp_path):
    with pytest.raises(ValueError):
        traffic.run_traffic(url, "a", "b", 1, 1, tmp_path / "s")


# ---------------------------------------------------------------- controller
def test_controller_builds_a_safe_command_and_keeps_the_password_off_it(tmp_path, monkeypatch):
    monkeypatch.setenv("API_HOST_PORT", "8123")
    spawned = []
    env = {"API_PROBE_USER": "ali", "API_PROBE_PASSWORD": "hunter2"}
    c = traffic.TrafficController(tmp_path, spawn=lambda cmd, **kw: spawned.append((cmd, kw)) or types.SimpleNamespace(pid=7),
                                  environ=env, clients=4)
    state = c.start("r1")
    cmd, kw = spawned[0]
    assert cmd[1:3] == ["-m", "experiments.traffic"] and "8123" in cmd and "4" in cmd
    assert "hunter2" not in " ".join(cmd) and kw["shell"] is False and kw["env"]["API_PROBE_PASSWORD"] == "hunter2"
    assert state["pid"] == 7 and Path(state["stop_file"]).parent == tmp_path / "traffic"


def test_controller_refuses_without_the_demo_user(tmp_path):
    c = traffic.TrafficController(tmp_path, spawn=lambda *a, **k: pytest.fail("spawned"), environ={})
    with pytest.raises(RuntimeError, match="API_PROBE_USER"):
        c.start("r1")


def test_controller_removes_a_stale_stop_file_and_stop_writes_one(tmp_path):
    env = {"API_PROBE_USER": "a", "API_PROBE_PASSWORD": "b"}
    c = traffic.TrafficController(tmp_path, spawn=lambda *a, **k: types.SimpleNamespace(pid=1), environ=env)
    (tmp_path / "traffic" / "r1.stop").write_text("x")
    state = c.start("r1")
    assert not Path(state["stop_file"]).exists()
    c.stop(state)
    assert Path(state["stop_file"]).exists()


def test_controller_spawn_failure_is_generic(tmp_path):
    def boom(*a, **k):
        raise OSError("secret path")
    c = traffic.TrafficController(tmp_path, spawn=boom, environ={"API_PROBE_USER": "a", "API_PROBE_PASSWORD": "b"})
    with pytest.raises(RuntimeError) as exc:
        c.start("r1")
    assert "secret" not in str(exc.value)


def test_main_exits_quietly_without_credentials(monkeypatch, tmp_path):
    monkeypatch.delenv("API_PROBE_USER", raising=False)
    monkeypatch.delenv("API_PROBE_PASSWORD", raising=False)
    assert traffic.main(["--port", "1", "--stop-file", str(tmp_path / "s")]) == 2
