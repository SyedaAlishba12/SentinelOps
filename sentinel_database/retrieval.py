"""Past-incident retrieval (Member 4).

Simple retrieval from SQLite by service, alert type and text matching.
Returns earlier diagnoses and which recovery actions worked or failed.
No vector database is used.

Conventions this module relies on:
- The Diagnoser stores each diagnosis with save_agent_log(agent_name="diagnoser",
  response=<Diagnosis dict>), so the response holds root_cause, confidence
  and evidence.
- The Supervisor stores each recovery with save_recovery_log(...,
  health_check_result={"recovered": True/False, ...}).
"""

from __future__ import annotations

import re
from collections import defaultdict

from sqlalchemy import select

from contracts.enums import ServiceName
from sentinel_database.db import _db_errors, _enum_value, _err, _iso, _uuid_str, session_scope
from sentinel_database.models import AgentLog, Incident, RecoveryLog

DIAGNOSER_AGENT_NAME = "diagnoser"
CANDIDATE_LIMIT = 200
MAX_RESULTS = 20

_STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "for", "from", "has", "have", "in", "is",
    "it", "its", "of", "on", "or", "that", "the", "this", "to", "was", "with", "not", "no",
}


def _stem(token: str) -> str:
    for suffix in ("ing", "ed", "es", "s"):
        if len(token) > len(suffix) + 2 and token.endswith(suffix):
            return token[: -len(suffix)]
    return token


def _tokens(text: str) -> set[str]:
    words = re.findall(r"[a-z0-9]+", (text or "").lower())
    return {_stem(w) for w in words if w not in _STOPWORDS}


def _recovery_outcome(health_check_result: dict | None, execution_result: dict | None) -> str:
    """worked / failed / unknown, judged from health checks, never from the AI."""
    if isinstance(health_check_result, dict) and isinstance(health_check_result.get("recovered"), bool):
        return "worked" if health_check_result["recovered"] else "failed"
    if isinstance(execution_result, dict) and execution_result.get("success") is False:
        return "failed"
    return "unknown"


def _diagnosis_from_log(response) -> dict | None:
    if isinstance(response, dict) and response.get("root_cause"):
        return {
            "root_cause": response.get("root_cause"),
            "confidence": response.get("confidence"),
            "evidence": response.get("evidence") or [],
        }
    return None


@_db_errors
def search_past_incidents(
    query: str = "",
    service: str | None = None,
    limit: int = 5,
    exclude_incident_id: str | None = None,
) -> dict:
    """Find earlier incidents that resemble the current symptoms.

    query: free text (alert type, symptom words). service: only this service.
    exclude_incident_id: leave out the incident being investigated right now.

    Returns {"ok": True, "results": [...], "action_summary": {...}}. Each result
    has the earlier diagnoses and the recovery attempts with an outcome of
    "worked", "failed" or "unknown". action_summary counts outcomes per
    "action:target" over all matching incidents.
    """
    if query is not None and not isinstance(query, str):
        return _err("INVALID_INPUT", "query must be a string.")

    service_value = None
    if service is not None:
        try:
            service_value = _enum_value(ServiceName, service)
        except ValueError:
            return _err("INVALID_INPUT", f"Unknown service: {service!r}.")

    exclude = None
    if exclude_incident_id is not None:
        try:
            exclude = _uuid_str(exclude_incident_id)
        except ValueError:
            return _err("INVALID_INPUT", "exclude_incident_id must be a UUID.")

    try:
        limit = max(1, min(int(limit), MAX_RESULTS))
    except (TypeError, ValueError):
        return _err("INVALID_INPUT", "limit must be a number.")

    query_tokens = _tokens(query or "")

    with session_scope() as session:
        stmt = select(Incident).order_by(Incident.created_at.desc()).limit(CANDIDATE_LIMIT)
        if service_value:
            stmt = stmt.where(Incident.service == service_value)
        if exclude:
            stmt = stmt.where(Incident.incident_id != exclude)
        incidents = list(session.scalars(stmt))
        if not incidents:
            return {"ok": True, "results": [], "action_summary": {}}

        ids = [i.incident_id for i in incidents]
        diagnoses: dict[str, list[dict]] = defaultdict(list)
        for log in session.scalars(
            select(AgentLog)
            .where(AgentLog.incident_id.in_(ids), AgentLog.agent_name == DIAGNOSER_AGENT_NAME)
            .order_by(AgentLog.timestamp, AgentLog.id)
        ):
            diagnosis = _diagnosis_from_log(log.response)
            if diagnosis:
                diagnoses[log.incident_id].append(diagnosis)

        recoveries: dict[str, list[dict]] = defaultdict(list)
        for rec in session.scalars(
            select(RecoveryLog)
            .where(RecoveryLog.incident_id.in_(ids))
            .order_by(RecoveryLog.recovery_timestamp, RecoveryLog.id)
        ):
            recoveries[rec.incident_id].append(
                {
                    "action": rec.executed_action,
                    "target": rec.target,
                    "parameters": rec.parameters,
                    "outcome": _recovery_outcome(rec.health_check_result, rec.execution_result),
                    "recovery_timestamp": _iso(rec.recovery_timestamp),
                }
            )

        matches = []
        for incident in incidents:  # newest first, so ties stay newest first
            score = 0.0
            if query_tokens:
                alert_words = _tokens(incident.alert_type.replace("_", " "))
                if alert_words and alert_words <= query_tokens:
                    score += 3.0
                score += min(len(query_tokens & _tokens(incident.description)), 4) * 1.0
                evidence_text = " ".join(
                    " ".join(d["evidence"]) for d in diagnoses.get(incident.incident_id, [])
                )
                score += min(len(query_tokens & _tokens(evidence_text)), 4) * 0.5
                if service_value is None:
                    service_words = _tokens(incident.service.replace("-", " "))
                    if service_words and service_words <= query_tokens:
                        score += 1.5
                if score <= 0:
                    continue
            matches.append((score, incident))

        matches.sort(key=lambda m: -m[0])  # stable: newest first among equal scores

        action_summary: dict[str, dict[str, int]] = {}
        for _, incident in matches:
            for rec in recoveries.get(incident.incident_id, []):
                key = f"{rec['action']}:{rec['target']}"
                counts = action_summary.setdefault(key, {"worked": 0, "failed": 0, "unknown": 0})
                counts[rec["outcome"]] += 1

        results = [
            {
                "incident_id": incident.incident_id,
                "service": incident.service,
                "alert_type": incident.alert_type,
                "description": incident.description,
                "status": incident.status,
                "created_at": _iso(incident.created_at),
                "diagnoses": diagnoses.get(incident.incident_id, []),
                "recovery_attempts": recoveries.get(incident.incident_id, []),
                "score": round(score, 2),
            }
            for score, incident in matches[:limit]
        ]
        return {"ok": True, "results": results, "action_summary": action_summary}
