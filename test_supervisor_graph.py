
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
from supervisor.graph import build_supervisor_graph


def make_alert():
    return Alert(
        incident_id=uuid4(),
        service=ServiceName.PAYMENT_WORKER,
        alert_type=AlertType.SERVICE_DOWN,
        severity="high",
        description="Test service failure.",
        observed_measurements={},
        timestamp=datetime.now(timezone.utc),
    )


def make_proposal(alert, action, target):
    return RemediationProposal(
        incident_id=alert.incident_id,
        action=action,
        target=target,
        reason="Testing Supervisor graph.",
        advisory_risk="high",
        expected_side_effects=[],
    )


# Compile the workflow.
graph = build_supervisor_graph()


# Test 1: Low-risk action follows the execution path.
alert = make_alert()
state = create_initial_state(alert)

state["proposal"] = make_proposal(
    alert,
    RecoveryAction.RESTART_CONTAINER,
    ServiceName.PAYMENT_WORKER,
)

result = graph.invoke(state)

assert result["status"] == IncidentStatus.RECOVERING
assert result["approval"] is None


# Test 2: High-risk action creates a pending approval.
alert = make_alert()
state = create_initial_state(alert)

state["proposal"] = make_proposal(
    alert,
    RecoveryAction.RESTART_CONTAINER,
    ServiceName.POSTGRES,
)

result = graph.invoke(state)

assert result["status"] == IncidentStatus.PENDING_APPROVAL
assert result["approval"] is not None


# Test 3: Unsupported action is rejected.
alert = make_alert()
state = create_initial_state(alert)

state["proposal"] = make_proposal(
    alert,
    RecoveryAction.ROLLBACK_DEPLOYMENT,
    ServiceName.REDIS,
)

result = graph.invoke(state)

assert result["status"] == IncidentStatus.FAILED
assert result["approval"] is None

print("All Supervisor graph tests passed!")
