
from uuid import uuid4
from datetime import datetime, timezone

from contracts.enums import (
    AlertType,
    IncidentStatus,
    RecoveryAction,
    ServiceName,
)
from contracts.schemas import Alert, RemediationProposal
from supervisor.state import create_initial_state
from supervisor.nodes import check_policy


def make_alert():
    return Alert(
        incident_id=uuid4(),
        service=ServiceName.PAYMENT_WORKER,
        alert_type=AlertType.SERVICE_DOWN,
        severity="high",
        description="Payment worker is down.",
        observed_measurements={},
        timestamp=datetime.now(timezone.utc),
    )


def make_proposal(incident_id, action, target):
    return RemediationProposal(
        incident_id=incident_id,
        action=action,
        target=target,
        reason="Testing policy.",
        advisory_risk="low",
        expected_side_effects=[],
    )


# Test 1: Low-risk action is allowed without approval.
alert = make_alert()
state = create_initial_state(alert)
state["proposal"] = make_proposal(
    alert.incident_id,
    RecoveryAction.RESTART_CONTAINER,
    ServiceName.PAYMENT_WORKER,
)
result = check_policy(state)

assert result["status"] == IncidentStatus.RECOVERING


# Test 2: High-risk action requires human approval.
state["proposal"] = make_proposal(
    alert.incident_id,
    RecoveryAction.RESTART_CONTAINER,
    ServiceName.POSTGRES,
)
result = check_policy(state)

assert result["status"] == IncidentStatus.PENDING_APPROVAL


# Test 3: Unsupported action-target combination is rejected.
state["proposal"] = make_proposal(
    alert.incident_id,
    RecoveryAction.ROLLBACK_DEPLOYMENT,
    ServiceName.REDIS,
)
result = check_policy(state)

assert result["status"] == IncidentStatus.FAILED


# Test 4: Proposal with a different incident ID is rejected.
state["proposal"] = make_proposal(
    uuid4(),
    RecoveryAction.RESTART_CONTAINER,
    ServiceName.PAYMENT_WORKER,
)
result = check_policy(state)

assert result["status"] == IncidentStatus.FAILED
assert any(
    "incident ID does not match" in error
    for error in result["errors"]
)

print("All policy node tests passed!")
