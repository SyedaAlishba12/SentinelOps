"""Tests for the common redaction layer (monitor/redaction.py). All secrets below are FAKE."""
import copy
import json

import pytest

from monitor import redaction as r

FAKE_PASSWORD = "Pa55w0rd-FAKE-9988"
FAKE_JWT = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJmYWtlIn0.c2lnbmF0dXJlZmFrZQ"
FAKE_API_KEY = "sk-fake1234567890abcdefghij"
FAKE_GITHUB = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3"


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for name in list(__import__("os").environ):
        if r._SECRET_ENV_NAME.search(name):
            monkeypatch.delenv(name, raising=False)


# ---------------------------------------------------------------- what must be removed
@pytest.mark.parametrize("text, secret", [
    (f"could not connect: postgresql://bank:{FAKE_PASSWORD}@postgres:5432/bank", FAKE_PASSWORD),
    (f"redis://:{FAKE_PASSWORD}@redis:6379/0 refused", FAKE_PASSWORD),
    (f"password={FAKE_PASSWORD} retries=3", FAKE_PASSWORD),
    (f'{{"password": "{FAKE_PASSWORD}", "user": "bob"}}', FAKE_PASSWORD),
    (f"POSTGRES_PASSWORD: {FAKE_PASSWORD}", FAKE_PASSWORD),
    (f"Authorization: Bearer {FAKE_JWT}", FAKE_JWT),
    (f"authorization: Basic dXNlcjpwYXNz", "dXNlcjpwYXNz"),
    (f"Cookie: session=abc123def456; theme=dark", "abc123def456"),
    (f"Set-Cookie: sid=zzz999yyy888; HttpOnly", "zzz999yyy888"),
    (f"sent header bearer {FAKE_JWT}", FAKE_JWT),
    (f"api_key={FAKE_API_KEY}", FAKE_API_KEY),
    (f"calling provider with {FAKE_API_KEY} now", FAKE_API_KEY),
    (f"token {FAKE_GITHUB} used", FAKE_GITHUB),
    (f"JWT_SECRET={FAKE_PASSWORD}", FAKE_PASSWORD),
    (f"connect --password {FAKE_PASSWORD} --host x", FAKE_PASSWORD),
    (f"AKIAABCDEFGHIJKLMNOP leaked", "AKIAABCDEFGHIJKLMNOP"),
    (f"key AIza{'x' * 35}", "AIza" + "x" * 35),
    (f"slack xoxb-1234567890-abcdefghij", "xoxb-1234567890-abcdefghij"),
    (f"groq gsk_{'q' * 24}", "gsk_" + "q" * 24),
    ("secret = 'my-very-private-thing'", "my-very-private-thing"),
    ("dev default dev-only-secret-change-me-use-env-var in use", "dev-only-secret-change-me-use-env-var"),
])
def test_secret_removed(text, secret):
    out = r.redact_text(text)
    assert secret not in out
    assert "[REDACTED" in out


def test_private_key_block_removed_even_across_lines():
    pem = "-----BEGIN RSA PRIVATE KEY-----\nMIIEfakefakefake\nabcdefghijkl\n-----END RSA PRIVATE KEY-----"
    out = r.redact_lines(["before", *pem.split("\n"), "after"])
    joined = "\n".join(out)
    assert "MIIEfake" not in joined and "abcdefghijkl" not in joined
    assert "before" in joined and "after" in joined


def test_unterminated_private_key_is_still_removed():
    out = r.redact_text("-----BEGIN PRIVATE KEY-----\nMIIEfakefakefake")
    assert "MIIEfake" not in out


def test_credential_url_removed_whole():
    out = r.redact_text(f"url=mysql://root:{FAKE_PASSWORD}@db.internal/app failed")
    assert "root" not in out and "db.internal" not in out
    assert "failed" in out


# ---------------------------------------------------------------- what must be kept
@pytest.mark.parametrize("text", [
    "redis.exceptions.ConnectionError: Error 111 connecting to redis:6379. Connection refused.",
    "psycopg2.OperationalError: could not translate host name \"postgres\" to address",
    "FATAL: password authentication failed for user \"bank\"",
    "GET /health 200 OK 12ms",
    "worker processed 20 transfers in 1.4s",
    "memory 412.0 MB (80.5%) cpu 93.2%",
    "Connection refused to postgres:5432 after 3 attempts",
    "Retrying in 2 seconds",
])
def test_diagnostic_information_preserved(text):
    assert r.redact_text(text) == text


def test_error_context_kept_around_a_redacted_secret():
    out = r.redact_text(f"login failed password={FAKE_PASSWORD} user=bob status=401")
    assert "login failed" in out and "user=bob" in out and "status=401" in out


# ---------------------------------------------------------------- structures
def test_nested_structures_are_walked():
    data = {"service": "banking-api", "env": {"DB_PASSWORD": FAKE_PASSWORD, "WORKERS": 4},
            "lines": [f"password={FAKE_PASSWORD}", "ok"], "pairs": ({"token": FAKE_JWT},)}
    out = r.redact(data)
    assert FAKE_PASSWORD not in json.dumps(out) and FAKE_JWT not in json.dumps(out)
    assert out["env"]["WORKERS"] == 4 and out["service"] == "banking-api"
    assert out["lines"][1] == "ok"


def test_secret_key_redacts_non_string_values_too():
    out = r.redact({"password": 123456789, "secret": ["a", "b"], "api_key": {"x": 1}})
    assert out == {"password": r.REDACTED, "secret": r.REDACTED, "api_key": r.REDACTED}


def test_secret_key_with_none_or_bool_is_kept():
    assert r.redact({"password": None, "token": False}) == {"password": None, "token": False}


def test_setting_named_secret_has_value_fields_redacted():
    out = r.redact({"key": "jwt_secret", "value": "abc", "old_value": "def", "version": 3})
    assert out == {"key": "jwt_secret", "value": r.REDACTED, "old_value": r.REDACTED, "version": 3}


def test_setting_not_secret_keeps_value():
    out = r.redact({"key": "worker_batch_size", "value": 20, "version": 2})
    assert out == {"key": "worker_batch_size", "value": 20, "version": 2}


def test_history_of_a_secret_setting_is_redacted_too():
    out = r.redact({"name": "api_token", "version": 2,
                    "history": [{"value": "old-one", "version": 1}, {"value": "old-two", "version": 2}]})
    assert "old-one" not in json.dumps(out) and "old-two" not in json.dumps(out)
    assert [h["version"] for h in out["history"]] == [1, 2]


def test_history_of_a_normal_setting_keeps_values():
    out = r.redact({"name": "worker_batch_size", "history": [{"value": 20, "version": 1}, {"value": 500, "version": 2}]})
    assert [h["value"] for h in out["history"]] == [20, 500]


def test_bytes_are_decoded_and_redacted():
    out = r.redact(f"password={FAKE_PASSWORD}".encode())
    assert FAKE_PASSWORD not in out


def test_unknown_objects_are_stringified_and_scrubbed():
    class Weird:
        def __str__(self):
            return f"password={FAKE_PASSWORD}"
    assert FAKE_PASSWORD not in r.redact(Weird())
    assert FAKE_PASSWORD not in r.redact({"x": Weird()})["x"]


@pytest.mark.parametrize("value", [None, True, 0, 3.5, "", [], {}, ()])
def test_odd_inputs_do_not_crash(value):
    r.redact(value)


# ---------------------------------------------------------------- safety properties
def test_input_is_never_mutated():
    data = {"a": [f"password={FAKE_PASSWORD}", {"token": FAKE_JWT}], "b": {"password": "x"}}
    before = copy.deepcopy(data)
    r.redact(data)
    assert data == before


def test_idempotent():
    data = {"lines": [f"postgresql://u:{FAKE_PASSWORD}@h/d", f"Authorization: Bearer {FAKE_JWT}",
                      f"password={FAKE_PASSWORD}", "plain line"], "password": "x"}
    once = r.redact(data)
    assert r.redact(once) == once


def test_returned_copy_is_independent():
    data = {"lines": ["a", "b"]}
    out = r.redact(data)
    out["lines"].append("c")
    assert data["lines"] == ["a", "b"]


# ---------------------------------------------------------------- machine-specific secrets
def test_secret_from_environment_is_scrubbed_in_any_format(monkeypatch):
    monkeypatch.setenv("SOME_SERVICE_PASSWORD", "weird-Value-42-xyz")
    out = r.redact_text("the value was weird-Value-42-xyz in the middle of text")
    assert "weird-Value-42-xyz" not in out


def test_password_inside_env_url_is_scrubbed_separately(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://bank:EmbeddedPw-77@127.0.0.1:15432/bank")
    assert "EmbeddedPw-77" not in r.redact_text("driver said: bad credentials EmbeddedPw-77")


def test_short_and_benign_env_values_are_not_scrubbed(monkeypatch):
    monkeypatch.setenv("POSTGRES_PASSWORD", "bank")        # < 6 chars
    monkeypatch.setenv("REDIS_URL", "redis")               # benign service name
    assert r.redact_text("connecting to redis and the bank database") == "connecting to redis and the bank database"


def test_known_secrets_sorted_longest_first(monkeypatch):
    monkeypatch.setenv("A_SECRET", "abcdef")
    monkeypatch.setenv("B_SECRET", "abcdefghij")
    secrets = r.known_secrets()
    assert secrets.index("abcdefghij") < secrets.index("abcdef")


# ---------------------------------------------------------------- ground-truth guard
@pytest.mark.parametrize("line", [
    "chaos injector stopped redis",
    "scenario S4 started",
    "this is a hold-out case",
    "holdout run",
    "fault hook enabled: slow_query",
    "fault_hook=memory",
    "injected failure into worker",
    "inject_failure(worker)",
    "ground truth: DATABASE_UNAVAILABLE",
])
def test_test_machinery_lines_are_withheld(line):
    out = r.redact_lines(["normal line", line, "another normal line"])
    assert out == ["normal line", r.WITHHELD, "another normal line"]


def test_guard_applies_to_structure_values_and_errors():
    out = r.redact({"source": "fault hook", "message": "scenario S9 failed", "ok": True})
    assert out["source"] == r.WITHHELD and out["message"] == r.WITHHELD and out["ok"] is True


# ---------------------------------------------------------------- reporting
def test_report_counts_redactions():
    _, none = r.redact_with_report({"a": "all clear"})
    out, count = r.redact_with_report({"password": "x", "line": f"password={FAKE_PASSWORD}"})
    assert none == 0 and count >= 2 and FAKE_PASSWORD not in json.dumps(out)


def test_redact_lines_empty():
    assert r.redact_lines([]) == []
