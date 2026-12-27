"""Incident report generator (Member 4).

Collects everything stored for one incident (alert, diagnoses, remediation
proposals, approvals, recovery actions, health checks, escalation) and formats
a readable Markdown report. Member 1 requests generation and may pass the
final workflow data.

    generate_incident_report(incident_id, workflow_data=None) -> dict
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from sentinel_database import (
    get_approval_details,
    get_escalation_details,
    get_incident,
    list_agent_logs,
    list_approvals,
    list_recovery_logs,
)

EVALUATION_NOTES = (
    "Configuration versioning is a shared capability available to the Manual, "
    "Baseline and SentinelOps approaches.",
    "Configuration values are redacted in diagnostic output.",
    "The wrong-configuration hold-out has no dedicated runbook or baseline recovery rule.",
)


# ---------------------------------------------------------------- formatting

def _dt(iso: str | None) -> datetime | None:
    return datetime.fromisoformat(iso) if iso else None


def _fmt_ts(iso: str | None) -> str:
    parsed = _dt(iso)
    if parsed is None:
        return "-"
    return parsed.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def _fmt_duration(seconds: float | None) -> str:
    if seconds is None:
        return "-"
    seconds = int(round(seconds))
    if seconds < 60:
        return f"{seconds}s"
    minutes, secs = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes}m {secs}s"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes}m {secs}s"


def _seconds_between(start: str | None, end: str | None) -> float | None:
    a, b = _dt(start), _dt(end)
    if a is None or b is None:
        return None
    return (b - a).total_seconds()


def _cell(value: Any) -> str:
    if value is None or value == "":
        return "-"
    return str(value).replace("|", "\\|").replace("\n", " ")


def _json_inline(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False)


def _table(headers: list[str], rows: list[list[Any]]) -> list[str]:
    lines = ["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
    for row in rows:
        lines.append("| " + " | ".join(_cell(c) for c in row) + " |")
    return lines


def _short(value: str | None) -> str:
    return value[:8] if value else "-"


# ---------------------------------------------------------------- extraction

def _is_diagnosis(log: dict) -> bool:
    return (
        log["agent_name"] == "diagnoser"
        and isinstance(log["response"], dict)
        and bool(log["response"].get("root_cause"))
    )


def _is_proposal(log: dict) -> bool:
    return (
        log["agent_name"] == "remediator"
        and isinstance(log["response"], dict)
        and bool(log["response"].get("action"))
    )


def _log_summary(log: dict) -> str:
    response = log["response"]
    if _is_diagnosis(log):
        confidence = response.get("confidence")
        conf = f" (confidence {confidence})" if confidence is not None else ""
        return f"Diagnoser concluded {response['root_cause']}{conf}"
    if _is_proposal(log):
        return f"Remediator proposed {response['action']} on {response.get('target', '?')}"
    if isinstance(response, dict) and response.get("error_code"):
        return f"{log['agent_name']} returned error {response['error_code']}"
    return f"{log['agent_name']} logged a response"


def _recovered(entry: dict) -> bool | None:
    health = entry.get("health_check_result")
    if isinstance(health, dict) and isinstance(health.get("recovered"), bool):
        return health["recovered"]
    return None


def _timeline(incident, agent_logs, approvals, recoveries, escalation) -> list[tuple[str, str]]:
    events: list[tuple[str, str]] = [(incident["created_at"], "Incident detected")]
    for log in agent_logs:
        events.append((log["timestamp"], _log_summary(log)))
    for a in approvals:
        label = f"{a['action']} on {a['target']} ({_short(a['approval_id'])})"
        events.append((a["requested_at"], f"Approval requested: {label}"))
        if a["decided_at"]:
            who = f" by {a['approver']}" if a["approver"] else ""
            events.append((a["decided_at"], f"Approval {a['status']}{who}: {label}"))
        if a["consumed_at"]:
            events.append((a["consumed_at"], f"Approval consumed by the Executor: {label}"))
    for r in recoveries:
        recovered = _recovered(r)
        verdict = {True: "recovered", False: "not recovered", None: "no health verdict"}[recovered]
        events.append(
            (r["recovery_timestamp"], f"Recovery action {r['executed_action']} on {r['target']}: {verdict}")
        )
    if escalation:
        events.append((escalation["created_at"], f"Escalated to a human: {escalation['reason']}"))
    if incident["resolved_at"]:
        events.append((incident["resolved_at"], f"Incident closed with status {incident['status']}"))
    events.sort(key=lambda e: _dt(e[0]))
    return events


# ---------------------------------------------------------------- report

def generate_incident_report(
    incident_id: str,
    workflow_data: dict | None = None,
    include_evaluation_notes: bool = False,
) -> dict:
    """Build the report for one incident.

    workflow_data (optional, from the Supervisor): final_status, retry_count,
    notes. Returns {"ok": True, "incident_id", "report": <Markdown>, "summary": {...}}
    or the shared error dict.
    """
    incident = get_incident(incident_id)
    if incident is None:
        return {
            "ok": False,
            "error_code": "INCIDENT_NOT_FOUND",
            "message": f"No incident {incident_id}.",
        }
    workflow_data = workflow_data if isinstance(workflow_data, dict) else {}

    agent_logs = list_agent_logs(incident["incident_id"])
    recoveries = list_recovery_logs(incident["incident_id"])
    escalation = get_escalation_details(incident["incident_id"])
    approvals = [
        d
        for d in (get_approval_details(r.approval_id) for r in list_approvals(incident["incident_id"]))
        if d
    ]

    diagnoses = [log for log in agent_logs if _is_diagnosis(log)]
    proposals = [log for log in agent_logs if _is_proposal(log)]
    other_logs = [log for log in agent_logs if not _is_diagnosis(log) and not _is_proposal(log)]

    approval_waits = [
        _seconds_between(a["requested_at"], a["decided_at"]) for a in approvals if a["decided_at"]
    ]
    total_approval_wait = sum(w for w in approval_waits if w is not None) if approval_waits else 0.0
    resolution_seconds = _seconds_between(incident["created_at"], incident["resolved_at"])
    confirmed = any(_recovered(r) is True for r in recoveries)

    if incident["status"] == "RESOLVED":
        outcome = (
            "Resolved. Recovery was confirmed by deterministic health checks."
            if confirmed
            else "Marked resolved, but no health-check confirmation was recorded."
        )
    elif incident["status"] == "ESCALATED":
        reason = escalation["reason"] if escalation else "reason not recorded"
        outcome = f"Escalated to a human ({reason})."
    else:
        outcome = f"Not finished yet (status {incident['status']})."

    lines: list[str] = [f"# Incident Report {incident['incident_id']}", ""]

    lines += ["## Summary", ""]
    lines += _table(
        ["Field", "Value"],
        [
            ["Service", incident["service"]],
            ["Alert type", incident["alert_type"]],
            ["Severity", incident["severity"]],
            ["Status", incident["status"]],
            ["Detected", _fmt_ts(incident["created_at"])],
            ["Closed", _fmt_ts(incident["resolved_at"])],
            ["Time to close", _fmt_duration(resolution_seconds)],
            ["Approval wait (total)", _fmt_duration(total_approval_wait) if approvals else "-"],
            ["Diagnosis attempts", len(diagnoses)],
            ["Recovery attempts", len(recoveries)],
            ["Approval requests", len(approvals)],
        ],
    )
    lines += ["", f"**Outcome:** {outcome}", ""]
    if workflow_data:
        extras = []
        if workflow_data.get("final_status"):
            extras.append(f"Supervisor final status: {workflow_data['final_status']}")
        if workflow_data.get("retry_count") is not None:
            extras.append(f"Retries: {workflow_data['retry_count']}")
        if workflow_data.get("notes"):
            extras.append(f"Notes: {workflow_data['notes']}")
        if extras:
            lines += [f"_{'; '.join(extras)}_", ""]

    lines += ["## Original alert", "", incident["description"], ""]
    measurements = (incident["alert"] or {}).get("observed_measurements") or {}
    lines.append(f"- Observed measurements: `{_json_inline(measurements)}`")
    lines.append(f"- Recent deployment: {_cell(incident['recent_deployment'])}")
    if incident["related_to_incident_id"]:
        lines.append(f"- Related to incident: {incident['related_to_incident_id']}")
    lines.append("")

    lines += ["## Diagnosis attempts", ""]
    if not diagnoses:
        lines += ["No diagnosis was recorded.", ""]
    for number, log in enumerate(diagnoses, start=1):
        r = log["response"]
        lines.append(f"### Attempt {number} ({_fmt_ts(log['timestamp'])})")
        lines.append(f"- Root cause: **{r['root_cause']}** (confidence {_cell(r.get('confidence'))})")
        evidence = r.get("evidence") or log.get("evidence") or []
        if evidence:
            lines.append("- Evidence:")
            lines += [f"  - {item}" for item in evidence]
        history = r.get("investigation_history") or []
        if history:
            lines.append(f"- Investigation: {', '.join(history)}")
        lines.append("")

    lines += ["## Remediation proposals", ""]
    if not proposals:
        lines += ["No remediation proposal was recorded.", ""]
    else:
        lines += _table(
            ["Time", "Action", "Target", "Advisory risk", "Reason"],
            [
                [
                    _fmt_ts(p["timestamp"]),
                    p["response"]["action"],
                    p["response"].get("target"),
                    p["response"].get("advisory_risk"),
                    p["response"].get("reason"),
                ]
                for p in proposals
            ],
        )
        lines += ["", "Advisory risk is the agent's estimate only. The fixed policy risk is shown below.", ""]

    lines += ["## Approvals", ""]
    if not approvals:
        lines += ["No approval was requested.", ""]
    else:
        lines += _table(
            ["ID", "Action", "Target", "Parameters", "Policy risk", "Status", "Approver", "Wait", "Consumed", "Reason"],
            [
                [
                    _short(a["approval_id"]),
                    a["action"],
                    a["target"],
                    _json_inline(a["parameters"]),
                    a["risk"],
                    a["status"],
                    a["approver"],
                    _fmt_duration(_seconds_between(a["requested_at"], a["decided_at"])) if a["decided_at"] else "-",
                    "yes" if a["consumed_at"] else "no",
                    a.get("decision_reason"),
                ]
                for a in approvals
            ],
        )
        lines += ["", "Policy risk comes from the fixed policy table, never from the agents.", ""]

    lines += ["## Recovery actions and health checks", ""]
    if not recoveries:
        lines += ["No recovery action was executed.", ""]
    else:
        rows = []
        for r in recoveries:
            result = r.get("execution_result") or {}
            health = r.get("health_check_result") or {}
            recovered = _recovered(r)
            rows.append(
                [
                    _fmt_ts(r["recovery_timestamp"]),
                    r["executed_action"],
                    r["target"],
                    {True: "yes", False: "no"}.get(result.get("success"), "-"),
                    {True: "healthy", False: "unhealthy"}.get(health.get("healthy"), "-"),
                    {True: "yes", False: "no", None: "-"}[recovered],
                ]
            )
        lines += _table(["Time", "Action", "Target", "Executed OK", "Health", "Recovered"], rows)
        lines += ["", "Recovery is declared only from deterministic health checks, never by an AI agent.", ""]

    if escalation:
        lines += ["## Escalation", "", f"- Reason: **{escalation['reason']}**", f"- Raised: {_fmt_ts(escalation['created_at'])}"]
        for label, key in (
            ("Diagnosis attempts", "diagnosis_attempts"),
            ("Actions proposed", "actions_proposed"),
            ("Actions attempted", "actions_attempted"),
            ("Execution outcomes", "execution_outcomes"),
            ("Last known health state", "last_health_state"),
        ):
            if escalation.get(key):
                lines.append(f"- {label}: `{_json_inline(escalation[key])}`")
        if escalation.get("recommended_investigation"):
            lines.append(f"- Recommended human investigation: {escalation['recommended_investigation']}")
        lines.append("")

    if other_logs:
        lines += ["## Other agent activity", ""]
        lines += [f"- {_fmt_ts(log['timestamp'])}: {_log_summary(log)}" for log in other_logs]
        lines.append("")

    lines += ["## Timeline", ""]
    for when, text in _timeline(incident, agent_logs, approvals, recoveries, escalation):
        lines.append(f"- {_fmt_ts(when)} {text}")
    lines.append("")

    if include_evaluation_notes:
        lines += ["## Evaluation notes", ""]
        lines += [f"- {note}" for note in EVALUATION_NOTES]
        lines.append("")

    summary = {
        "incident_id": incident["incident_id"],
        "service": incident["service"],
        "status": incident["status"],
        "diagnosis_attempts": len(diagnoses),
        "final_root_cause": diagnoses[-1]["response"]["root_cause"] if diagnoses else None,
        "proposals": len(proposals),
        "approval_requests": len(approvals),
        "approval_wait_seconds": total_approval_wait if approvals else None,
        "recovery_attempts": len(recoveries),
        "recovery_confirmed": confirmed,
        "escalated": escalation is not None,
        "resolution_seconds": resolution_seconds,
    }
    return {
        "ok": True,
        "incident_id": incident["incident_id"],
        "report": "\n".join(lines).rstrip() + "\n",
        "summary": summary,
    }
