"""Monitoring and diagnostic interface (Member 3).

Two modes, chosen by the MONITOR_MODE setting (environment or repo-root .env):
  mock  (default)  deterministic fake data, so Members 1 and 4 can build and test without Docker.
                   Same function names, return shapes AND redaction as real mode.
  real             real Docker / behaviour checks.  MONITOR_MODE=real

Rules from the project document:
  * These are read-only functions, never Executor actions. They never start/stop/change anything.
  * EVERYTHING returned passes through monitor.redaction (the common redaction layer) - logs,
    metrics, container info, configuration, health results and error messages alike.
    If redaction itself fails, the output is withheld (REDACTION_FAILED), never returned raw.
  * Errors are returned as {"ok": False, "error_code": "...", "message": "..."}; nothing raises.
  * Output is truncated only AFTER redaction, so a secret cut in half can never slip through.
  * No scenario names or ground truth anywhere (the redaction guard withholds such lines too).
  * Only tools on the shared allowlist (contracts.policy.DIAGNOSTIC_TOOLS) can be called through
    call_diagnostic_tool(); the AI agents get no Docker access, only this interface.
"""
from __future__ import annotations

import functools
import importlib
from datetime import datetime, timezone

# TODO(member3): replace with `from contracts.enums import ServiceName` once stable.
SERVICES = ("banking-api", "postgres", "redis", "payment-worker")

from monitor import env  # loads the repo-root .env
from monitor.redaction import redact, redact_lines, redact_text

MAX_LOG_LINES = 100
MAX_LINE_CHARS = 500
MAX_ERROR_CHARS = 300
# Raw input is cut to this BEFORE redaction purely to bound the work (a 5 MB log line must not stall
# the Monitor). It is far larger than MAX_LINE_CHARS, so nothing that survives truncation is affected.
PRE_REDACTION_CAP = 5000

# Container fields the Diagnoser may see. Everything else (environment variables, command line,
# mounts, labels ...) is never copied out of the Docker inspection result.
# created_at is deliberately NOT here: a container that was recreated (redeployed) has a fresh
# creation time, which would reveal that something was redeployed. The Monitor's recent_deployment
# flag is the one neutral channel for that, and it is the same for all three approaches.
CONTAINER_FIELDS = ("status", "health", "image", "image_id", "started_at", "restart_count")


def is_real_mode() -> bool:
    return (env.get("MONITOR_MODE", "mock") or "mock").strip().lower() == "real"


_DEFAULT_STATE = {s: "running" for s in SERVICES}
_mock_state: dict[str, str] = dict(_DEFAULT_STATE)


def utc_now_iso() -> str:
    """ISO-8601 UTC timestamp, e.g. 2026-12-19T10:15:30.123Z"""
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _error(error_code: str, message: str) -> dict:
    return {"ok": False, "error_code": error_code, "message": message}


def _check_service(service: str) -> dict | None:
    if not isinstance(service, str) or service not in SERVICES:
        return _error("UNKNOWN_SERVICE", f"Unknown service: {str(service)[:60]!r}")
    return None


# ---------------------------------------------------------------- redaction wrapper
def _diagnostic(fn):
    """Every diagnostic function goes through here: exceptions become error dicts, and the result
    (including error messages) is redacted before it leaves the Monitor. Fail closed."""

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            result = fn(*args, **kwargs)
        except Exception as exc:  # never raise to the caller
            try:
                message = redact_text(f"{type(exc).__name__}: {exc}"[:PRE_REDACTION_CAP])[:MAX_ERROR_CHARS]
            except Exception:
                message = type(exc).__name__
            result = _error("DIAGNOSTIC_ERROR", message)
        try:
            return redact(result)
        except Exception:
            return _error("REDACTION_FAILED", "Diagnostic output withheld: it could not be redacted safely.")

    return wrapper


# ---------------------------------------------------------------- mock-mode helpers
def set_mock_service_state(service: str, state: str) -> None:
    """Simulate a service state, e.g. set_mock_service_state('payment-worker', 'exited')."""
    if service not in SERVICES:
        raise ValueError(f"Unknown service: {service!r}")
    _mock_state[service] = state


def reset_mock_state() -> None:
    _mock_state.clear()
    _mock_state.update(_DEFAULT_STATE)


_MOCK_CONFIG = [
    {"key": "worker_batch_size", "value": 20, "version": 1, "source": "initial", "history": []},
    {"key": "worker_max_attempts", "value": 3, "version": 1, "source": "initial", "history": []},
    {"key": "jwt_secret", "value": "mock-secret-value-123456", "version": 1, "source": "initial", "history": []},
]


# ---------------------------------------------------------------- status
@_diagnostic
def get_service_status() -> dict:
    """Status of every service. Used by Members 1 and 4."""
    if is_real_mode():
        from monitor.docker_reader import get_container_info

        real = {}
        for s in SERVICES:
            info = get_container_info(s)
            real[s] = {"status": info["status"], "running": info["status"] == "running"}
        return {"ok": True, "services": real, "checked_at": utc_now_iso()}
    services = {s: {"status": _mock_state[s], "running": _mock_state[s] == "running"} for s in SERVICES}
    return {"ok": True, "services": services, "checked_at": utc_now_iso()}


# ---------------------------------------------------------------- logs
@_diagnostic
def get_service_logs(service: str, tail: int = MAX_LOG_LINES) -> dict:
    """Ordinary service logs (read-only), redacted, at most 100 lines of 500 characters."""
    err = _check_service(service)
    if err:
        return err
    try:
        tail = max(1, min(int(tail), MAX_LOG_LINES))
    except (TypeError, ValueError):
        tail = MAX_LOG_LINES
    if is_real_mode():
        from monitor.docker_reader import read_logs

        raw = read_logs(service, tail)
        if raw["status"] == "docker_unavailable":
            return _error("DOCKER_UNAVAILABLE", "Container logs cannot be read right now.")
        if raw["status"] == "not_found":
            return _error("CONTAINER_NOT_FOUND", f"No container named {service}.")
        lines = raw["lines"]
    else:
        lines = [f"{service} mock log line {i}" for i in range(1, 4)]
    lines = redact_lines([line[:PRE_REDACTION_CAP] for line in lines[-tail:]])   # 1. redact
    lines = [line[:MAX_LINE_CHARS] for line in lines[-tail:]]        # 2. only then truncate
    return {"ok": True, "service": service, "lines": lines, "collected_at": utc_now_iso()}


# ---------------------------------------------------------------- metrics
@_diagnostic
def fetch_metrics(service: str) -> dict:
    """Observed measurements (read-only). Used by Member 4."""
    err = _check_service(service)
    if err:
        return err
    if is_real_mode():
        from monitor import health_checks
        from monitor.docker_reader import get_container_info, get_container_stats

        info = get_container_info(service)
        if info["status"] == "docker_unavailable":
            return _error("DOCKER_UNAVAILABLE", "Container metrics cannot be read right now.")
        stats = {"cpu_percent": None, "memory_mb": None, "memory_percent": None}
        latency = http_status = None
        if info["status"] == "running":
            stats = get_container_stats(service)
            if service == "banking-api":
                probe = health_checks.check_api_health()
                latency, http_status = probe.get("latency_ms"), probe.get("http_status")
        return {"ok": True, "service": service, "container_status": info["status"],
                "cpu_percent": stats.get("cpu_percent"), "memory_mb": stats.get("memory_mb"),
                "memory_percent": stats.get("memory_percent"),
                "latency_ms": latency, "http_status": http_status, "collected_at": utc_now_iso()}
    running = _mock_state[service] == "running"
    return {"ok": True, "service": service,
            "cpu_percent": 5.0 if running else 0.0, "memory_mb": 120.0 if running else 0.0,
            "collected_at": utc_now_iso()}


# ---------------------------------------------------------------- container
@_diagnostic
def inspect_container(service: str) -> dict:
    """Container state and metadata (read-only, whitelisted fields only - never the environment)."""
    err = _check_service(service)
    if err:
        return err
    if is_real_mode():
        from monitor.docker_reader import get_container_info

        info = get_container_info(service)
        if info["status"] == "docker_unavailable":
            return _error("DOCKER_UNAVAILABLE", "Container information cannot be read right now.")
        picked = {k: info.get(k) for k in CONTAINER_FIELDS}
        picked["state"] = picked.pop("status")
        return {"ok": True, "service": service, **picked, "collected_at": utc_now_iso()}
    return {"ok": True, "service": service, "state": _mock_state[service],
            "image": f"sentinelops/{service}:known-good", "restart_count": 0,
            "collected_at": utc_now_iso()}


# ---------------------------------------------------------------- configuration
@_diagnostic
def inspect_configuration(key: str | None = None) -> dict:
    """Current configuration values and their history (read-only), redacted.

    Real mode wraps Member 2's `inspect_configuration(key=None)` in the module named by
    monitor.env.CONFIG_MODULE. Her own source-level redaction stays; this is a second boundary.
    Source labels must be neutral (the redaction guard withholds any that mention test machinery).
    """
    if key is not None and not isinstance(key, str):
        return _error("INVALID_KEY", "Configuration key must be text.")
    if is_real_mode():
        env.ensure_host_database_url()
        try:
            module = importlib.import_module(env.CONFIG_MODULE)
            provider = module.inspect_configuration
        except (ImportError, AttributeError):
            return _error("CONFIG_SERVICE_UNAVAILABLE", "Configuration service is not available.")
        result = provider(key) if key is not None else provider()
        if not isinstance(result, dict):
            return _error("CONFIG_SERVICE_UNAVAILABLE", "Configuration service returned an unexpected result.")
        return result
    settings = [dict(s, history=list(s["history"])) for s in _MOCK_CONFIG if key in (None, s["key"])]
    if key is not None and not settings:
        return _error("UNKNOWN_CONFIG_KEY", "No such configuration setting.")
    return {"ok": True, "settings": settings, "collected_at": utc_now_iso()}


# ---------------------------------------------------------------- health
@_diagnostic
def run_health_check(service: str) -> dict:
    """Deterministic health check for one service. Used by Members 1 and 4."""
    err = _check_service(service)
    if err:
        return err
    if is_real_mode():
        from monitor import health_checks

        return health_checks.run_health_check(service)
    state = _mock_state[service]
    return {"service": service, "healthy": state == "running", "status": state, "checked_at": utc_now_iso()}


@_diagnostic
def check_all_services() -> dict:
    """Health of all four services. Used by Members 1 and 2."""
    if is_real_mode():
        from monitor import health_checks

        return health_checks.check_all_services()
    results = {}
    for s in SERVICES:
        state = _mock_state[s]
        results[s] = {"service": s, "healthy": state == "running", "status": state, "checked_at": utc_now_iso()}
    return {"ok": True, "all_healthy": all(r["healthy"] for r in results.values()),
            "services": results, "checked_at": utc_now_iso()}


# ---------------------------------------------------------------- allowlisted tool access
DIAGNOSTIC_FUNCTIONS = {
    "get_service_logs": get_service_logs,
    "fetch_metrics": fetch_metrics,
    "inspect_container": inspect_container,
    "inspect_configuration": inspect_configuration,
    "run_health_check": run_health_check,
}
_BUILTIN_ALLOWLIST = frozenset(DIAGNOSTIC_FUNCTIONS) | {"search_runbook", "search_past_incidents"}


def allowed_tool_names() -> set[str]:
    """The shared allowlist: contracts.policy.DIAGNOSTIC_TOOLS (Member 1), falling back to the
    DiagnosticTool enum, then to a built-in copy, so the Monitor still works before contracts merge."""
    try:
        from contracts.policy import DIAGNOSTIC_TOOLS

        return {getattr(t, "value", t) for t in DIAGNOSTIC_TOOLS}
    except Exception:
        pass
    try:
        from contracts.enums import DiagnosticTool

        return {t.value for t in DiagnosticTool}
    except Exception:
        return set(_BUILTIN_ALLOWLIST)


def get_diagnostic_tools() -> list[str]:
    """Names of the tools the Diagnoser may call here (allowlisted AND implemented by the Monitor)."""
    return sorted(set(DIAGNOSTIC_FUNCTIONS) & allowed_tool_names())


def call_diagnostic_tool(name: str, *args, **kwargs) -> dict:
    """Call an allowlisted diagnostic tool by name; anything else is refused (default deny)."""
    if not isinstance(name, str) or name not in allowed_tool_names():
        return _error("TOOL_NOT_ALLOWED", "That diagnostic tool is not on the allowlist.")
    function = DIAGNOSTIC_FUNCTIONS.get(name)
    if function is None:
        return _error("TOOL_NOT_PROVIDED", "That tool is provided by another component, not the Monitor.")
    return function(*args, **kwargs)
