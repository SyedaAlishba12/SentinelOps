
from uuid import uuid4
from datetime import datetime, timezone

from contracts.enums import (
    AlertType,
    ApprovalDecision,
    IncidentStatus,
    RecoveryAction,
    ServiceName,
)
from contracts.schemas import Alert, RemediationProposal
from supervisor.state import create_initial_state
from supervisor.nodes import request_approval


alert = Alert(
    incident_id=uuid4(),
    service=ServiceName.POSTGRES,
    alert_type=AlertType.SERVICE_DOWN,
    severity="high",
    description="PostgreSQL is unavailable.",
    observed_measurements={},
    timestamp=datetime.now(timezone.utc),
)

state = create_initial_state(alert)

# Test 1: PostgreSQL restart requires approval.
state["proposal"] = RemediationProposal(
    incident_id=alert.incident_id,
    action=RecoveryAction.RESTART_CONTAINER,
    target=ServiceName.POSTGRES,
    reason="PostgreSQL service is unavailable.",
    advisory_risk="high",
    expected_side_effects=["Temporary database downtime."],
)

result = request_approval(state)

assert result["status"] == IncidentStatus.PENDING_APPROVAL

approval = result["approval"]

assert approval.incident_id == alert.incident_id
assert approval.action == RecoveryAction.RESTART_CONTAINER
assert approval.target == ServiceName.POSTGRES
assert approval.risk == "high"
assert approval.status == ApprovalDecision.PENDING
assert approval.approval_id is not None

# Test 2: Low-risk action must not create an approval request.
state["proposal"] = RemediationProposal(
    incident_id=alert.incident_id,
    action=RecoveryAction.RESTART_CONTAINER,
    target=ServiceName.PAYMENT_WORKER,
    reason="Testing low-risk action.",
    advisory_risk="low",
    expected_side_effects=[],
)

result = request_approval(state)

assert result["status"] == IncidentStatus.FAILED
assert "approval" not in result

print("All approval request tests passed!")
