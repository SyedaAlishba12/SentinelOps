"""Unit tests for monitor/health_checks.py. No Docker needed: real sockets talk to
tiny fake API / Redis servers started inside the test."""
import socket
import sys
import threading
import types
from http.server import BaseHTTPRequestHandler, HTTPServer
from socketserver import ThreadingMixIn

import pytest

from monitor import api_probe
from monitor import health_checks as hc
from monitor import monitoring


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def info(status="running", health="healthy", found=True):
    return {"found": found, "status": status, "health": health, "image": "x",
            "started_at": None, "restart_count": 0, "error": None}


@pytest.fixture
def container(monkeypatch):
    """Control what 'Docker' says about every container."""
    state = {"info": info()}
    monkeypatch.setattr(hc, "get_container_info", lambda name: state["info"])
    return state


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("POSTGRES_PASSWORD", "s3cr3t-pw-123")
    monkeypatch.setenv("POSTGRES_USER", "u")
    monkeypatch.setenv("POSTGRES_DB", "d")
    # These tests use fake servers that only answer /health. A real .env may configure the login probe
    # (API_PROBE_USER / API_PROBE_PASSWORD); keep it out of here. tests/test_api_probe.py covers the probe.
    monkeypatch.delenv("API_PROBE_USER", raising=False)
    monkeypatch.delenv("API_PROBE_PASSWORD", raising=False)
    monkeypatch.setattr(api_probe, "_probe", None)


# ---------------------------------------------------------------- fake servers
class _Quiet(BaseHTTPRequestHandler):
    def log_message(self, *a): ...


def start_http(status: int):
    class H(_Quiet):
        def do_GET(self):
            self.send_response(status)
            self.end_headers()
            self.wfile.write(b"{}")

    server = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def start_redis(broken_get=False):
    store = {}

    class Handler(__import__("socketserver").StreamRequestHandler):
        def handle(self):
            while True:
                head = self.rfile.readline()
                if not head:
                    return
                args = []
                for _ in range(int(head[1:])):
                    n = int(self.rfile.readline()[1:])
                    args.append(self.rfile.read(n + 2)[:-2].decode())
                cmd = args[0].upper()
                if cmd == "SET":
                    store[args[1]] = args[2]
                    self.wfile.write(b"+OK\r\n")
                elif cmd == "GET":
                    v = "wrong" if broken_get else store.get(args[1])
                    self.wfile.write(b"$-1\r\n" if v is None else f"${len(v)}\r\n{v}\r\n".encode())
                elif cmd == "DEL":
                    store.pop(args[1], None)
                    self.wfile.write(b":1\r\n")

    class Server(ThreadingMixIn, __import__("socketserver").TCPServer):
        allow_reuse_address = True
        daemon_threads = True

    server = Server(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, store


# ---------------------------------------------------------------- API
def test_api_healthy_when_endpoint_returns_200(container, monkeypatch):
    srv = start_http(200)
    monkeypatch.setenv("API_HOST_PORT", str(srv.server_port))
    r = hc.check_api_health()
    srv.shutdown()
    assert r["healthy"] is True and r["status"] == "running"
    assert r["http_status"] == 200 and r["latency_ms"] >= 0 and r["check_level"] == "behaviour"


def test_api_unhealthy_on_500(container, monkeypatch):
    srv = start_http(500)
    monkeypatch.setenv("API_HOST_PORT", str(srv.server_port))
    r = hc.check_api_health()
    srv.shutdown()
    assert r["healthy"] is False and r["status"] == "unhealthy" and r["http_status"] == 500


def test_api_unreachable_when_nothing_listens(container, monkeypatch):
    monkeypatch.setenv("API_HOST_PORT", str(free_port()))
    r = hc.check_api_health()
    assert r["healthy"] is False and r["status"] == "unreachable"


def test_running_container_is_not_enough_for_api(container, monkeypatch):
    """Container says running+healthy but the app does not answer -> NOT healthy."""
    monkeypatch.setenv("API_HOST_PORT", str(free_port()))
    container["info"] = info("running", "healthy")
    assert hc.check_api_health()["healthy"] is False


# ---------------------------------------------------------------- container gate
@pytest.mark.parametrize("fn", [hc.check_api_health, hc.check_database_health,
                                hc.check_redis_health, hc.check_worker_health])
def test_stopped_container_is_unhealthy_with_its_status(container, fn):
    container["info"] = info("exited", None)
    r = fn()
    assert r["healthy"] is False and r["status"] == "exited" and r["check_level"] == "container"


def test_missing_container_reports_not_found(container):
    container["info"] = info("not_found", None, found=False)
    r = hc.check_redis_health()
    assert r["healthy"] is False and r["status"] == "not_found"


def test_behaviour_check_still_runs_when_docker_unavailable(container, monkeypatch):
    srv = start_http(200)
    monkeypatch.setenv("API_HOST_PORT", str(srv.server_port))
    container["info"] = info("docker_unavailable", None, found=None)
    r = hc.check_api_health()
    srv.shutdown()
    assert r["healthy"] is True


# ---------------------------------------------------------------- Redis
def test_redis_roundtrip_ok_and_cleans_up(container, monkeypatch):
    srv, store = start_redis()
    monkeypatch.setenv("REDIS_HOST_PORT", str(srv.server_address[1]))
    r = hc.check_redis_health()
    srv.shutdown()
    assert r["healthy"] is True and r["roundtrip_ms"] >= 0
    assert store == {}  # health-check key deleted again


def test_redis_wrong_value_is_unhealthy(container, monkeypatch):
    srv, _ = start_redis(broken_get=True)
    monkeypatch.setenv("REDIS_HOST_PORT", str(srv.server_address[1]))
    r = hc.check_redis_health()
    srv.shutdown()
    assert r["healthy"] is False


def test_redis_unreachable(container, monkeypatch):
    monkeypatch.setenv("REDIS_HOST_PORT", str(free_port()))
    assert hc.check_redis_health()["status"] == "unreachable"


# ---------------------------------------------------------------- PostgreSQL
def test_database_healthy_via_sql(container, monkeypatch):
    monkeypatch.setattr(hc, "_sql_select_one", lambda *a: (True, "sql"))
    r = hc.check_database_health()
    assert r["healthy"] is True and r["check_level"] == "behaviour"


def test_database_sql_failure_is_unhealthy(container, monkeypatch):
    monkeypatch.setattr(hc, "_sql_select_one", lambda *a: (False, "sql"))
    assert hc.check_database_health()["healthy"] is False


def test_database_error_never_leaks_password(container, monkeypatch):
    def boom(*a):
        raise RuntimeError("connection to server failed: password=s3cr3t-pw-123")

    monkeypatch.setattr(hc, "_sql_select_one", boom)
    r = hc.check_database_health()
    assert r["healthy"] is False
    assert "s3cr3t-pw-123" not in str(r)


def test_database_tcp_fallback_when_no_driver(container, monkeypatch):
    monkeypatch.setitem(sys.modules, "psycopg2", None)  # makes `import psycopg2` fail
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    monkeypatch.setenv("POSTGRES_HOST_PORT", str(listener.getsockname()[1]))
    r = hc.check_database_health()
    listener.close()
    assert r["healthy"] is True and r["check_level"] == "tcp"


# ---------------------------------------------------------------- Worker
def test_worker_container_level_until_test_transfer_exists(container, monkeypatch):
    monkeypatch.setattr(hc, "_worker_test_transfer", lambda: None)
    r = hc.check_worker_health()
    assert r["healthy"] is True and r["check_level"] == "container"
    assert r["test_transfer"] == "not_configured"


def test_worker_unhealthy_when_docker_says_unhealthy(container):
    container["info"] = info("running", "unhealthy")
    assert hc.check_worker_health()["healthy"] is False


def test_worker_failed_test_transfer_is_unhealthy(container, monkeypatch):
    monkeypatch.setattr(hc, "_worker_test_transfer", lambda: {"passed": False, "transfer_status": "pending"})
    r = hc.check_worker_health()
    assert r["healthy"] is False and r["test_transfer"] == "failed" and r["check_level"] == "behaviour"


def test_worker_passed_test_transfer_is_healthy(container, monkeypatch):
    monkeypatch.setattr(hc, "_worker_test_transfer", lambda: {"passed": True, "transfer_status": "successful"})
    r = hc.check_worker_health()
    assert r["healthy"] is True and r["test_transfer"] == "passed"


def _install_fake_transfer_module(monkeypatch, result):
    """Member 2's real function is banking.services.health_check.run_worker_health_check."""
    pkg = types.ModuleType("banking.services.health_check")
    seen = []
    pkg.run_worker_health_check = lambda timeout_seconds=10.0, **kw: seen.append(timeout_seconds) or result
    for name in ("banking", "banking.services"):
        monkeypatch.setitem(sys.modules, name, types.ModuleType(name))
    monkeypatch.setitem(sys.modules, "banking.services.health_check", pkg)
    return seen


def test_worker_test_transfer_passes_when_the_worker_processed_it(monkeypatch):
    seen = _install_fake_transfer_module(monkeypatch, {"healthy": True, "status": "running"})
    assert hc._worker_test_transfer() == {"passed": True, "transfer_status": "successful"}
    assert seen == [hc.TEST_TRANSFER_TIMEOUT]


@pytest.mark.parametrize("status", ["not_processing", "transfer_failed", "check_unavailable"])
def test_worker_test_transfer_reports_her_failure_status(monkeypatch, status):
    _install_fake_transfer_module(monkeypatch, {"healthy": False, "status": status})
    assert hc._worker_test_transfer() == {"passed": False, "transfer_status": status}


def test_worker_test_transfer_survives_an_exception(monkeypatch):
    _install_fake_transfer_module(monkeypatch, None)
    sys.modules["banking.services.health_check"].run_worker_health_check = lambda **kw: 1 / 0
    result = hc._worker_test_transfer()
    assert result["passed"] is False and result["transfer_status"] == "error"


def test_worker_test_transfer_is_none_without_her_module(monkeypatch):
    monkeypatch.setitem(
        sys.modules,
        "banking.services.health_check",
        None,
    )
    assert hc._worker_test_transfer() is None

# ---------------------------------------------------------------- public API
def test_check_all_services_shape(container, monkeypatch):
    for name in ("_sql_select_one",):
        monkeypatch.setattr(hc, name, lambda *a: (True, "sql"))
    monkeypatch.setattr(hc, "_worker_test_transfer", lambda: None)
    srv = start_http(200)
    redis_srv, _ = start_redis()
    monkeypatch.setenv("API_HOST_PORT", str(srv.server_port))
    monkeypatch.setenv("REDIS_HOST_PORT", str(redis_srv.server_address[1]))
    r = hc.check_all_services()
    srv.shutdown(); redis_srv.shutdown()
    assert r["ok"] is True and r["all_healthy"] is True
    assert set(r["services"]) == set(hc.SERVICES)
    for name, res in r["services"].items():
        assert res["service"] == name and {"healthy", "status"} <= set(res)


def test_one_failing_service_makes_all_healthy_false(container, monkeypatch):
    monkeypatch.setattr(hc, "_sql_select_one", lambda *a: (True, "sql"))
    monkeypatch.setattr(hc, "_worker_test_transfer", lambda: None)
    monkeypatch.setenv("API_HOST_PORT", str(free_port()))     # API down
    srv, _ = start_redis()
    monkeypatch.setenv("REDIS_HOST_PORT", str(srv.server_address[1]))
    r = hc.check_all_services()
    srv.shutdown()
    assert r["all_healthy"] is False and r["services"]["banking-api"]["healthy"] is False


def test_unknown_service_structured_error():
    r = hc.run_health_check("nope")
    assert r == {"ok": False, "error_code": "UNKNOWN_SERVICE", "message": "Unknown service: 'nope'"}


def test_a_crashing_check_never_raises(monkeypatch):
    def boom():
        raise ValueError("bad")
    monkeypatch.setitem(hc._CHECKS, "redis", boom)
    r = hc.run_health_check("redis")
    assert r["healthy"] is False and r["status"] == "check_error"


# ---------------------------------------------------------------- monitoring.py switch
def test_monitoring_uses_mock_by_default(monkeypatch):
    monkeypatch.delenv("MONITOR_MODE", raising=False)
    monkeypatch.setattr(hc, "run_health_check", lambda s: pytest.fail("real check used in mock mode"))
    assert monitoring.run_health_check("redis")["healthy"] is True


def test_monitoring_delegates_in_real_mode(monkeypatch):
    monkeypatch.setenv("MONITOR_MODE", "real")
    monkeypatch.setattr(hc, "run_health_check", lambda s: {"service": s, "healthy": False, "status": "exited"})
    monkeypatch.setattr(hc, "check_all_services", lambda: {"ok": True, "all_healthy": False, "services": {}})
    assert monitoring.run_health_check("redis")["status"] == "exited"
    assert monitoring.check_all_services()["all_healthy"] is False


def test_monitoring_real_mode_still_validates_service_name(monkeypatch):
    monkeypatch.setenv("MONITOR_MODE", "real")
    assert monitoring.run_health_check("nope")["error_code"] == "UNKNOWN_SERVICE"


def test_real_service_status_uses_docker_reader(monkeypatch):
    from monitor import docker_reader
    monkeypatch.setenv("MONITOR_MODE", "real")
    monkeypatch.setattr(docker_reader, "get_container_info", lambda n: info("exited" if n == "redis" else "running"))
    st = monitoring.get_service_status()["services"]
    assert st["redis"] == {"status": "exited", "running": False}
    assert st["postgres"]["running"] is True
