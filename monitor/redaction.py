"""Common redaction layer for ALL diagnostic output (Member 3).

Everything the Diagnoser, the Remediator or the external LLM provider can see about the running
system passes through `redact()` first: logs, metrics, container info, configuration values and
history, health-check results and ERROR MESSAGES. Member 2's source-level configuration
redaction stays in place; this is an additional boundary, not a replacement.

Layers (all applied, in this order):
  1  private-key blocks
  2  URLs that carry credentials (postgresql://user:pass@host/db ...)  -> whole URL removed
  3  Authorization / Cookie headers and bare "Bearer <token>"
  4  name=value / "name": "value" / --flag value  where the NAME looks secret
  5  well-known token formats (JWT, GitHub, OpenAI/Anthropic-style, Google, AWS, Slack, Groq)
  6  the ACTUAL secret values configured on this machine (env vars named *password*, *secret*,
     *token*, *api_key* ...) wherever they appear, in any format
  7  ground-truth guard: lines that mention test machinery are withheld
Structures are walked recursively: a secret-looking KEY redacts its value whatever the type.

Design rules: never mutate the input, never raise to the caller for ordinary data, be idempotent
(redact(redact(x)) == redact(x)), and prefer over-redacting to leaking.
"""
from __future__ import annotations

import os
import re
from typing import Any

REDACTED = "[REDACTED]"
CONNECTION = "[REDACTED_CONNECTION_STRING]"
PRIVATE_KEY = "[REDACTED_PRIVATE_KEY]"
WITHHELD = "[line withheld]"

# ---------------------------------------------------------------- what counts as secret
_SECRET_WORDS = (r"password|passwd|pwd|passphrase|secret|token|api[_\-]?key|apikey|access[_\-]?key|"
                 r"private[_\-]?key|credentials?|authorization|cookie|connection[_\-]?string|"
                 r"(?:database|db|redis|broker)[_\-]?(?:url|uri|dsn)|dsn")
SENSITIVE_KEY = re.compile(_SECRET_WORDS, re.I)

# Fields that hold the VALUE of a named setting; redacted when the setting's name is secret.
VALUE_FIELDS = {"value", "old_value", "new_value", "current_value", "previous_value", "default",
                "default_value", "setting_value", "from", "to"}
LABEL_FIELDS = ("key", "name", "setting", "config_key")

# Values that must never be scrubbed as "known secrets" because they are everyday words here.
_BENIGN_VALUES = {"banking-api", "postgres", "redis", "payment-worker", "banking", "sentinelops",
                  "localhost", "true", "false", "none", "null", "admin", "default", "changeme"}
# Default secret that ships inside the banking code (banking/services/auth.py) if JWT_SECRET is unset.
KNOWN_DEV_SECRETS = ("dev-only-secret-change-me-use-env-var",)
_SECRET_ENV_NAME = re.compile(r"password|passwd|secret|token|api[_\-]?key|private[_\-]?key|credential|"
                              r"database_url|redis_url", re.I)

# Ground truth must never reach an agent. Lines mentioning test machinery are withheld.
TEST_MARKERS = re.compile(r"chaos|scenario|hold-?out|fault[_\- ]?hook|injected|inject_failure|ground[_\- ]?truth", re.I)

_P = re.compile
PRIVATE_KEY_BLOCK = _P(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.S)
CREDENTIAL_URL = _P(r"(?<![A-Za-z0-9+.\-])[A-Za-z][A-Za-z0-9+.\-]{0,30}://[^\s'\"/]*(?::[^\s'\"]*)?@[^\s'\"]+")
AUTH_HEADER = _P(r"(?i)\b(proxy-authorization|authorization)\b([\"']?\s*[:=]\s*[\"']?)"
                 r"(?:(?:bearer|basic|token|digest|negotiate)\s+)?[^\s\"',;]+")
COOKIE_HEADER = _P(r"(?i)\b(set-cookie|cookie)\b(\s*:\s*)[^\r\n]+")
BEARER = _P(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=\-]{6,}")
# {0,40}: bounded on purpose - unbounded repeats made long log lines (base64 blobs) take seconds.
KEY_VALUE = _P(r"(?i)(?P<key>[\"']?[\w.\-]{0,40}(?:" + _SECRET_WORDS + r")[\w.\-]{0,40}[\"']?)(?P<sep>\s*[:=]\s*)"
               r"(?P<val>\"[^\"]*\"|'[^']*'|[^\s,;&})\]]+)")
CLI_FLAG = _P(r"(?i)(--?(?:password|passwd|pwd|token|api[_\-]?key|secret)(?:\s+|=))(\S+)")
TOKEN_FORMATS = [
    _P(r"\beyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]*"),   # JWT
    _P(r"\bgh[pousr]_[A-Za-z0-9]{20,}"),                                   # GitHub
    _P(r"\bsk-[A-Za-z0-9_\-]{16,}"),                                       # OpenAI / Anthropic style
    _P(r"\bAIza[0-9A-Za-z_\-]{30,}"),                                      # Google API key
    _P(r"\bAKIA[0-9A-Z]{16}\b"),                                           # AWS access key id
    _P(r"\bxox[baprs]-[A-Za-z0-9\-]{10,}"),                                # Slack
    _P(r"\bgsk_[A-Za-z0-9]{20,}"),                                         # Groq
]


def known_secrets() -> list[str]:
    """Actual secret values configured on this machine (longest first)."""
    values = set(KNOWN_DEV_SECRETS)
    for name, value in os.environ.items():
        if not value or not _SECRET_ENV_NAME.search(name):
            continue
        embedded = re.search(r"://[^:/@\s]*:([^@\s]+)@", value)       # password inside a URL value
        for candidate in (value, embedded.group(1) if embedded else None):
            if candidate and len(candidate) >= 6 and candidate.lower() not in _BENIGN_VALUES:
                values.add(candidate)
    return sorted(values, key=len, reverse=True)


class _Redactor:
    def __init__(self) -> None:
        self.count = 0
        self._known = known_secrets()

    def _sub(self, pattern, repl, text):
        new, n = pattern.subn(repl, text)
        self.count += n
        return new

    # -- strings ------------------------------------------------------
    def text(self, text: str) -> str:
        text = self._sub(PRIVATE_KEY_BLOCK, PRIVATE_KEY, text)
        text = self._sub(CREDENTIAL_URL, CONNECTION, text)
        text = self._sub(AUTH_HEADER, lambda m: f"{m.group(1)}{m.group(2)}{REDACTED}", text)
        text = self._sub(COOKIE_HEADER, lambda m: f"{m.group(1)}{m.group(2)}{REDACTED}", text)
        text = self._sub(BEARER, f"Bearer {REDACTED}", text)

        def key_value(m):
            val = m.group("val")
            if val.startswith("[REDACTED"):
                return m.group(0)                                    # already clean -> idempotent
            quote = val[0] if val[0] in "\"'" else ""
            return f"{m.group('key')}{m.group('sep')}{quote}{REDACTED}{quote}"

        if SENSITIVE_KEY.search(text):                               # cheap pre-filter: most lines have none
            text = self._sub(KEY_VALUE, key_value, text)
        text = self._sub(CLI_FLAG, lambda m: f"{m.group(1)}{REDACTED}", text)
        for pattern in TOKEN_FORMATS:
            text = self._sub(pattern, REDACTED, text)
        for secret in self._known:
            if secret in text:
                self.count += text.count(secret)
                text = text.replace(secret, REDACTED)
        return self._guard(text)

    def _guard(self, text: str) -> str:
        if not TEST_MARKERS.search(text):
            return text
        lines = text.split("\n")
        kept = [WITHHELD if TEST_MARKERS.search(line) else line for line in lines]
        self.count += sum(1 for a, b in zip(lines, kept) if a != b)
        return "\n".join(kept)

    # -- structures ---------------------------------------------------
    def walk(self, obj: Any, secret_setting: bool = False) -> Any:
        """secret_setting: we are inside a setting whose name is secret (e.g. its history list),
        so VALUE_FIELDS of nested entries are redacted too."""
        if isinstance(obj, str):
            return self.text(obj)
        if isinstance(obj, bytes):
            return self.text(obj.decode("utf-8", errors="replace"))
        if isinstance(obj, dict):
            return self._dict(obj, secret_setting)
        if isinstance(obj, (list, tuple, set, frozenset)):
            return [self.walk(item, secret_setting) for item in obj]
        if obj is None or isinstance(obj, (bool, int, float)):
            return obj
        return self.text(str(obj))                                  # unknown object: stringify, then scrub

    def _dict(self, d: dict, inherited: bool = False) -> dict:
        label = next((d[f] for f in LABEL_FIELDS if isinstance(d.get(f), str)), None)
        secret_setting = inherited or bool(label and SENSITIVE_KEY.search(label))
        out = {}
        for key, value in d.items():
            name = str(key)
            if SENSITIVE_KEY.search(name) or (secret_setting and name.lower() in VALUE_FIELDS):
                if value is None or isinstance(value, bool):
                    out[key] = value
                else:
                    out[key] = REDACTED
                    self.count += 1
            else:
                out[key] = self.walk(value, secret_setting)
        return out


def redact(obj: Any) -> Any:
    """Return a redacted deep copy. The input is never modified."""
    return _Redactor().walk(obj)


def redact_text(text: str) -> str:
    return _Redactor().text(text)


def redact_lines(lines: list[str]) -> list[str]:
    """Redact log lines. Joined first so multi-line secrets (private keys) are caught."""
    return _Redactor().text("\n".join(lines)).split("\n") if lines else []


def redact_with_report(obj: Any) -> tuple[Any, int]:
    r = _Redactor()
    return r.walk(obj), r.count
