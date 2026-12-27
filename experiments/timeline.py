"""Turns what happened during one experiment run into results.csv rows (Member 3).

Pure functions: no Docker, no clock, no files. Everything here follows the document's rules:
  * timestamps are ISO-8601 UTC, durations are seconds computed FROM those timestamps
  * unavailable / not applicable values are None (written as the literal text null)
  * one row per incident, one run_id per run, the same scenario_ids list on every row of a run
  * approval_wait_time is per incident: the sum of the waiting time of that incident's approval requests
  * recovery_success is true only when recovery was confirmed (see runner.py for how)
  * root_cause_actual is NOT set here - the Chaos Injector writes it after the run (restricted)
"""
from __future__ import annotations

from dataclasses import dataclass, field

from experiments.experiment_logger import seconds_between


@dataclass
class Approval:
    approval_id: str | None
    requested_at: str | None
    decided_at: str | None
    status: str | None = None


@dataclass
class Facts:
    """Everything known about ONE incident at the end of a run."""
    incident_id: str | None
    target: str | None
    alert_type: str | None
    detection_timestamp: str | None
    diagnosis_completed_timestamp: str | None = None
    root_cause_predicted: str | None = None
    action_proposed: str | None = None
    action_executed: str | None = None
    approvals: list[Approval] = field(default_factory=list)
    escalation_timestamp: str | None = None
    escalated: bool = False
    recovery_confirmed_timestamp: str | None = None
    retry_count: int | None = None
    tool_call_count: int | None = None
    notes: list[str] = field(default_factory=list)


@dataclass
class RunInfo:
    run_id: str
    scenario_ids: list[str]
    approach: str
    injection_timestamp: str | None
    ended_at: str | None          # when the harness stopped watching; ends any still-open approval wait


def approval_wait_seconds(approvals: list[Approval], ended_at: str | None) -> tuple[float, list[str]]:
    """Sum of (decided_at - requested_at) over the incident's approval requests.

    A request nobody decided before the run ended counts until the run ended (and says so).
    """
    total, notes = 0.0, []
    for a in approvals:
        if a.requested_at is None:
            notes.append("an approval request has no requested_at and was not counted")
            continue
        end = a.decided_at or ended_at
        if a.decided_at is None:
            notes.append("an approval request was still undecided when the run ended")
        waited = seconds_between(a.requested_at, end) if end else None
        if waited is None:
            continue
        if waited < 0:
            notes.append("an approval decision is earlier than its request; counted as 0")
            waited = 0.0
        total += waited
    return round(total, 3), notes


def _status_summary(approvals: list[Approval]) -> tuple[str | None, list[str]]:
    """approval_status = the result of the LATEST request; earlier ones are listed in notes."""
    if not approvals:
        return None, []
    ordered = sorted(approvals, key=lambda a: a.requested_at or "")
    latest = ordered[-1].status
    if len(ordered) > 1:
        return latest, [f"{len(ordered)} approval requests: " + ", ".join(str(a.status) for a in ordered)]
    return latest, []


def build_row(run: RunInfo, facts: Facts, extra_notes: list[str] | None = None) -> dict:
    wait, wait_notes = approval_wait_seconds(facts.approvals, run.ended_at)
    status, status_notes = _status_summary(facts.approvals)
    recovered = facts.recovery_confirmed_timestamp is not None
    notes = [*facts.notes, *wait_notes, *status_notes, *(extra_notes or [])]
    return {
        "run_id": run.run_id,
        "scenario_ids": list(run.scenario_ids),
        "approach": run.approach,
        "incident_ids": [facts.incident_id] if facts.incident_id else None,
        "injection_timestamp": run.injection_timestamp,
        "detection_timestamp": facts.detection_timestamp,
        "diagnosis_completed_timestamp": facts.diagnosis_completed_timestamp,
        "escalation_timestamp": facts.escalation_timestamp,
        "recovery_confirmed_timestamp": facts.recovery_confirmed_timestamp,
        "approval_wait_time": wait,
        "alert_type": facts.alert_type,
        "root_cause_predicted": facts.root_cause_predicted,
        "root_cause_actual": None,                       # restricted: written later by the Chaos Injector
        "action_proposed": facts.action_proposed,
        "action_executed": facts.action_executed,
        "target": facts.target,
        "approval_status": status,
        "recovery_success": recovered,
        "escalated": bool(facts.escalated or facts.escalation_timestamp),
        "retry_count": facts.retry_count,
        "tool_call_count": facts.tool_call_count,
        "notes": "; ".join(dict.fromkeys(notes)) or None,
    }       # the four duration fields are filled by ExperimentLogger.append_row from the timestamps


def build_undetected_row(run: RunInfo, target: str, note: str) -> dict:
    """A scenario that produced no incident at all is still data: keep it (failed runs stay in the data)."""
    facts = Facts(incident_id=None, target=target, alert_type=None, detection_timestamp=None,
                  notes=[note])
    row = build_row(run, facts)
    row["approval_wait_time"] = None
    return row
