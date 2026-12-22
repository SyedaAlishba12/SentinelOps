"""
Switches for the application-side fault hooks.

Used by the Chaos Injector (Member 3). Restricted: never import this from agent code.
Hook names and state are kept out of configuration history and ordinary logs.
"""
from typing import Any

from banking.database import SessionLocal, utc_now
from banking.fault_hooks import state
from banking.models.fault_hook import FaultHookState

QUERY_NAMES = ("transaction_history", "account_lookup", "readiness_check")

# parameter name -> (minimum, maximum, default) for numbers, or the allowed names
HOOKS: dict[str, dict[str, Any]] = {
    "memory_leak": {
        "max_mb": (10, 512, 200),
        "step_mb": (1, 50, 10),
    },
    "slow_query": {
        "query": (QUERY_NAMES, None, "transaction_history"),
        "delay_ms": (100, 10_000, 2000),
    },
}


def _error(code: str, message: str) -> dict:
    return {"ok": False, "error_code": code, "message": message}


def _validate(hook: str, params: dict[str, Any]) -> tuple[dict | None, str | None]:
    spec = HOOKS[hook]
    unknown = set(params) - set(spec)
    if unknown:
        return None, f"Unknown parameter: {sorted(unknown)[0]}"
    clean: dict[str, Any] = {}
    for name, (low, high, default) in spec.items():
        value = params.get(name, default)
        if isinstance(low, tuple):  # a choice among names
            if value not in low:
                return None, f"{name} must be one of {list(low)}"
        else:
            if isinstance(value, bool) or not isinstance(value, int):
                return None, f"{name} must be a whole number"
            if value < low or value > high:
                return None, f"{name} must be between {low} and {high}"
        clean[name] = value
    return clean, None


def _guard(hook: str | None = None) -> dict | None:
    if not state.hooks_enabled():
        return _error("HOOKS_DISABLED", "Fault hooks are not enabled in this environment")
    if hook is not None and hook not in HOOKS:
        return _error("UNKNOWN_HOOK", f"Unknown hook: {hook}")
    return None


def _set(db, hook: str, enabled: bool, params: dict) -> None:
    row = db.get(FaultHookState, hook)
    if row is None:
        db.add(FaultHookState(hook=hook, enabled=enabled, params=params, updated_at=utc_now()))
    else:
        row.enabled, row.params, row.updated_at = enabled, params, utc_now()


def enable_hook(hook: str, params: dict[str, Any] | None = None, session_factory=None) -> dict:
    problem = _guard(hook)
    if problem:
        return problem
    clean, reason = _validate(hook, params or {})
    if reason:
        return _error("INVALID_PARAMS", reason)
    with (session_factory or state._session_factory or SessionLocal)() as db:
        _set(db, hook, True, clean)
        db.commit()
    state.record_event(hook, "enabled", clean)
    state.clear_cache()
    return {"ok": True, "hook": hook, "enabled": True, "params": clean}


def disable_hook(hook: str, session_factory=None) -> dict:
    problem = _guard(hook)
    if problem:
        return problem
    with (session_factory or state._session_factory or SessionLocal)() as db:
        _set(db, hook, False, {})
        db.commit()
    state.record_event(hook, "disabled")
    state.clear_cache()
    return {"ok": True, "hook": hook, "enabled": False}


def reset_all_hooks(session_factory=None) -> dict:
    problem = _guard()
    if problem:
        return problem
    for hook in HOOKS:
        disable_hook(hook, session_factory)
    return {"ok": True, "hooks": sorted(HOOKS), "enabled": False}


def get_hook_status(session_factory=None) -> dict:
    """Read the stored state of every hook. For the experiment harness only."""
    problem = _guard()
    if problem:
        return problem
    with (session_factory or state._session_factory or SessionLocal)() as db:
        rows = {r.hook: r for r in db.query(FaultHookState).all()}
    return {
        "ok": True,
        "hooks": {
            hook: {
                "enabled": bool(rows[hook].enabled) if hook in rows else False,
                "params": dict(rows[hook].params) if hook in rows and rows[hook].enabled else {},
            }
            for hook in HOOKS
        },
    }