import re
from typing import Any

REDACTED = "[REDACTED]"

_URL_PASSWORD = re.compile(r"(://[^:/\s@]+:)[^@\s]+(@)")
_KEY_VALUE = re.compile(
    r"(?i)\b(password|passwd|pwd|secret|token|api[_-]?key|authorization)\b"
    r"(\s*[=:]\s*)(?:Bearer\s+)?[^\s,;&\"']+"
)
_BEARER = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+")


def redact_text(text: str) -> str:
    """Hide passwords, tokens and keys inside any piece of text."""
    text = _URL_PASSWORD.sub(r"\1" + REDACTED + r"\2", text)
    text = _KEY_VALUE.sub(lambda m: f"{m.group(1)}{m.group(2)}{REDACTED}", text)
    return _BEARER.sub("Bearer " + REDACTED, text)


def redact_structure(value: Any) -> Any:
    """Apply redact_text to every string inside dicts and lists."""
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, dict):
        return {k: redact_structure(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact_structure(v) for v in value]
    return value