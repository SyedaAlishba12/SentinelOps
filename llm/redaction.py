"""Last-mile secret redaction for anything sent to the external LLM provider.

Member 3's monitoring layer redacts diagnostic output at the source. This is
an additional safety net in the LLM client: nothing leaves the machine without
passing through it, even if an upstream layer misses a secret.
"""

from __future__ import annotations

import re
from typing import Any, Iterable

REDACTED = "[REDACTED]"

# Names that indicate a secret. "token(?!s)" keeps "max_tokens" readable.
_SENSITIVE_NAME = (
    r"(?:pass(?:word|wd)|pwd|secret|token(?!s)|api[_-]?key|apikey|access[_-]?key"
    r"|private[_-]?key|credentials?|authorization)"
)

# password=abc, "db_password": "abc", API_KEY: abc
_KEY_VALUE = re.compile(
    r"(?i)(\b[\w.-]*" + _SENSITIVE_NAME + r"[\w.-]*[\"']?\s*[:=]\s*)([\"']?)(?!\[REDACTED\])([^\s\"',;&}\]]+)"
)
# postgres://user:password@host/db
_URL_CREDENTIALS = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)([^/\s:@]+):([^@\s/]+)@")
# Authorization: Bearer abc.def
_BEARER = re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{6,}")
# Well-known token shapes.
_TOKEN_SHAPES = re.compile(
    r"\b(?:AIza[0-9A-Za-z_-]{20,}|sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}"
    r"|xox[abprs]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16})\b"
)
_SENSITIVE_KEY = re.compile(r"(?i)" + _SENSITIVE_NAME)


def redact_secrets(text: str, known_secrets: Iterable[str] = ()) -> str:
    """Return text with credentials replaced by [REDACTED]."""
    if not isinstance(text, str) or not text:
        return text
    for secret in known_secrets:
        if secret and len(secret) >= 4:
            text = text.replace(secret, REDACTED)
    text = _URL_CREDENTIALS.sub(lambda m: f"{m.group(1)}{m.group(2)}:{REDACTED}@", text)
    text = _BEARER.sub(lambda m: f"{m.group(1)} {REDACTED}", text)
    text = _TOKEN_SHAPES.sub(REDACTED, text)
    text = _KEY_VALUE.sub(lambda m: f"{m.group(1)}{m.group(2)}{REDACTED}", text)
    return text


def redact_obj(value: Any, known_secrets: Iterable[str] = ()) -> Any:
    """Redact a nested dict/list structure (values under secret-looking keys, and all strings)."""
    secrets = tuple(known_secrets)
    if isinstance(value, dict):
        cleaned = {}
        for key, item in value.items():
            if isinstance(key, str) and _SENSITIVE_KEY.search(key) and not isinstance(item, (dict, list)):
                cleaned[key] = REDACTED
            else:
                cleaned[key] = redact_obj(item, secrets)
        return cleaned
    if isinstance(value, (list, tuple)):
        return [redact_obj(item, secrets) for item in value]
    if isinstance(value, str):
        return redact_secrets(value, secrets)
    return value
