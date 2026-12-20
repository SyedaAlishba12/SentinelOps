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
from supervisor.graph import build_supervisor_graph
from supervisor.state import create_initial_state


def test_graph_stores_approval():
    alert = Alert(
        incident_id=uuid4(),
        service=ServiceName.PAYMENT_WORKER,
        alert_type=AlertType.SERVICE_DOWN,
        severity="high",
        description="Test service failure.",
        observed_measurements={},
        timestamp=datetime.now(timezone.utc),
    )

    state = create_initial_state(alert)
    state["proposal"] = RemediationProposal(
        incident_id=alert.incident_id,
        action=RecoveryAction.RESTART_CONTAINER,
        target=ServiceName.POSTGRES,
        reason="Testing approval storage.",
        advisory_risk="high",
        expected_side_effects=[],
    )

    result = build_supervisor_graph().invoke(state)

    assert result["status"] == IncidentStatus.PENDING_APPROVAL
    approval = result["approval"]
    assert approval is not None

    stored = approval_service.get(approval.approval_id)

    assert stored.approval_id == approval.approval_id
    assert stored.incident_id == alert.incident_id
    assert stored.status == ApprovalDecision.PENDING

    print("Graph approval storage test passed!")


if __name__ == "__main__":
    test_graph_stores_approval()