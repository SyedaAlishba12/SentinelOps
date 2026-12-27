"""LLM client for the Diagnoser and Remediator (Member 4).

- BaseLLMClient: provider-independent logic: JSON parsing and validation,
  limited retries (rate limits, timeouts, invalid output), usage counting,
  deadline handling and last-mile secret redaction.
- GeminiClient: the Google Gemini API (team decision).
- Errors are returned, never raised, in the shared format
  {"ok": False, "error_code": "...", "message": "..."} so the Supervisor can
  escalate instead of inventing a diagnosis.

Configuration comes from environment variables (see .env.example). Never
commit API keys.
"""

from __future__ import annotations

import contextvars
import json
import os
import re
import time
from dataclasses import asdict, dataclass
from typing import Any, Callable

from llm.redaction import redact_secrets

DEFAULT_MODEL = "gemini-3.5-flash-lite"
DEFAULT_REQUEST_TIMEOUT = 30.0
DEFAULT_MAX_RETRIES = 3

ERROR_RATE_LIMITED = "LLM_RATE_LIMITED"
ERROR_UNAVAILABLE = "LLM_UNAVAILABLE"
ERROR_TIMEOUT = "LLM_TIMEOUT"
ERROR_AUTH = "LLM_AUTH_ERROR"
ERROR_INVALID_REQUEST = "LLM_INVALID_REQUEST"
ERROR_INVALID_OUTPUT = "LLM_INVALID_OUTPUT"
ERROR_NOT_CONFIGURED = "LLM_NOT_CONFIGURED"


# Incident and agent context for optional request tracing.
trace_context: contextvars.ContextVar = contextvars.ContextVar(
    "llm_trace", default=(None, None)
)


def write_trace(entry: dict) -> None:
    """Append one provider attempt to LLM_TRACE_FILE; disabled when unset."""
    path = os.environ.get("LLM_TRACE_FILE")
    if not path:
        return

    try:
        incident_id, agent = trace_context.get()
        record = {
            "time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "incident_id": incident_id,
            "agent": agent,
            **entry,
        }
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "a", encoding="utf-8") as stream:
            stream.write(json.dumps(record, default=str) + "\n")
    except Exception:
        # Tracing must never interrupt an incident workflow.
        pass


class LLMConfigError(RuntimeError):
    """The client cannot be created (for example, no API key)."""


class LLMProviderError(Exception):
    """A provider call failed. kind decides whether it is retried."""

    RATE_LIMITED = "rate_limited"
    UNAVAILABLE = "unavailable"
    TIMEOUT = "timeout"
    AUTH = "auth"
    INVALID_REQUEST = "invalid_request"

    def __init__(self, kind: str, message: str = "", retry_after: float | None = None):
        super().__init__(message)
        self.kind = kind
        self.retry_after = retry_after


_KIND_TO_CODE = {
    LLMProviderError.RATE_LIMITED: ERROR_RATE_LIMITED,
    LLMProviderError.UNAVAILABLE: ERROR_UNAVAILABLE,
    LLMProviderError.TIMEOUT: ERROR_TIMEOUT,
    LLMProviderError.AUTH: ERROR_AUTH,
    LLMProviderError.INVALID_REQUEST: ERROR_INVALID_REQUEST,
}
_RETRYABLE = {LLMProviderError.RATE_LIMITED, LLMProviderError.UNAVAILABLE, LLMProviderError.TIMEOUT}


def _error(code: str, message: str) -> dict:
    return {"ok": False, "error_code": code, "message": message}


@dataclass
class UsageStats:
    """Counts needed to plan evaluation runs against free-tier limits."""

    requests: int = 0
    successful_requests: int = 0
    prompt_tokens: int = 0
    output_tokens: int = 0
    rate_limit_hits: int = 0
    retries: int = 0
    invalid_outputs: int = 0

    def snapshot(self) -> dict:
        return asdict(self)


def usage_difference(after: dict, before: dict) -> dict:
    return {key: after[key] - before.get(key, 0) for key in after}


def parse_json_text(text: str) -> dict:
    """Parse a model reply into a JSON object (tolerates ```json fences and chatter)."""
    if not isinstance(text, str) or not text.strip():
        raise ValueError("The reply was empty.")
    cleaned = text.strip()
    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        data = json.loads(cleaned)
    except json.JSONDecodeError:
        start, end = cleaned.find("{"), cleaned.rfind("}")
        if start == -1 or end <= start:
            raise ValueError("The reply was not valid JSON.") from None
        try:
            data = json.loads(cleaned[start : end + 1])
        except json.JSONDecodeError:
            raise ValueError("The reply was not valid JSON.") from None
    if not isinstance(data, dict):
        raise ValueError("The reply must be a single JSON object.")
    return data


class BaseLLMClient:
    """Provider-independent behaviour. Subclasses implement _generate_text."""

    def __init__(
        self,
        *,
        max_retries: int = DEFAULT_MAX_RETRIES,
        invalid_output_retries: int = 2,
        backoff_seconds: float = 2.0,
        max_backoff_seconds: float = 30.0,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.max_retries = max_retries
        self.invalid_output_retries = invalid_output_retries
        self.backoff_seconds = backoff_seconds
        self.max_backoff_seconds = max_backoff_seconds
        self._sleep = sleep
        self._clock = clock
        self.usage = UsageStats()

    # -- to be provided by subclasses --------------------------------------

    def _generate_text(self, system: str, messages: list[dict]) -> tuple[str, int, int]:
        """Return (text, prompt_tokens, output_tokens). Raise LLMProviderError on failure."""
        raise NotImplementedError

    def _known_secrets(self) -> tuple[str, ...]:
        return ()

    # -- public API ----------------------------------------------------------

    def clean(self, text: str) -> str:
        return redact_secrets(text, self._known_secrets())

    def generate_json(
        self,
        system: str,
        messages: list[dict],
        *,
        validate: Callable[[dict], Any] | None = None,
        deadline: float | None = None,
    ) -> dict:
        """Ask for one JSON object.

        messages: [{"role": "user" | "model", "content": str}], ending with a user turn.
        validate: optional callable; raise ValueError with a clear reason to make the
            model try again. Its return value becomes result["data"].
        deadline: absolute time on this client's clock (time.monotonic by default).

        Returns {"ok": True, "data", "raw_text", "usage"} or the shared error dict.
        """
        conversation = [
            {"role": m["role"], "content": self.clean(m["content"])} for m in messages
        ]
        system = self.clean(system)
        invalid = 0
        while True:
            outcome = self._request_with_retries(system, conversation, deadline)
            if not outcome["ok"]:
                return outcome
            text = outcome["text"]
            try:
                data = parse_json_text(text)
                if validate is not None:
                    data = validate(data)
            except (ValueError, TypeError) as exc:
                invalid += 1
                self.usage.invalid_outputs += 1
                reason = " ".join(str(exc).split())[:500]
                if invalid > self.invalid_output_retries:
                    return _error(
                        ERROR_INVALID_OUTPUT,
                        f"The model output stayed invalid after {self.invalid_output_retries} retries: {reason}",
                    )
                conversation = conversation + [
                    {"role": "model", "content": self.clean(text)[:2000] or "(empty reply)"},
                    {
                        "role": "user",
                        "content": (
                            f"Your last reply was not accepted: {reason}\n"
                            "Reply again with a single valid JSON object only, in the required format."
                        ),
                    },
                ]
                continue
            return {"ok": True, "data": data, "raw_text": text, "usage": self.usage.snapshot()}

    # -- internals -----------------------------------------------------------

    def _request_with_retries(self, system: str, conversation: list[dict], deadline: float | None) -> dict:
        attempt = 0
        while True:
            if deadline is not None and self._clock() >= deadline:
                return _error(ERROR_TIMEOUT, "The time limit for this LLM task was reached.")
            self.usage.requests += 1
            try:
                text, prompt_tokens, output_tokens = self._generate_text(system, conversation)
            except LLMProviderError as exc:
                if exc.kind == LLMProviderError.RATE_LIMITED:
                    self.usage.rate_limit_hits += 1
                code = _KIND_TO_CODE.get(exc.kind, ERROR_UNAVAILABLE)
                message = self.clean(str(exc)) or code
                write_trace({
                    "sent": conversation[-1]["content"] if conversation else "",
                    "error": f"{code}: {message}",
                })
                if exc.kind not in _RETRYABLE or attempt >= self.max_retries:
                    return _error(code, message)
                wait = exc.retry_after or min(self.backoff_seconds * (2**attempt), self.max_backoff_seconds)
                if deadline is not None and self._clock() + wait >= deadline:
                    return _error(code, f"{message} (no time left to retry)")
                self.usage.retries += 1
                self._sleep(wait)
                attempt += 1
                continue
            self.usage.successful_requests += 1
            self.usage.prompt_tokens += prompt_tokens
            self.usage.output_tokens += output_tokens
            write_trace({
                "sent": conversation[-1]["content"] if conversation else "",
                "reply": self.clean(text),
            })
            return {"ok": True, "text": text}


class GeminiClient(BaseLLMClient):
    """Google Gemini through the google-genai SDK, in JSON mode."""

    def __init__(
        self,
        api_key: str | None = None,
        model: str | None = None,
        request_timeout: float = DEFAULT_REQUEST_TIMEOUT,
        temperature: float = 0.0,
        sdk_client: Any = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self.model = model or os.environ.get("GEMINI_MODEL") or DEFAULT_MODEL
        self.temperature = temperature
        self._api_key = api_key or os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
        if sdk_client is None:
            if not self._api_key:
                raise LLMConfigError(
                    "GEMINI_API_KEY is not set. Put it in your .env file (never commit it)."
                )
            from google import genai
            from google.genai import types

            sdk_client = genai.Client(
                api_key=self._api_key,
                http_options=types.HttpOptions(timeout=int(request_timeout * 1000)),
            )
        self._sdk = sdk_client

    def _known_secrets(self) -> tuple[str, ...]:
        return (self._api_key,) if self._api_key else ()

    def _generate_text(self, system: str, messages: list[dict]) -> tuple[str, int, int]:
        from google.genai import errors, types

        contents = [
            types.Content(role=m["role"], parts=[types.Part(text=m["content"])]) for m in messages
        ]
        config = types.GenerateContentConfig(
            system_instruction=system,
            response_mime_type="application/json",
            temperature=self.temperature,
        )
        try:
            response = self._sdk.models.generate_content(
                model=self.model, contents=contents, config=config
            )
        except errors.APIError as exc:
            raise self._translate(exc) from exc
        except LLMProviderError:
            raise
        except Exception as exc:  # network and timeout errors from the HTTP layer
            name = type(exc).__name__
            kind = LLMProviderError.TIMEOUT if "timeout" in name.lower() else LLMProviderError.UNAVAILABLE
            raise LLMProviderError(kind, f"{name}: {exc}") from exc

        try:
            text = response.text or ""
        except Exception:  # blocked or empty candidates
            text = ""
        usage = getattr(response, "usage_metadata", None)
        prompt_tokens = int(getattr(usage, "prompt_token_count", 0) or 0)
        output_tokens = int(getattr(usage, "candidates_token_count", 0) or 0)
        return text, prompt_tokens, output_tokens

    @staticmethod
    def _translate(exc: Any) -> LLMProviderError:
        code = getattr(exc, "code", None)
        message = f"Gemini API error {code}: {str(exc)[:300]}"
        if code == 429:
            retry_after = None
            match = re.search(r'retryDelay"?\s*[:=]\s*"?(\d+(?:\.\d+)?)s', json.dumps(getattr(exc, "details", None), default=str))
            if match:
                retry_after = min(float(match.group(1)), 60.0)
            return LLMProviderError(LLMProviderError.RATE_LIMITED, message, retry_after)
        if code in (408, 504):
            return LLMProviderError(LLMProviderError.TIMEOUT, message)
        if code in (401, 403):
            return LLMProviderError(LLMProviderError.AUTH, message)
        if isinstance(code, int) and code >= 500:
            return LLMProviderError(LLMProviderError.UNAVAILABLE, message)
        return LLMProviderError(LLMProviderError.INVALID_REQUEST, message)


def load_environment() -> None:
    """Load .env from the project folder if python-dotenv is installed."""
    try:
        from dotenv import find_dotenv, load_dotenv
    except ImportError:
        return
    load_dotenv(find_dotenv(usecwd=True), override=False)


def create_llm_client(**overrides: Any) -> GeminiClient:
    """Build the production client from environment variables.

    GEMINI_API_KEY (required), GEMINI_MODEL, LLM_TIMEOUT_SECONDS, LLM_MAX_RETRIES.
    Raises LLMConfigError if the key is missing.
    """
    load_environment()
    settings: dict[str, Any] = {
        "request_timeout": float(os.environ.get("LLM_TIMEOUT_SECONDS", DEFAULT_REQUEST_TIMEOUT)),
        "max_retries": int(os.environ.get("LLM_MAX_RETRIES", DEFAULT_MAX_RETRIES)),
    }
    settings.update(overrides)
    return GeminiClient(**settings)
