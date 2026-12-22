import time
from typing import Any

from banking.services.config import get_setting

_cache: dict[str, tuple[float, Any]] = {}
_session_factory = None  # tests point this at a temporary database


def configure_session_factory(factory) -> None:
    global _session_factory
    _session_factory = factory
    _cache.clear()


def clear_cache() -> None:
    _cache.clear()


def get_cached_setting(key: str, ttl: float = 1.0, loader=None) -> Any:
    """
    Read a setting, remembering it for `ttl` seconds so busy code
    does not query the database on every request.

    If the database cannot be read, the last known value is used.
    """
    now = time.monotonic()
    hit = _cache.get(key)
    if hit is not None and now - hit[0] < ttl:
        return hit[1]
    try:
        value = loader(key) if loader else get_setting(key, _session_factory)
    except Exception:
        if hit is not None:
            return hit[1]
        raise
    _cache[key] = (now, value)
    return value