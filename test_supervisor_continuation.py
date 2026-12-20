from datetime import datetime, timezone
from uuid import uuid4

from contracts.enums import (
    AlertType,
    ApprovalDecision,
    IncidentStatus,
    RecoveryAction,
    ServiceName,
)
from contracts.schemas import Alert, RemediationProposal
from supervisor.approval_service import approval_service
from supervisor.continuation import continue_after_approval
from supervisor.graph import build_supervisor_graph
from supervisor.state import create_initial_state


def make_pending_state():
    incident_id = uuid4()

    alert = Alert(
        incident_id=incident_id,
        service=ServiceName.POSTGRES,
        alert_type=AlertType.SERVICE_DOWN,
        severity="high",
        description="Test database failure.",
        observed_measurements={},
        timestamp=datetime.now(timezone.utc),
    )

    state = create_initial_state(alert)

    state["proposal"] = RemediationProposal(
        incident_id=incident_id,
        action=RecoveryAction.RESTART_CONTAINER,
        target=ServiceName.POSTGRES,
        reason="Testing Supervisor continuation.",
        advisory_risk="high",
        expected_side_effects=[],
    )

    return build_supervisor_graph().invoke(state)


# Test 1: Pending approval
state = make_pending_state()
state = continue_after_approval(state)
assert state["status"] == IncidentStatus.PENDING_APPROVAL
print("Pending continuation test passed!")


# Test 2: Approved request
state = make_pending_state()
approval_service.decide(
    state["approval"].approval_id,
    ApprovalDecision.APPROVED,
    "test-admin",
)
state = continue_after_approval(state)
assert state["status"] == IncidentStatus.RECOVERING
assert state["approval"].status == ApprovalDecision.APPROVED
print("Approved continuation test passed!")


# Test 3: Rejected request
state = make_pending_state()
approval_service.decide(
    state["approval"].approval_id,
    ApprovalDecision.REJECTED,
    "test-admin",
)
state = continue_after_approval(state)
assert state["status"] == IncidentStatus.ESCALATED
print("Rejected continuation test passed!")


# Test 4: Missing approval
state = make_pending_state()
state["approval"] = None
state = continue_after_approval(state)
assert state["status"] == IncidentStatus.FAILED
print("Missing approval continuation test passed!")

print("\nAll Supervisor continuation tests passed!")