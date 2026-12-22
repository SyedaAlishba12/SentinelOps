import json

import pytest
from sqlalchemy.exc import IntegrityError

from banking.models import ConfigVersion
from banking.services.config import (
    SETTINGS,
    describe_allowed_settings,
    get_setting,
    initialize_config,
    inspect_configuration,
    restore_config_version,
    set_config,
    validate_config_change,
)
from banking.services.redaction import redact_text

KEY = "request_concurrency_limit"


def setting(result, key=KEY):
    return next(s for s in result["settings"] if s["key"] == key)


def test_first_inspection_records_version_one(session_factory):
    s = setting(inspect_configuration(KEY, session_factory))
    assert s["active_version"] == 1
    assert len(s["history"]) == 1
    assert s["history"][0]["source"] == "application"
    assert s["last_changed_at"].endswith("+00:00")


def test_initialize_config_records_every_changeable_setting(session_factory):
    initialize_config(session_factory)
    result = inspect_configuration(session_factory=session_factory)
    changeable = [s for s in result["settings"] if s["changeable"]]
    assert len(changeable) == 4
    assert all(s["active_version"] == 1 for s in changeable)


def test_change_creates_a_new_version(session_factory):
    r = set_config(KEY, 1, session_factory=session_factory)
    assert r == {"ok": True, "key": KEY, "changed": True, "version": 2, "value": 1}
    s = setting(inspect_configuration(KEY, session_factory))
    assert s["active_value"] == 1
    assert s["active_version"] == 2
    assert [h["version"] for h in s["history"]] == [1, 2]
    assert s["history"][1]["source"] == "operator"


def test_same_value_does_not_create_a_version(session_factory):
    current = get_setting(KEY, session_factory)
    r = set_config(KEY, current, session_factory=session_factory)
    assert r["ok"] and r["changed"] is False
    assert len(setting(inspect_configuration(KEY, session_factory))["history"]) == 1


@pytest.mark.parametrize("bad", ["ten", True, 0, 101, 2.5, None])
def test_invalid_values_are_rejected(session_factory, bad):
    r = set_config(KEY, bad, session_factory=session_factory)
    assert r["ok"] is False and r["error_code"] == "INVALID_VALUE"
    assert len(setting(inspect_configuration(KEY, session_factory))["history"]) == 1


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), -1, 61, "fast"])
def test_float_setting_validation(session_factory, bad):
    r = set_config("worker_poll_interval_seconds", bad, session_factory=session_factory)
    assert r["ok"] is False and r["error_code"] == "INVALID_VALUE"


def test_unknown_and_secret_keys(session_factory):
    assert set_config("nope", 1, session_factory=session_factory)["error_code"] == "UNKNOWN_KEY"
    assert inspect_configuration("nope", session_factory)["error_code"] == "UNKNOWN_KEY"
    assert set_config("database_url", "x", session_factory=session_factory)["error_code"] == "NOT_CHANGEABLE"
    assert restore_config_version("jwt_secret", 1, session_factory)["error_code"] == "NOT_CHANGEABLE"


def test_only_neutral_sources_are_accepted(session_factory):
    r = set_config(KEY, 5, source="chaos", session_factory=session_factory)
    assert r["error_code"] == "INVALID_SOURCE"
    with session_factory() as db:
        db.add(ConfigVersion(key=KEY, version=9, value=5, source="chaos"))
        with pytest.raises(IntegrityError):
            db.commit()


def test_restore_saves_old_value_as_new_version(session_factory):
    original = get_setting(KEY, session_factory)
    set_config(KEY, 1, session_factory=session_factory)
    r = restore_config_version(KEY, 1, session_factory)
    assert r["ok"] and r["changed"] and r["new_version"] == 3 and r["value"] == original
    s = setting(inspect_configuration(KEY, session_factory))
    assert s["active_value"] == original
    assert [h["version"] for h in s["history"]] == [1, 2, 3]
    assert s["history"][1]["value"] == 1  # earlier records are untouched
    assert s["history"][2]["source"] == "recovery"
    assert s["history"][2]["restored_from_version"] == 1


def test_restoring_the_active_value_changes_nothing(session_factory):
    r = restore_config_version(KEY, 1, session_factory)
    assert r["ok"] and r["changed"] is False
    assert len(setting(inspect_configuration(KEY, session_factory))["history"]) == 1


@pytest.mark.parametrize("bad", [0, -1, True, "1", 1.0])
def test_invalid_version_format(session_factory, bad):
    assert restore_config_version(KEY, bad, session_factory)["error_code"] == "INVALID_VERSION"


def test_missing_version(session_factory):
    assert restore_config_version(KEY, 99, session_factory)["error_code"] == "VERSION_NOT_FOUND"


def test_secrets_never_appear(session_factory, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://bank:SuperSecret123@db:5432/banking")
    monkeypatch.setenv("JWT_SECRET", "my-fake-jwt-secret-value-0001")
    text = json.dumps(inspect_configuration(session_factory=session_factory))
    for secret in ("SuperSecret123", "my-fake-jwt-secret-value-0001", "postgresql+psycopg"):
        assert secret not in text
    assert "[REDACTED]" in text


def test_history_never_mentions_tests(session_factory):
    set_config(KEY, 1, session_factory=session_factory)
    restore_config_version(KEY, 1, session_factory)
    text = json.dumps(inspect_configuration(session_factory=session_factory)).lower()
    for word in ("chaos", "scenario", "holdout", "hold-out", "inject"):
        assert word not in text


def test_allowlist_shows_ranges_but_no_correct_values():
    allowed = describe_allowed_settings()
    assert {a["key"] for a in allowed} == set(SETTINGS)
    for item in allowed:
        assert set(item) == {"key", "type", "min", "max", "changeable"}


def test_get_setting_rejects_secrets_and_unknown_keys(session_factory):
    for key in ("database_url", "nope"):
        with pytest.raises(ValueError):
            get_setting(key, session_factory)


@pytest.mark.parametrize(
    "text, secret",
    [
        ("postgresql://bank:Passw0rd@db:5432/banking", "Passw0rd"),
        ("connecting with password=hunter2 now", "hunter2"),
        ("api_key: sk-abc123", "sk-abc123"),
        ("Authorization: Bearer eyJhbGciOi.payload.sig", "eyJhbGciOi"),
        ("token=abc.def.ghi&user=ali", "abc.def.ghi"),
    ],
)
def test_redact_text_hides_secrets(text, secret):
    assert secret not in redact_text(text)
    assert "[REDACTED]" in redact_text(text)


def test_redact_text_keeps_normal_text():
    assert redact_text("Transfer processed: successful") == "Transfer processed: successful"

def test_validate_returns_only_ok_and_changes_nothing(session_factory):
    set_config(KEY, 1, session_factory=session_factory)
    before = inspect_configuration(KEY, session_factory)
    assert validate_config_change(KEY, 1, session_factory) == {"ok": True}
    assert validate_config_change(KEY, 2, session_factory) == {"ok": True}  # active and old look the same
    assert inspect_configuration(KEY, session_factory) == before


@pytest.mark.parametrize(
    "key, version, code",
    [
        ("nope", 1, "UNKNOWN_KEY"),
        ("database_url", 1, "NOT_CHANGEABLE"),
        (KEY, 99, "VERSION_NOT_FOUND"),
        (KEY, 0, "INVALID_VERSION"),
        (KEY, True, "INVALID_VERSION"),
        (KEY, "1", "INVALID_VERSION"),
    ],
)
def test_validate_errors(session_factory, key, version, code):
    r = validate_config_change(key, version, session_factory)
    assert r["ok"] is False and r["error_code"] == code
    assert "value" not in r