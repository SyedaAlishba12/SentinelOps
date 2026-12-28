"""End-to-end SentinelOps incident workflow.

The database is authoritative for approval decisions. The Executor alone
consumes an approved action. Recovery is verified independently.
"""

from __future__ import annotations

import os
import time
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4
from monitor.monitoring import run_health_check

from contracts.enums import (
    ApprovalDecision,
    IncidentStatus,
    RootCause,
)
from contracts.policy import get_action_policy
from contracts.schemas import (
    Alert,
    ApprovalRecord,
    Diagnosis,
    ExecutorResult,
    RecoveryVerification,
    RemediationProposal,
)


def _plain(value: Any) -> Any:
    """Convert Pydantic models and enums into database/API-friendly values."""
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    if hasattr(value, "value"):
        return value.value
    return value


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_datetime(value: Any) -> datetime:
    if isinstance(value, datetime):
        result = value
    elif isinstance(value, str):
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    else:
        result = _utc_now()

    if result.tzinfo is None:
        result = result.replace(tzinfo=timezone.utc)

    return result.astimezone(timezone.utc)


def _set_status(incident_id: str, status: IncidentStatus) -> None:
    """Persist a status update without hiding the primary workflow result."""
    from sentinel_database import update_incident_status

    result = update_incident_status(incident_id, status.value)
    if isinstance(result, dict) and result.get("ok") is False:
        raise RuntimeError(
            f"Could not update incident status: {result.get('error_code', 'DB_ERROR')}"
        )


def _failure(
    incident_id: str,
    status: IncidentStatus,
    message: str,
    error_code: str = "WORKFLOW_FAILED",
) -> dict:
    try:
        _set_status(incident_id, status)
    except Exception:
        pass

    return {
        "ok": False,
        "incident_id": incident_id,
        "status": status.value,
        "error_code": error_code,
        "message": message,
    }


def _wait_for_approval(
    approval_id: str,
    timeout_seconds: float,
    poll_seconds: float,
) -> ApprovalRecord | None:
    """Wait for an API decision recorded in the shared database."""
    from sentinel_database import get_approval, timeout_approval_if_pending

    deadline = time.monotonic() + timeout_seconds

    while time.monotonic() < deadline:
        record = get_approval(approval_id)

        if record is not None:
            status = _plain(record.status)

            if status != ApprovalDecision.PENDING.value:
                return record

        time.sleep(poll_seconds)

    # Atomic database operation: it cannot overwrite a decision already made.
    timeout_approval_if_pending(approval_id)

    # Read once more in case a human decision won the race with the timeout.
    return get_approval(approval_id)


def _wait_until_healthy(service: str) -> dict:
    """Re-check until healthy: a container needs a few seconds after a restart."""
    deadline = time.monotonic() + float(os.getenv("RECOVERY_VERIFY_SECONDS", "30"))
    while True:
        health = run_health_check(service)
        if health.get("healthy") or time.monotonic() >= deadline:
            return health
        time.sleep(2.0)


def _check_approval_matches(
    approval: ApprovalRecord,
    proposal: RemediationProposal,
) -> bool:
    return (
        str(approval.incident_id) == str(proposal.incident_id)
        and _plain(approval.action) == _plain(proposal.action)
        and _plain(approval.target) == _plain(proposal.target)
        and dict(approval.parameters) == dict(proposal.parameters)
    )


def run_incident_workflow(alert: Alert | dict, approach: str = "agentic") -> dict:
    """Run one complete agentic SentinelOps incident workflow.

    This is the entry point used by experiments.approaches.WorkflowAdapter.
    It accepts one Alert or its JSON-compatible dictionary representation.
    """
    from agents.diagnoser import diagnose_incident
    from agents.remediator import propose_fix
    from executor.executor import execute_fix
    from sentinel_database import (
        save_approval,
        save_incident,
        save_recovery_log,
    )

    # 1. Validate and normalize the alert.
    try:
        alert_model = alert if isinstance(alert, Alert) else Alert.model_validate(alert)
        alert_data = alert_model.model_dump(mode="json")
        incident_id = str(alert_model.incident_id)
    except Exception as exc:
        return {
            "ok": False,
            "status": IncidentStatus.FAILED.value,
            "error_code": "INVALID_ALERT",
            "message": f"Alert validation failed: {type(exc).__name__}",
        }

    # 2. Save the incident first because approval records have an incident FK.
    try:
        saved = save_incident(alert_data)
        if isinstance(saved, dict) and saved.get("ok") is False:
            return _failure(
                incident_id,
                IncidentStatus.FAILED,
                "The incident could not be saved.",
                saved.get("error_code", "INCIDENT_SAVE_FAILED"),
            )
    except Exception as exc:
        return _failure(
            incident_id,
            IncidentStatus.FAILED,
            f"Incident storage failed: {type(exc).__name__}",
            "INCIDENT_SAVE_FAILED",
        )

    diagnosis = None

    if approach == "agentic":
        # 3. Diagnose the incident.
        try:
            _set_status(incident_id, IncidentStatus.INVESTIGATING)
            diagnosis_result = diagnose_incident(alert_data)

            if not isinstance(diagnosis_result, dict) or not diagnosis_result.get("ok"):
                code = (
                    diagnosis_result.get("error_code", "DIAGNOSIS_FAILED")
                    if isinstance(diagnosis_result, dict)
                    else "DIAGNOSIS_FAILED"
                )
                return _failure(
                    incident_id,
                    IncidentStatus.FAILED,
                    "The Diagnoser could not produce a valid diagnosis.",
                    code,
                )

            diagnosis = Diagnosis.model_validate(diagnosis_result["diagnosis"])
        except Exception as exc:
            return _failure(
                incident_id,
                IncidentStatus.FAILED,
                f"Diagnosis failed: {type(exc).__name__}",
                "DIAGNOSIS_FAILED",
            )
        # Ensure the diagnosis belongs to the current incident.
        if str(diagnosis.incident_id) != incident_id:
            return _failure(
                incident_id,
                IncidentStatus.FAILED,
                "The diagnosis incident ID does not match the alert.",
                "DIAGNOSIS_ID_MISMATCH",
            )

        # Unknown causes must not be sent to the Remediator.
        if _plain(diagnosis.root_cause) == RootCause.UNKNOWN.value:
            return _failure(
                incident_id,
                IncidentStatus.ESCALATED,
                "The root cause is unknown. Automatic remediation was stopped.",
                "UNKNOWN_ROOT_CAUSE",
            )

        # 4. Ask the Remediator for a proposal.
        try:
            proposal_result = propose_fix(
                diagnosis.model_dump(mode="json"),
                alert=alert_data,
            )

            if not isinstance(proposal_result, dict) or not proposal_result.get("ok"):
                code = (
                    proposal_result.get("error_code", "REMEDIATION_PROPOSAL_FAILED")
                    if isinstance(proposal_result, dict)
                    else "REMEDIATION_PROPOSAL_FAILED"
                )
                # No safe action is a controlled escalation, not a
                # technical workflow failure.
                if code == "NO_SAFE_ALTERNATIVE":
                    return _failure(
                        incident_id,
                        IncidentStatus.ESCALATED,
                        proposal_result.get(
                            "message",
                            "No safe recovery action is available. "
                            "Manual review is required.",
                        ),
                        code,
                    )

                return _failure(
                    incident_id,
                    IncidentStatus.FAILED,
                    "The Remediator could not produce a valid proposal.",
                    code,
                )

            proposal = RemediationProposal.model_validate(proposal_result["proposal"])
        except Exception as exc:
            return _failure(
                incident_id,
                IncidentStatus.FAILED,
                f"Remediation proposal failed: {type(exc).__name__}",
                "REMEDIATION_PROPOSAL_FAILED",
            )

    elif approach == "baseline":
        from baseline.rules import propose_remediation

        try:
            proposal = propose_remediation(alert_model)

            if proposal is None:
                return _failure(
                    incident_id,
                    IncidentStatus.ESCALATED,
                    "No baseline rule matched. Manual review is required.",
                    "NO_BASELINE_RULE",
                )

        except Exception as exc:
            return _failure(
                incident_id,
                IncidentStatus.FAILED,
                f"Baseline proposal failed: {type(exc).__name__}",
                "BASELINE_PROPOSAL_FAILED",
            )

    else:
        return _failure(
            incident_id,
            IncidentStatus.FAILED,
            "Approach must be agentic or baseline.",
            "INVALID_APPROACH",
        )

    # 5. Enforce the fixed policy independently of the agent's advisory risk.
    if str(proposal.incident_id) != incident_id:
        return _failure(
            incident_id,
            IncidentStatus.FAILED,
            "The proposal incident ID does not match the alert.",
            "INCIDENT_ID_MISMATCH",
        )

    policy = get_action_policy(proposal.action, proposal.target)
    if policy is None:
        return _failure(
            incident_id,
            IncidentStatus.ESCALATED,
            "The proposed action is not allowed by the fixed recovery policy.",
            "ACTION_NOT_ALLOWED",
        )

    risk = policy.get("risk")
    if risk not in ("low", "high"):
        return _failure(
            incident_id,
            IncidentStatus.FAILED,
            "The fixed policy returned an invalid risk classification.",
            "INVALID_POLICY_RESULT",
        )

    approval_id: str | None = None

    # 6. Start the persistent approval graph for high-risk actions.
    if risk == "high":
        from supervisor.approval_graph import (
            start_approval_graph,
            resume_approval_graph,
        )
        from supervisor.state import create_initial_state

        try:
            state = create_initial_state(alert_model)
            state["diagnosis"] = diagnosis
            state["proposal"] = proposal

            paused = start_approval_graph(state)
            approval = paused.get("approval")

            if (
                "__interrupt__" not in paused
                or paused.get("status") != IncidentStatus.PENDING_APPROVAL
                or approval is None
            ):
                return _failure(
                    incident_id,
                    IncidentStatus.FAILED,
                    "The persistent approval graph could not pause.",
                    "APPROVAL_GRAPH_FAILED",
                )

            approval_id = str(approval.approval_id)
            _set_status(incident_id, IncidentStatus.PENDING_APPROVAL)

        except Exception as exc:
            return _failure(
                incident_id,
                IncidentStatus.FAILED,
                f"Approval graph failed: {type(exc).__name__}",
                "APPROVAL_GRAPH_FAILED",
            )

        # 7. Wait for a database decision, then resume the graph.
        try:
            timeout_seconds = max(
                1.0, float(os.getenv("APPROVAL_TIMEOUT_SECONDS", "300"))
            )
            poll_seconds = max(
                0.2, float(os.getenv("APPROVAL_POLL_SECONDS", "1"))
            )

            decided_approval = _wait_for_approval(
                approval_id,
                timeout_seconds,
                poll_seconds,
            )

            if decided_approval is None:
                return _failure(
                    incident_id,
                    IncidentStatus.ESCALATED,
                    "The approval could not be retrieved after waiting.",
                    "APPROVAL_UNAVAILABLE",
                )

            if not _check_approval_matches(decided_approval, proposal):
                return _failure(
                    incident_id,
                    IncidentStatus.FAILED,
                    "The approval does not match the proposed action.",
                    "APPROVAL_MISMATCH",
                )

            decision = _plain(decided_approval.status)

            if decision == ApprovalDecision.PENDING.value:
                return _failure(
                    incident_id,
                    IncidentStatus.ESCALATED,
                    "The approval is still pending.",
                    "APPROVAL_NOT_GRANTED",
                )

            resumed = resume_approval_graph(incident_id)

            if decision == ApprovalDecision.REJECTED.value:
                return _failure(
                    incident_id,
                    IncidentStatus.ESCALATED,
                    "The proposed action was rejected by the approver.",
                    "APPROVAL_REJECTED",
                )

            if decision == ApprovalDecision.TIMED_OUT.value:
                return _failure(
                    incident_id,
                    IncidentStatus.ESCALATED,
                    "The approval request timed out.",
                    "APPROVAL_TIMED_OUT",
                )

            if (
                decision != ApprovalDecision.APPROVED.value
                or resumed.get("status") != IncidentStatus.RECOVERING
                or resumed.get("approval") is None
                or resumed["approval"].status != ApprovalDecision.APPROVED
                or not _check_approval_matches(
                    resumed["approval"], proposal
                )
            ):
                return _failure(
                    incident_id,
                    IncidentStatus.ESCALATED,
                    "The approval graph did not authorize recovery.",
                    "APPROVAL_NOT_GRANTED",
                )

        except Exception as exc:
            return _failure(
                incident_id,
                IncidentStatus.FAILED,
                f"Approval verification failed: {type(exc).__name__}",
                "APPROVAL_VERIFICATION_FAILED",
            )

    # 8. Execute. The Executor, not the Supervisor, consumes the approval.
    try:
        _set_status(incident_id, IncidentStatus.RECOVERING)

        execution = execute_fix(
            incident_id=incident_id,
            action=_plain(proposal.action),
            target=_plain(proposal.target),
            parameters=dict(proposal.parameters),
            approval_id=approval_id,
        )

        if not isinstance(execution, dict):
            return _failure(
                incident_id,
                IncidentStatus.FAILED,
                "The Executor returned an invalid result.",
                "INVALID_EXECUTOR_RESULT",
            )

        if execution.get("ok") is False:
            return _failure(
                incident_id,
                IncidentStatus.FAILED,
                execution.get("message", "The Executor refused the action."),
                execution.get("error_code", "EXECUTION_REFUSED"),
            )

        executor_result = ExecutorResult.model_validate(execution)

    except Exception as exc:
        return _failure(
            incident_id,
            IncidentStatus.FAILED,
            f"Execution failed: {type(exc).__name__}",
            "EXECUTION_FAILED",
        )

    # 9. Verify the target service independently, even if the action ran.
    try:
        health = _wait_until_healthy(_plain(proposal.target))
        healthy = bool(health.get("healthy", False))

        verification = RecoveryVerification(
            incident_id=proposal.incident_id,
            service=proposal.target,
            healthy=healthy,
            recovered=healthy,
            verified_at=_parse_datetime(health.get("checked_at")),
        )
    except Exception as exc:
        return _failure(
            incident_id,
            IncidentStatus.FAILED,
            f"Recovery verification failed: {type(exc).__name__}",
            "HEALTH_CHECK_FAILED",
        )
        # Persist execution and independent health-check results.
    try:
        log_result = save_recovery_log(
            incident_id=incident_id,
            executed_action=_plain(proposal.action),
            target=_plain(proposal.target),
            parameters=dict(proposal.parameters),
            execution_result=executor_result.model_dump(mode="json"),
            health_check_result=verification.model_dump(mode="json"),
            recovery_timestamp=verification.verified_at,
        )

        if not isinstance(log_result, dict) or not log_result.get("ok"):
            return _failure(
                incident_id,
                IncidentStatus.FAILED,
                "Recovery results could not be saved.",
                "RECOVERY_LOG_SAVE_FAILED",
            )

    except Exception as exc:
        return _failure(
            incident_id,
            IncidentStatus.FAILED,
            f"Recovery logging failed: {type(exc).__name__}",
            "RECOVERY_LOG_SAVE_FAILED",
        )

    # 10. An executed action is not automatically a successful recovery.
    final_status = (
        IncidentStatus.RESOLVED
        if executor_result.success and verification.healthy
        else IncidentStatus.FAILED
    )

    try:
        _set_status(incident_id, final_status)
    except Exception as exc:
        return {
            "ok": False,
            "incident_id": incident_id,
            "status": final_status.value,
            "error_code": "STATUS_PERSISTENCE_FAILED",
            "message": f"Recovery was checked, but final status could not be saved: {type(exc).__name__}",
            "executor_result": executor_result.model_dump(mode="json"),
            "verification": verification.model_dump(mode="json"),
        }

    return {
        "ok": final_status == IncidentStatus.RESOLVED,
        "incident_id": incident_id,
        "status": final_status.value,
        "diagnosis": diagnosis.model_dump(mode="json") if diagnosis else None,
        "proposal": proposal.model_dump(mode="json"),
        "approval_id": approval_id,
        "executor_result": executor_result.model_dump(mode="json"),
        "verification": verification.model_dump(mode="json"),
    }

def run_baseline_workflow(alert: Alert | dict) -> dict:
    """Experiment entry point for the rule-based baseline."""
    return run_incident_workflow(alert, approach="baseline")
