import os
import time
from typing import Any

from banking.database import SessionLocal
from banking.models.fault_hook import FaultHookEvent, FaultHookState

STATE_TTL = 1.0  # seconds a hook's state is remembered

_cache: dict[str, tuple[float, dict | None]] = {}
_session_factory = None  # tests point this at a temporary database


def configure_session_factory(factory) -> None:
    global _session_factory
    _session_factory = factory
    _cache.clear()


def clear_cache() -> None:
    _cache.clear()


def hooks_enabled() -> bool:
    """Hooks work only where FAULT_HOOKS_ENABLED=true (the test environment)."""
    return os.getenv("FAULT_HOOKS_ENABLED", "").strip().lower() == "true"


def get_effective_state(name: str) -> dict | None:
    """
    The parameters of a hook if it is switched on, otherwise None.

    Never raises. Outside the test environment it always returns None.
    If the database cannot be read, the last known state is kept.
    """
    if not hooks_enabled():
        return None
    now = time.monotonic()
    hit = _cache.get(name)
    if hit is not None and now - hit[0] < STATE_TTL:
        return hit[1]
    try:
        with (_session_factory or SessionLocal)() as db:
            row = db.get(FaultHookState, name)
            state = dict(row.params) if row is not None and row.enabled else None
    except Exception:
        state = hit[1] if hit is not None else None
    _cache[name] = (now, state)
    return state


def record_event(hook: str, action: str, params: dict[str, Any] | None = None) -> None:
    """Write to the restricted audit trail. Never raises."""
    try:
        with (_session_factory or SessionLocal)() as db:
            db.add(FaultHookEvent(hook=hook, action=action, params=params or {}))
            db.commit()
    except Exception:
        pass