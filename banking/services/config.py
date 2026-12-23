import math
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from banking.database import SessionLocal, utc_now
from banking.models import ConfigVersion
from banking.services.redaction import REDACTED, redact_structure

# Neutral labels. A change made by a test tool uses "operator", like any person would.
ALLOWED_SOURCES = ("operator", "application", "recovery")


@dataclass(frozen=True)
class SettingSpec:
    key: str
    kind: str  # "int", "float" or "secret"
    minimum: float | None = None
    maximum: float | None = None
    default: Any = None  # used only to record version 1; never shown by inspect
    changeable: bool = True


# The allowlist: the only settings that may be inspected or changed.
SETTINGS: dict[str, SettingSpec] = {
    spec.key: spec
    for spec in [
        SettingSpec("request_concurrency_limit", "int", 1, 100, default=20),
        SettingSpec("worker_batch_size", "int", 1, 200, default=20),
        SettingSpec("worker_poll_interval_seconds", "float", 0.5, 60, default=2.0),
        SettingSpec("transfer_max_amount", "int", 100, 10_000_000, default=1_000_000),
        SettingSpec("database_url", "secret", changeable=False),
        SettingSpec("jwt_secret", "secret", changeable=False),
    ]
}


def _error(code: str, message: str) -> dict:
    return {"ok": False, "error_code": code, "message": message}


def _utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def validate_value(spec: SettingSpec, value: Any) -> tuple[Any, str | None]:
    """Return (clean value, None) or (None, reason)."""
    if spec.kind == "int":
        if isinstance(value, bool) or not isinstance(value, int):
            return None, f"{spec.key} must be a whole number"
    elif spec.kind == "float":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None, f"{spec.key} must be a number"
        if not math.isfinite(value):
            return None, f"{spec.key} must be a finite number"
        value = float(value)
    else:
        return None, f"{spec.key} cannot be changed"
    if (spec.minimum is not None and value < spec.minimum) or (
        spec.maximum is not None and value > spec.maximum
    ):
        return None, f"{spec.key} must be between {spec.minimum:g} and {spec.maximum:g}"
    return value, None


def describe_allowed_settings() -> list[dict]:
    """What may be changed, with valid types and ranges. Never the right value."""
    return [
        {
            "key": s.key,
            "type": s.kind,
            "min": s.minimum,
            "max": s.maximum,
            "changeable": s.changeable,
        }
        for s in SETTINGS.values()
    ]


# ---------- database helpers ----------

def _rows(db: Session, key: str) -> list[ConfigVersion]:
    query = select(ConfigVersion).where(ConfigVersion.key == key).order_by(ConfigVersion.version)
    return list(db.execute(query).scalars())


def _ensure_initial(db: Session, spec: SettingSpec) -> None:
    """Record version 1 the first time a setting is used."""
    exists = db.execute(
        select(ConfigVersion.id).where(ConfigVersion.key == spec.key).limit(1)
    ).first()
    if exists:
        return
    db.add(
        ConfigVersion(
            key=spec.key, version=1, value=spec.default,
            source="application", changed_at=utc_now(),
        )
    )
    try:
        db.commit()
    except IntegrityError:  # another process recorded it first
        db.rollback()


def _append_version(
    db: Session, key: str, value: Any, source: str, restored_from: int | None = None
) -> ConfigVersion | None:
    """Add the next version. History is only ever added to, never changed."""
    for _ in range(3):
        latest = db.execute(
            select(func.max(ConfigVersion.version)).where(ConfigVersion.key == key)
        ).scalar() or 0
        row = ConfigVersion(
            key=key, version=latest + 1, value=value, source=source,
            changed_at=utc_now(), restored_from_version=restored_from,
        )
        db.add(row)
        try:
            db.commit()
            return row
        except IntegrityError:  # two changes at the same moment: try again
            db.rollback()
    return None


def _describe(db: Session, spec: SettingSpec) -> dict:
    if spec.kind == "secret":
        return {
            "key": spec.key, "changeable": False, "active_value": REDACTED,
            "active_version": None, "last_changed_at": None, "history": [],
        }
    _ensure_initial(db, spec)
    rows = _rows(db, spec.key)
    active = rows[-1]
    return {
        "key": spec.key,
        "changeable": spec.changeable,
        "active_value": active.value,
        "active_version": active.version,
        "last_changed_at": _utc(active.changed_at).isoformat(),
        "history": [
            {
                "version": r.version,
                "value": r.value,
                "source": r.source,
                "changed_at": _utc(r.changed_at).isoformat(),
                "restored_from_version": r.restored_from_version,
            }
            for r in rows
        ],
    }


# ---------- public functions ----------

def initialize_config(session_factory=None) -> None:
    """Record version 1 of every changeable setting."""
    with (session_factory or SessionLocal)() as db:
        for spec in SETTINGS.values():
            if spec.kind != "secret":
                _ensure_initial(db, spec)


def get_setting(key: str, session_factory=None) -> Any:
    """The active value of a setting. Used by the application itself."""
    spec = SETTINGS.get(key)
    if spec is None or spec.kind == "secret":
        raise ValueError(f"Unknown setting: {key}")
    with (session_factory or SessionLocal)() as db:
        _ensure_initial(db, spec)
        return _rows(db, key)[-1].value
def get_setting_for_session(key: str, db: Session) -> Any:
    """Read the active setting using an existing database session."""
    spec = SETTINGS.get(key)
    if spec is None or spec.kind == "secret":
        raise ValueError(f"Unknown setting: {key}")

    _ensure_initial(db, spec)
    return _rows(db, key)[-1].value


def inspect_configuration(key: str | None = None, session_factory=None) -> dict:
    """Active value, version history and change times. Secrets are redacted."""
    if key is not None and key not in SETTINGS:
        return _error("UNKNOWN_KEY", f"Unknown setting: {key}")
    specs = [SETTINGS[key]] if key is not None else list(SETTINGS.values())
    with (session_factory or SessionLocal)() as db:
        settings = [_describe(db, spec) for spec in specs]
    return redact_structure({"ok": True, "settings": settings})


def set_config(key: str, value: Any, source: str = "operator", session_factory=None) -> dict:
    """Change a setting. Every change creates a new version."""
    spec = SETTINGS.get(key)
    if spec is None:
        return _error("UNKNOWN_KEY", f"Unknown setting: {key}")
    if not spec.changeable:
        return _error("NOT_CHANGEABLE", f"{key} cannot be changed")
    if source not in ALLOWED_SOURCES:
        return _error("INVALID_SOURCE", "Invalid change source")
    clean, problem = validate_value(spec, value)
    if problem:
        return _error("INVALID_VALUE", problem)

    with (session_factory or SessionLocal)() as db:
        _ensure_initial(db, spec)
        if _rows(db, key)[-1].value == clean:
            return {"ok": True, "key": key, "changed": False, "value": clean}
        row = _append_version(db, key, clean, source)
        if row is None:
            return _error("CONFLICT", "Could not record the change, please retry")
        return {"ok": True, "key": key, "changed": True, "version": row.version, "value": row.value}


def _check_restore(db: Session, key: str, version: Any):
    """Shared checks for validating and restoring. Returns (error, rows, clean value)."""
    spec = SETTINGS.get(key)
    if spec is None:
        return _error("UNKNOWN_KEY", f"Unknown setting: {key}"), None, None
    if not spec.changeable:
        return _error("NOT_CHANGEABLE", f"{key} cannot be changed"), None, None
    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        return _error("INVALID_VERSION", "Version must be a positive whole number"), None, None

    _ensure_initial(db, spec)
    rows = _rows(db, key)
    target = next((r for r in rows if r.version == version), None)
    if target is None:
        return _error("VERSION_NOT_FOUND", f"{key} has no version {version}"), None, None
    clean, problem = validate_value(spec, target.value)
    if problem:
        return _error("INVALID_VALUE", problem), None, None
    return None, rows, clean


def validate_config_change(key: str, version: int, session_factory=None) -> dict:
    """
    Check that restoring this version of this setting would be allowed.

    Changes nothing. The answer is only {"ok": True} or an error. It never says
    which version is correct, and it never returns the stored value.
    """
    with (session_factory or SessionLocal)() as db:
        error, _, _ = _check_restore(db, key, version)
    return error or {"ok": True}


def restore_config_version(key: str, version: int, session_factory=None) -> dict:
    """
    Restore an earlier version of an approved setting.

    The old value is saved as a NEW version, so history is never overwritten.
    Restricted: called only by the Executor after approval is verified and consumed.
    """
    with (session_factory or SessionLocal)() as db:
        error, rows, clean = _check_restore(db, key, version)
        if error:
            return error
        if rows[-1].value == clean:
            return {
                "ok": True, "key": key, "changed": False,
                "restored_version": version, "active_version": rows[-1].version, "value": clean,
            }
        row = _append_version(db, key, clean, "recovery", restored_from=version)
        if row is None:
            return _error("CONFLICT", "Could not record the restore, please retry")
        return {
            "ok": True, "key": key, "changed": True,
            "restored_version": version, "new_version": row.version, "value": row.value,
        }