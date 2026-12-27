from datetime import datetime, timezone
from uuid import uuid4

from contracts.enums import (
    AlertType,
    ApprovalDecision,
    IncidentStatus,
    RecoveryAction,
    ServiceName,
)
from contracts.schemas import (
    Alert,
    ApprovalRecord,
    RemediationProposal,
)
from supervisor.nodes import handle_approval_decision
from supervisor.state import create_initial_state


def make_state(decision):
    incident_id = uuid4()

    alert = Alert(
        incident_id=incident_id,
        service=ServiceName.POSTGRES,
        alert_type=AlertType.SERVICE_DOWN,
        severity="high",
        description="Test database service failure.",
        observed_measurements={},
        timestamp=datetime.now(timezone.utc),
    )

    state = create_initial_state(alert)

    state["proposal"] = RemediationProposal(
        incident_id=incident_id,
        action=RecoveryAction.RESTART_CONTAINER,
        target=ServiceName.POSTGRES,
        parameters={},
        reason="Testing approval continuation.",
        advisory_risk="high",
        expected_side_effects=[],
    )

    state["approval"] = ApprovalRecord(
        approval_id=uuid4(),
        incident_id=incident_id,
        action=RecoveryAction.RESTART_CONTAINER,
        target=ServiceName.POSTGRES,
        parameters={},
        risk="high",
        status=decision,
        requested_at=datetime.now(timezone.utc),
    )

    return state


# Test 1: Approved
state = make_state(ApprovalDecision.APPROVED)
result = handle_approval_decision(state)
assert result["status"] == IncidentStatus.RECOVERING
print("Approved decision test passed!")


# Test 2: Rejected
state = make_state(ApprovalDecision.REJECTED)
result = handle_approval_decision(state)
assert result["status"] == IncidentStatus.ESCALATED
print("Rejected decision test passed!")


# Test 3: Timed out
state = make_state(ApprovalDecision.TIMED_OUT)
result = handle_approval_decision(state)
assert result["status"] == IncidentStatus.ESCALATED
print("Timed-out decision test passed!")


# Test 4: Still pending
state = make_state(ApprovalDecision.PENDING)
result = handle_approval_decision(state)
assert result["status"] == IncidentStatus.PENDING_APPROVAL
print("Pending decision test passed!")


# Test 5: Approval belongs to another incident
state = make_state(ApprovalDecision.APPROVED)
state["approval"].incident_id = uuid4()

result = handle_approval_decision(state)
assert result["status"] == IncidentStatus.FAILED
print("Incident mismatch test passed!")


# Test 6: Missing approval
state = make_state(ApprovalDecision.APPROVED)
state["approval"] = None

result = handle_approval_decision(state)
assert result["status"] == IncidentStatus.FAILED
print("Missing approval test passed!")

print("\nAll approval continuation tests passed!")