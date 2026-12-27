
from datetime import datetime, timezone
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from contracts.enums import (
    AlertType,
    ApprovalDecision,
    IncidentStatus,
    RecoveryAction,
    ServiceName,
)
from contracts.schemas import Alert, RemediationProposal
from sentinel_database import db
from supervisor.approval_api import app
from supervisor.approval_graph import open_approval_graph
from supervisor.state import create_initial_state
from langgraph.types import Command


@pytest.fixture
def temporary_database(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "_engine", None)
    monkeypatch.setattr(db, "_session_factory", None)

    database_path = tmp_path / "test_approval_handoff.sqlite"
    db.configure_database(f"sqlite:///{database_path.as_posix()}")

    yield

    if db._engine is not None:
        db._engine.dispose()


def test_approval_handoff(tmp_path, temporary_database):
    client = TestClient(app)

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

    assert db.save_incident(alert.model_dump(mode="json")) is None

    state = create_initial_state(alert)

    state["proposal"] = RemediationProposal(
        incident_id=incident_id,
        action=RecoveryAction.RESTART_CONTAINER,
        target=ServiceName.POSTGRES,
        parameters={},
        reason="Testing persistent approval handoff.",
        advisory_risk="high",
        expected_side_effects=[],
    )

    checkpoint_path = str(tmp_path / "handoff_checkpoints.sqlite")

    config = {
        "configurable": {
            "thread_id": str(incident_id),
        }
    }

    # Step 1: Start the persistent Supervisor graph.
    with open_approval_graph(checkpoint_path) as graph:
        paused = graph.invoke(state, config=config)

        assert "__interrupt__" in paused
        assert paused["status"] == IncidentStatus.PENDING_APPROVAL
        assert paused["approval"] is not None

        approval_id = paused["approval"].approval_id

    # Step 2: Verify the approval is stored in the database.
    saved = db.get_approval(str(approval_id))

    assert saved is not None
    assert saved.status == ApprovalDecision.PENDING

    # Step 3: Submit the human decision through the API.
    response = client.post(
        f"/approvals/{approval_id}/decision",
        json={
            "decision": "APPROVED",
            "approver": "test-admin",
        },
    )

    assert response.status_code == 200
    assert response.json()["status"] == "APPROVED"

    # Step 4: Resume the same persistent graph.
    with open_approval_graph(checkpoint_path) as graph:
        resumed = graph.invoke(
            Command(resume=True),
            config=config,
        )

    assert resumed["status"] == IncidentStatus.RECOVERING
    assert resumed["approval"].status == ApprovalDecision.APPROVED

    # The approval gate must not execute recovery itself.
    assert resumed["executor_result"] is None
