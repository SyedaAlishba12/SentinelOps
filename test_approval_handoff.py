from datetime import datetime, timezone
from uuid import uuid4

from fastapi.testclient import TestClient

from contracts.enums import (
    AlertType,
    ApprovalDecision,
    IncidentStatus,
    RecoveryAction,
    ServiceName,
)
from contracts.schemas import Alert, RemediationProposal

from supervisor.approval_api import app
from supervisor.approval_service import approval_service
from supervisor.graph import build_supervisor_graph
from supervisor.nodes import handle_approval_decision
from supervisor.state import create_initial_state


def test_approval_handoff():
    client = TestClient(app)
    graph = build_supervisor_graph()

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
        parameters={},
        reason="Testing approval handoff.",
        advisory_risk="high",
        expected_side_effects=[],
    )

    # Step 1: Supervisor creates the approval.
    state = graph.invoke(state)

    assert state["status"] == IncidentStatus.PENDING_APPROVAL
    assert state["approval"] is not None

    approval_id = state["approval"].approval_id

    print("Supervisor approval creation passed!")

    # Step 2: Submit the human decision through the API.
    response = client.post(
        f"/approvals/{approval_id}/decision",
        json={
            "decision": "APPROVED",
            "approver": "test-admin",
        },
    )

    assert response.status_code == 200
    assert response.json()["status"] == "APPROVED"

    print("API approval decision passed!")

    # Step 3: Retrieve the updated approval.
    state["approval"] = approval_service.get(approval_id)

    assert state["approval"].status == ApprovalDecision.APPROVED

    print("Updated approval retrieval passed!")

    # Step 4: Continue the Supervisor decision handling.
    result = handle_approval_decision(state)
    state.update(result)

    assert state["status"] == IncidentStatus.RECOVERING

    print("Supervisor continuation passed!")

    print("\nAll approval handoff tests passed!")


if __name__ == "__main__":
    test_approval_handoff()