
from uuid import uuid4
from datetime import datetime, timezone

from contracts.enums import (
    AlertType,
    ApprovalDecision,
    IncidentStatus,
    RecoveryAction,
    ServiceName,
)
from contracts.schemas import Alert, ApprovalRecord, RemediationProposal
from supervisor.state import create_initial_state
from supervisor.nodes import handle_approval_decision


# Create a test incident.
alert = Alert(
    incident_id=uuid4(),
    service=ServiceName.POSTGRES,
    alert_type=AlertType.SERVICE_DOWN,
    severity="high",
    description="PostgreSQL is unavailable.",
    observed_measurements={},
    timestamp=datetime.now(timezone.utc),
)

proposal = RemediationProposal(
    incident_id=alert.incident_id,
    action=RecoveryAction.RESTART_CONTAINER,
    target=ServiceName.POSTGRES,
    parameters={},
    reason="PostgreSQL service is unavailable.",
    advisory_risk="high",
    expected_side_effects=["Temporary database downtime."],
)


def make_approval(decision):
    return ApprovalRecord(
        approval_id=uuid4(),
        incident_id=alert.incident_id,
        action=proposal.action,
        target=proposal.target,
        parameters=proposal.parameters,
        risk="high",
        status=decision,
        requested_at=datetime.now(timezone.utc),
    )


def make_state(decision):
    state = create_initial_state(alert)
    state["proposal"] = proposal
    state["approval"] = make_approval(decision)
    return state


# Test 1: Approved action can proceed towards execution.
result = handle_approval_decision(
    make_state(ApprovalDecision.APPROVED)
)
assert result["status"] == IncidentStatus.RECOVERING


# Test 2: Rejected action must not execute.
result = handle_approval_decision(
    make_state(ApprovalDecision.REJECTED)
)
assert result["status"] == IncidentStatus.ESCALATED


# Test 3: Timed-out approval must not execute.
result = handle_approval_decision(
    make_state(ApprovalDecision.TIMED_OUT)
)
assert result["status"] == IncidentStatus.ESCALATED


# Test 4: Pending approval must continue waiting.
result = handle_approval_decision(
    make_state(ApprovalDecision.PENDING)
)
assert result["status"] == IncidentStatus.PENDING_APPROVAL


# Test 5: Approval for a different target must be rejected.
state = make_state(ApprovalDecision.APPROVED)

state["approval"] = ApprovalRecord(
    approval_id=uuid4(),
    incident_id=alert.incident_id,
    action=RecoveryAction.RESTART_CONTAINER,
    target=ServiceName.REDIS,
    parameters={},
    risk="high",
    status=ApprovalDecision.APPROVED,
    requested_at=datetime.now(timezone.utc),
)

result = handle_approval_decision(state)

assert result["status"] == IncidentStatus.FAILED
assert any(
    "does not match" in error
    for error in result["errors"]
)

print("All approval decision tests passed!")
