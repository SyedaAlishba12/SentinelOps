"""Runbook search (Member 4).

Runbooks are supporting information for the Diagnoser, not instructions.
search_runbook() takes the alert symptom or free-text keywords (for example
"high latency database"), never a failure label, and returns the best
matching runbooks.
"""

from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

RUNBOOK_DIR = Path(__file__).resolve().parent

MIN_SCORE = 2.0
DEFAULT_TOP_K = 3

_STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "for", "from", "has", "have", "in", "is",
    "it", "its", "of", "on", "or", "that", "the", "this", "to", "was", "with", "after", "not",
    "no", "all", "any", "then", "than", "so", "into", "up", "out", "over", "about",
}


def _stem(token: str) -> str:
    for suffix in ("ing", "ed", "es", "s"):
        if len(token) > len(suffix) + 2 and token.endswith(suffix):
            return token[: -len(suffix)]
    return token


def _tokens(text: str) -> list[str]:
    words = re.findall(r"[a-z0-9]+", text.lower())
    return [_stem(w) for w in words if w not in _STOPWORDS]


@lru_cache(maxsize=1)
def _load() -> tuple[dict, ...]:
    runbooks = []
    for path in sorted(RUNBOOK_DIR.glob("*.json")):
        runbooks.append(json.loads(path.read_text(encoding="utf-8")))
    return tuple(runbooks)


def load_runbooks() -> list[dict]:
    """Return all runbooks (copies, so callers cannot change the cache)."""
    return [json.loads(json.dumps(rb)) for rb in _load()]


def _score(runbook: dict, query_tokens: set[str]) -> tuple[float, list[str]]:
    score = 0.0
    strong = False  # a keyword phrase or alert type matched, not just loose words
    matched: list[str] = []

    # Keyword phrases: every word of the phrase appears in the query.
    for phrase in runbook.get("keywords", []):
        words = set(_tokens(phrase))
        if words and words <= query_tokens:
            score += 3.0
            strong = True
            matched.append(phrase)

    # Alert type named in the query, e.g. "SERVICE_DOWN".
    for alert_type in runbook.get("alert_types", []):
        words = set(_tokens(alert_type.replace("_", " ")))
        if words and words <= query_tokens:
            score += 2.0
            strong = True
            matched.append(alert_type)
            break

    # Affected service named in the query, e.g. "payment-worker".
    for service in runbook.get("services", []):
        words = set(_tokens(service.replace("-", " ")))
        if words and words <= query_tokens:
            score += 1.0
            matched.append(service)
            break

    # General overlap with the title, description and symptoms (capped).
    text = " ".join(
        [runbook.get("title", ""), runbook.get("description", "")] + runbook.get("symptoms", [])
    )
    overlap = query_tokens & set(_tokens(text))
    score += min(len(overlap) * 0.5, 3.0)

    # Loose word overlap alone is never enough to call a runbook relevant.
    return (score if strong else 0.0), matched


def search_runbook(query: str, top_k: int = DEFAULT_TOP_K) -> dict:
    """Find runbooks that match an alert symptom or free-text keywords.

    Returns {"ok": True, "results": [...]} with the best matches first, each
    runbook plus its score and matched terms. An empty results list means no
    runbook matched well; the Diagnoser must then rely on its own evidence.
    """
    if not isinstance(query, str) or not query.strip():
        return {"ok": False, "error_code": "INVALID_INPUT", "message": "query must be a non-empty string."}

    query_tokens = set(_tokens(query))
    scored = []
    for runbook in _load():
        score, matched = _score(runbook, query_tokens)
        if score >= MIN_SCORE:
            result = json.loads(json.dumps(runbook))
            result["score"] = round(score, 2)
            result["matched_terms"] = matched
            scored.append(result)

    scored.sort(key=lambda r: (-r["score"], r["id"]))
    return {"ok": True, "results": scored[: max(1, int(top_k))]}
