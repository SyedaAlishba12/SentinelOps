"""Monitoring interface (Member 3).

Two modes, chosen by the MONITOR_MODE setting (environment or repo-root .env):
  mock  (default)  deterministic fake data, so Members 1 and 4 can build and test
                   without Docker. Same function names and return shapes as real.
  real             real Docker / behaviour checks.  MONITOR_MODE=real

Step 3 makes get_service_status, run_health_check and check_all_services real.
get_service_logs, fetch_metrics and inspect_container stay mock until Step 4/8.

Rules from the project document:
  * These are read-only monitoring functions, never Executor actions.
  * Errors are returned as {"ok": False, "error_code": "...", "message": "..."}.
  * Nothing here may contain scenario names or ground truth.
  * (Step 8 adds the common redaction layer in front of every diagnostic function.)
"""
from __future__ import annotations

from datetime import datetime, timezone

# TODO(member3): replace with `from contracts.enums import ServiceName` once
# Member 1 has pushed contracts/ to develop.
SERVICES = ("banking-api", "postgres", "redis", "payment-worker")

from monitor import env  # loads the repo-root .env


def is_real_mode() -> bool:
    return (env.get("MONITOR_MODE", "mock") or "mock").strip().lower() == "real"


_DEFAULT_STATE = {
    "banking-api": "running",
    "postgres": "running",
    "redis": "running",
    "payment-worker": "running",
}
_mock_state: dict[str, str] = dict(_DEFAULT_STATE)


def utc_now_iso() -> str:
    """ISO-8601 UTC timestamp, e.g. 2026-12-19T10:15:30.123Z"""
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _error(error_code: str, message: str) -> dict:
    return {"ok": False, "error_code": error_code, "message": message}


def _check_service(service: str) -> dict | None:
    if service not in SERVICES:
        return _error("UNKNOWN_SERVICE", f"Unknown service: {service!r}")
    return None


# ---- test helpers (mock only; remove or ignore when real implementation lands) ----
def set_mock_service_state(service: str, state: str) -> None:
    """Simulate a service state, e.g. set_mock_service_state('payment-worker', 'exited')."""
    if service not in SERVICES:
        raise ValueError(f"Unknown service: {service!r}")
    _mock_state[service] = state


def reset_mock_state() -> None:
    _mock_state.clear()
    _mock_state.update(_DEFAULT_STATE)


# ---- shared interface contracts ----
def get_service_status() -> dict:
    """Status of every service. Used by Members 1 and 4."""
    if is_real_mode():
        from monitor.docker_reader import get_container_info

        real = {}
        for s in SERVICES:
            info = get_container_info(s)
            real[s] = {"status": info["status"], "running": info["status"] == "running"}
        return {"ok": True, "services": real, "checked_at": utc_now_iso()}
    services = {
        s: {"status": _mock_state[s], "running": _mock_state[s] == "running"}
        for s in SERVICES
    }
    return {"ok": True, "services": services, "checked_at": utc_now_iso()}


def get_service_logs(service: str) -> dict:
    """Ordinary service logs (read-only). Used by Member 4."""
    err = _check_service(service)
    if err:
        return err
    return {
        "ok": True,
        "service": service,
        "lines": [f"{service} mock log line {i}" for i in range(1, 4)],
        "collected_at": utc_now_iso(),
    }


def fetch_metrics(service: str) -> dict:
    """Observed measurements (read-only). Used by Member 4."""
    err = _check_service(service)
    if err:
        return err
    running = _mock_state[service] == "running"
    return {
        "ok": True,
        "service": service,
        "cpu_percent": 5.0 if running else 0.0,
        "memory_mb": 120.0 if running else 0.0,
        "collected_at": utc_now_iso(),
    }


def inspect_container(service: str) -> dict:
    """Container state and metadata (read-only). Used by Member 4."""
    err = _check_service(service)
    if err:
        return err
    return {
        "ok": True,
        "service": service,
        "state": _mock_state[service],
        "image": f"sentinelops/{service}:known-good",
        "restart_count": 0,
        "collected_at": utc_now_iso(),
    }


def run_health_check(service: str) -> dict:
    """Deterministic health check for one service. Used by Members 1 and 4."""
    err = _check_service(service)
    if err:
        return err
    if is_real_mode():
        from monitor import health_checks

        return health_checks.run_health_check(service)
    state = _mock_state[service]
    return {
        "service": service,
        "healthy": state == "running",
        "status": state,
        "checked_at": utc_now_iso(),
    }


def check_all_services() -> dict:
    """Health of all four services. Used by Members 1 and 2."""
    if is_real_mode():
        from monitor import health_checks

        return health_checks.check_all_services()
    results = {s: run_health_check(s) for s in SERVICES}
    return {
        "ok": True,
        "all_healthy": all(r["healthy"] for r in results.values()),
        "services": results,
        "checked_at": utc_now_iso(),
    }
