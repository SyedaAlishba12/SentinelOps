"""Deterministic health checks (Member 3).

A check verifies real BEHAVIOUR, not only that a container exists:
  banking-api     HTTP GET /health answers 200
  postgres        a real SQL  SELECT 1  succeeds
  redis           a SET / GET / DEL round-trip succeeds
  payment-worker  container running + (when Member 2 provides it) a real test transfer
                  between dedicated test accounts is processed

Rules from the project document:
  * Structured results, never exceptions:  {"service", "healthy", "status", ...}
  * Member 1 uses these results to confirm recovery. AI agents never decide that.
  * No secrets in results (passwords are scrubbed from any error text).
"""
from __future__ import annotations

import socket
import time
import urllib.error
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from monitor import api_probe, env
from monitor.docker_reader import get_container_info

SERVICES = ("banking-api", "postgres", "redis", "payment-worker")
TIMEOUT = 3.0
TEST_TRANSFER_TIMEOUT = 15.0


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _result(service: str, healthy: bool, status: str, **extra) -> dict:
    return {"service": service, "healthy": healthy, "status": status,
            "checked_at": utc_now_iso(), **extra}


def _scrub(text: str) -> str:
    """Remove the database password from any text that might be returned."""
    secret = env.get("POSTGRES_PASSWORD")
    return text.replace(secret, "***") if secret else text


def _container_gate(service: str, info: dict) -> dict | None:
    """If the container is known to be not running, that alone decides the result."""
    if info["found"] is False or (info["found"] and info["status"] != "running"):
        return _result(service, False, info["status"], docker_health=info["health"],
                       check_level="container")
    return None  # running, or Docker unavailable -> go on to the behaviour check


def _extras(info: dict) -> dict:
    return {"docker_health": info["health"], "container_status": info["status"]}


# ---------------------------------------------------------------- API
def check_api_health() -> dict:
    info = get_container_info("banking-api")
    gate = _container_gate("banking-api", info)
    if gate:
        return gate
    url = f"http://127.0.0.1:{env.host_port('API_HOST_PORT', 8000)}/health"
    start = time.perf_counter()
    try:
        with urllib.request.urlopen(url, timeout=TIMEOUT) as resp:
            code = resp.status
    except urllib.error.HTTPError as exc:
        code = exc.code
    except (urllib.error.URLError, OSError, TimeoutError):
        return _result("banking-api", False, "unreachable", check_level="behaviour", **_extras(info))
    latency_ms = round((time.perf_counter() - start) * 1000, 1)
    extra = {}
    flow = api_probe.run_configured()           # None unless a probe user is configured
    if flow is not None:
        extra = {"user_flow": flow["status"]}
        latency_ms = max(latency_ms, flow["latency_ms"])
        if flow["http_status"] and flow["http_status"] > code:
            code = flow["http_status"]           # keep the worst status so 5xx is visible to the Monitor
        if flow["status"] == "unreachable":
            return _result("banking-api", False, "unreachable", check_level="behaviour", **extra, **_extras(info))
    ok = code == 200 and (flow is None or flow["ok"])
    return _result("banking-api", ok, "running" if ok else "unhealthy", check_level="behaviour",
                   http_status=code, latency_ms=latency_ms, **extra, **_extras(info))


# ---------------------------------------------------------------- PostgreSQL
def _sql_select_one(host: str, port: int, user: str, password: str, dbname: str) -> tuple[bool, str]:
    """Run SELECT 1. Falls back to a TCP connect if no Postgres driver is installed."""
    try:
        import psycopg2  # type: ignore

        conn = psycopg2.connect(host=host, port=port, user=user, password=password,
                                dbname=dbname, connect_timeout=int(TIMEOUT))
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT 1")
                return cur.fetchone() == (1,), "sql"
        finally:
            conn.close()
    except ImportError:
        try:
            socket.create_connection((host, port), TIMEOUT).close()
            return True, "tcp"  # weaker check: install psycopg2-binary for a real SQL check
        except OSError:
            return False, "tcp"


def check_database_health() -> dict:
    info = get_container_info("postgres")
    gate = _container_gate("postgres", info)
    if gate:
        return gate
    start = time.perf_counter()
    try:
        ok, level = _sql_select_one(
            "127.0.0.1", env.host_port("POSTGRES_HOST_PORT", 5432),
            env.get("POSTGRES_USER", ""), env.get("POSTGRES_PASSWORD", ""), env.get("POSTGRES_DB", ""))
    except Exception as exc:
        return _result("postgres", False, "unreachable", check_level="behaviour",
                       error=_scrub(f"{type(exc).__name__}: {exc}")[:200], **_extras(info))
    query_ms = round((time.perf_counter() - start) * 1000, 1)
    return _result("postgres", ok, "running" if ok else "unreachable",
                   check_level="behaviour" if level == "sql" else "tcp",
                   query_ms=query_ms, **_extras(info))


# ---------------------------------------------------------------- Redis
def _read_resp(stream):
    line = stream.readline()
    if not line:
        raise ConnectionError("connection closed")
    kind, rest = line[:1], line[1:].strip()
    if kind in (b"+", b":"):
        return rest.decode()
    if kind == b"-":
        raise RuntimeError(rest.decode())
    if kind == b"$":
        n = int(rest)
        return None if n == -1 else stream.read(n + 2)[:-2].decode()
    raise ValueError("unexpected reply")


def _resp_command(sock, stream, *args: str):
    payload = f"*{len(args)}\r\n" + "".join(f"${len(a.encode())}\r\n{a}\r\n" for a in args)
    sock.sendall(payload.encode())
    return _read_resp(stream)


def check_redis_health() -> dict:
    info = get_container_info("redis")
    gate = _container_gate("redis", info)
    if gate:
        return gate
    key, value = "sentinelops:healthcheck", uuid.uuid4().hex
    start = time.perf_counter()
    try:
        with socket.create_connection(("127.0.0.1", env.host_port("REDIS_HOST_PORT", 6379)), TIMEOUT) as sock:
            sock.settimeout(TIMEOUT)
            stream = sock.makefile("rb")
            ok = (_resp_command(sock, stream, "SET", key, value, "EX", "30") == "OK"
                  and _resp_command(sock, stream, "GET", key) == value)
            _resp_command(sock, stream, "DEL", key)
    except (OSError, ConnectionError, RuntimeError, ValueError):
        return _result("redis", False, "unreachable", check_level="behaviour", **_extras(info))
    roundtrip_ms = round((time.perf_counter() - start) * 1000, 1)
    return _result("redis", ok, "running" if ok else "unhealthy", check_level="behaviour",
                   roundtrip_ms=roundtrip_ms, **_extras(info))


# ---------------------------------------------------------------- Worker
def _worker_test_transfer() -> dict | None:
    """Process a real test transfer between DEDICATED TEST ACCOUNTS (Member 2's own check).

    Uses banking.services.health_check.run_worker_health_check(timeout_seconds=...): it queues a flagged
    transfer between the two test accounts and waits for the WORKER to process it (it never processes
    it itself), and it never raises. Returns None if her module cannot be imported (container-level
    check only); otherwise {"passed": bool, "transfer_status": str}.
    """
    env.ensure_host_database_url()
    try:
        from banking.services.health_check import run_worker_health_check  # type: ignore
    except ImportError:
        return None
    try:
        result = run_worker_health_check(timeout_seconds=TEST_TRANSFER_TIMEOUT)
        healthy = bool(result.get("healthy"))
        return {"passed": healthy, "transfer_status": "successful" if healthy else str(result.get("status", "unknown"))}
    except Exception as exc:
        return {"passed": False, "transfer_status": "error",
                "error": _scrub(f"{type(exc).__name__}: {exc}")[:200]}


def check_worker_health() -> dict:
    info = get_container_info("payment-worker")
    gate = _container_gate("payment-worker", info)
    if gate:
        return gate
    if info["health"] == "unhealthy":
        return _result("payment-worker", False, "unhealthy", check_level="container", **_extras(info))
    transfer = _worker_test_transfer()
    if transfer is None:
        # Container-level only until the test-transfer interface exists.
        return _result("payment-worker", True, "running", check_level="container",
                       test_transfer="not_configured", **_extras(info))
    return _result("payment-worker", transfer["passed"], "running" if transfer["passed"] else "unhealthy",
                   check_level="behaviour",
                   test_transfer="passed" if transfer["passed"] else "failed",
                   transfer_status=transfer["transfer_status"], **_extras(info))


# ---------------------------------------------------------------- public API
_CHECKS = {
    "banking-api": check_api_health,
    "postgres": check_database_health,
    "redis": check_redis_health,
    "payment-worker": check_worker_health,
}


def run_health_check(service: str) -> dict:
    if service not in _CHECKS:
        return {"ok": False, "error_code": "UNKNOWN_SERVICE", "message": f"Unknown service: {service!r}"}
    try:
        return _CHECKS[service]()
    except Exception as exc:  # a health check must never crash the Monitor
        return _result(service, False, "check_error", error=_scrub(type(exc).__name__))


def check_all_services() -> dict:
    with ThreadPoolExecutor(max_workers=len(SERVICES)) as pool:
        results = dict(zip(SERVICES, pool.map(run_health_check, SERVICES)))
    return {"ok": True, "all_healthy": all(r["healthy"] for r in results.values()),
            "services": results, "checked_at": utc_now_iso()}
