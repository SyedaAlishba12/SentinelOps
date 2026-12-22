"""Tests for the LLM client, redaction and the Gemini adapter (no network)."""

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from google.genai import errors  # noqa: E402

from llm.fake_client import FakeLLMClient  # noqa: E402
from llm.llm_client import (  # noqa: E402
    GeminiClient,
    LLMConfigError,
    LLMProviderError,
    parse_json_text,
)
from llm.redaction import redact_obj, redact_secrets  # noqa: E402

USER = [{"role": "user", "content": "hello"}]


# ---------------------------------------------------------------- JSON parsing

@pytest.mark.parametrize(
    "text, expected",
    [
        ('{"a": 1}', {"a": 1}),
        ('```json\n{"a": 1}\n```', {"a": 1}),
        ('Sure! Here it is: {"a": 1} Hope that helps.', {"a": 1}),
    ],
)
def test_parse_json_text_accepts_common_shapes(text, expected):
    assert parse_json_text(text) == expected


@pytest.mark.parametrize("text", ["", "   ", "no json here", "[1, 2]", '{"a": ', None])
def test_parse_json_text_rejects_bad_replies(text):
    with pytest.raises(ValueError):
        parse_json_text(text)


# ---------------------------------------------------------------- retries

def test_success_returns_data_and_counts_usage():
    client = FakeLLMClient([{"ok": 1}])
    result = client.generate_json("system", USER)
    assert result["ok"] and result["data"] == {"ok": 1}
    assert client.usage.requests == 1 and client.usage.successful_requests == 1
    assert client.usage.prompt_tokens > 0 and client.usage.output_tokens > 0


def test_rate_limit_is_retried_with_backoff_then_succeeds():
    sleeps = []
    client = FakeLLMClient(
        [LLMProviderError("rate_limited", "429"), LLMProviderError("rate_limited", "429"), {"x": 1}],
        sleep=sleeps.append,
        backoff_seconds=2.0,
    )
    result = client.generate_json("s", USER)
    assert result["ok"]
    assert sleeps == [2.0, 4.0]
    assert client.usage.rate_limit_hits == 2 and client.usage.retries == 2


def test_server_retry_delay_is_respected():
    sleeps = []
    client = FakeLLMClient(
        [LLMProviderError("rate_limited", "429", retry_after=7.0), {"x": 1}], sleep=sleeps.append
    )
    assert client.generate_json("s", USER)["ok"]
    assert sleeps == [7.0]


def test_rate_limit_that_never_clears_returns_controlled_error():
    client = FakeLLMClient([LLMProviderError("rate_limited", "429")] * 4, max_retries=3)
    result = client.generate_json("s", USER)
    assert result == {"ok": False, "error_code": "LLM_RATE_LIMITED", "message": "429"}
    assert client.usage.requests == 4


@pytest.mark.parametrize("kind, code", [("auth", "LLM_AUTH_ERROR"), ("invalid_request", "LLM_INVALID_REQUEST")])
def test_non_retryable_errors_fail_immediately(kind, code):
    client = FakeLLMClient([LLMProviderError(kind, "nope")])
    result = client.generate_json("s", USER)
    assert result["ok"] is False and result["error_code"] == code
    assert client.usage.requests == 1


def test_unavailable_then_timeout_codes():
    assert FakeLLMClient([LLMProviderError("unavailable", "x")] * 4).generate_json("s", USER)["error_code"] == "LLM_UNAVAILABLE"
    assert FakeLLMClient([LLMProviderError("timeout", "x")] * 4).generate_json("s", USER)["error_code"] == "LLM_TIMEOUT"


def test_deadline_stops_retrying():
    now = [0.0]
    client = FakeLLMClient(
        [LLMProviderError("rate_limited", "429", retry_after=30.0), {"x": 1}],
        clock=lambda: now[0],
    )
    result = client.generate_json("s", USER, deadline=10.0)
    assert result["ok"] is False and result["error_code"] == "LLM_RATE_LIMITED"
    assert "no time left" in result["message"]
    assert client.usage.requests == 1


def test_expired_deadline_returns_timeout_without_calling_provider():
    client = FakeLLMClient([], clock=lambda: 100.0)
    result = client.generate_json("s", USER, deadline=50.0)
    assert result["error_code"] == "LLM_TIMEOUT"
    assert client.usage.requests == 0


# ---------------------------------------------------------------- invalid output

def test_invalid_json_is_retried_with_feedback():
    client = FakeLLMClient(["this is not json", {"fixed": True}])
    result = client.generate_json("s", USER)
    assert result["ok"] and result["data"] == {"fixed": True}
    retry_messages = client.calls[1]["messages"]
    assert retry_messages[-2]["role"] == "model"
    assert "not accepted" in retry_messages[-1]["content"]
    assert retry_messages[-1]["role"] == "user"  # the last turn must be a user turn
    assert client.usage.invalid_outputs == 1


def test_validator_errors_are_sent_back_to_the_model():
    def validate(data):
        if data.get("n") != 2:
            raise ValueError("n must be 2")
        return data["n"]

    client = FakeLLMClient([{"n": 1}, {"n": 2}])
    result = client.generate_json("s", USER, validate=validate)
    assert result["data"] == 2
    assert "n must be 2" in client.calls[1]["messages"][-1]["content"]


def test_invalid_output_that_never_improves_returns_controlled_error():
    client = FakeLLMClient(["bad", "bad", "bad"], invalid_output_retries=2)
    result = client.generate_json("s", USER)
    assert result["ok"] is False and result["error_code"] == "LLM_INVALID_OUTPUT"
    assert client.usage.requests == 3


# ---------------------------------------------------------------- redaction

def test_secrets_are_redacted_before_anything_is_sent():
    client = FakeLLMClient([{"ok": 1}])
    client.generate_json(
        "System with password=sysSecret99",
        [{"role": "user", "content": "db postgres://admin:hunter2@db/bank and Authorization: Bearer abcdef123456"}],
    )
    sent = str(client.calls[0])
    for secret in ("hunter2", "abcdef123456", "sysSecret99"):
        assert secret not in sent
    assert "[REDACTED]" in sent


@pytest.mark.parametrize(
    "text, secret",
    [
        ("postgres://user:p4ssw0rd@host:5432/db", "p4ssw0rd"),
        ('{"db_password": "hunter2"}', "hunter2"),
        ("API_KEY=sk-abcdefghijklmnop12345", "sk-abcdefghijklmnop12345"),
        ("GEMINI_API_KEY=AIzaSyA1234567890abcdefghijklmnopqrstuv", "AIzaSyA1234567890abcdefghijklmnopqrstuv"),
        ("secret_key: s3cr3t-value", "s3cr3t-value"),
        ("token=ghp_abcdefghijklmnopqrstuvwxyz0123", "ghp_abcdefghijklmnopqrstuvwxyz0123"),
    ],
)
def test_redact_secrets_removes_credentials(text, secret):
    assert secret not in redact_secrets(text)


def test_redaction_keeps_harmless_text():
    text = "tokens used: 55; max_tokens: 100; passed: true; status exited"
    assert redact_secrets(text) == text


def test_redact_obj_handles_nested_data():
    cleaned = redact_obj({"password": "x", "nested": {"api_key": "y", "url": "mongodb://u:pw@h/db"}, "max_tokens": 5})
    assert cleaned["password"] == "[REDACTED]"
    assert cleaned["nested"]["api_key"] == "[REDACTED]"
    assert "pw" not in cleaned["nested"]["url"]
    assert cleaned["max_tokens"] == 5


# ---------------------------------------------------------------- Gemini adapter

class FakeModels:
    def __init__(self, items):
        self.items = list(items)
        self.calls = []

    def generate_content(self, model, contents, config):
        self.calls.append({"model": model, "contents": contents, "config": config})
        item = self.items.pop(0)
        if isinstance(item, Exception):
            raise item
        return SimpleNamespace(
            text=item, usage_metadata=SimpleNamespace(prompt_token_count=11, candidates_token_count=7)
        )


def gemini(items, **kwargs):
    sdk = SimpleNamespace(models=FakeModels(items))
    kwargs.setdefault("sleep", lambda s: None)
    return GeminiClient(api_key="AIzaFAKEKEY1234567890abcdefghij", sdk_client=sdk, **kwargs), sdk.models


def test_gemini_success_uses_json_mode_and_counts_tokens():
    client, models = gemini(['{"a": 1}'])
    result = client.generate_json("be brief", USER)
    assert result["data"] == {"a": 1}
    call = models.calls[0]
    assert call["model"] == "gemini-3.5-flash-lite"
    assert call["config"].response_mime_type == "application/json"
    assert call["config"].system_instruction == "be brief"
    assert call["contents"][-1].role == "user"
    assert client.usage.prompt_tokens == 11 and client.usage.output_tokens == 7


def test_gemini_model_can_be_chosen_by_environment(monkeypatch):
    monkeypatch.setenv("GEMINI_MODEL", "some-other-model")
    client, models = gemini(['{"a": 1}'])
    client.generate_json("s", USER)
    assert models.calls[0]["model"] == "some-other-model"


def test_gemini_429_is_retried_using_the_servers_retry_delay():
    sleeps = []
    quota = errors.ClientError(
        429,
        {"error": {"code": 429, "message": "quota", "status": "RESOURCE_EXHAUSTED",
                   "details": [{"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "3s"}]}},
    )
    client, _ = gemini([quota, '{"a": 1}'], sleep=sleeps.append)
    assert client.generate_json("s", USER)["ok"]
    assert sleeps == [3.0]
    assert client.usage.rate_limit_hits == 1


def test_gemini_error_codes_are_translated():
    def run(error):
        client, _ = gemini([error] * 5, max_retries=1)
        return client.generate_json("s", USER)["error_code"]

    assert run(errors.ServerError(503, {"error": {"code": 503, "message": "down"}})) == "LLM_UNAVAILABLE"
    assert run(errors.ClientError(401, {"error": {"code": 401, "message": "bad key"}})) == "LLM_AUTH_ERROR"
    assert run(errors.ClientError(404, {"error": {"code": 404, "message": "model gone"}})) == "LLM_INVALID_REQUEST"
    assert run(TimeoutError("read timeout")) == "LLM_TIMEOUT"
    assert run(ConnectionError("no network")) == "LLM_UNAVAILABLE"


def test_empty_gemini_reply_is_treated_as_invalid_output():
    client, _ = gemini(["", "", ""])
    assert client.generate_json("s", USER)["error_code"] == "LLM_INVALID_OUTPUT"


def test_api_key_never_appears_in_error_messages():
    key = "AIzaFAKEKEY1234567890abcdefghij"
    client, _ = gemini([RuntimeError(f"failed with key {key}")] * 5, max_retries=1)
    result = client.generate_json("s", USER)
    assert key not in str(result)


def test_missing_api_key_is_a_clear_config_error(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    with pytest.raises(LLMConfigError, match="GEMINI_API_KEY"):
        GeminiClient()
