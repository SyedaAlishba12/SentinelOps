from datetime import datetime, timezone
from uuid import uuid4

import pytest
from langgraph.types import Command

from contracts.enums import (
    AlertType,
    ApprovalDecision,
    IncidentStatus,
    RecoveryAction,
    ServiceName,
)
from contracts.schemas import Alert, RemediationProposal
from sentinel_database import db
from supervisor.approval_graph import open_approval_graph
from supervisor.state import create_initial_state


@pytest.fixture
def temporary_database(tmp_path, monkeypatch):
    # Keep the test database separate from project data.
    monkeypatch.setattr(db, "_engine", None)
    monkeypatch.setattr(db, "_session_factory", None)

    database_path = tmp_path / "test_incidents.sqlite"
    db.configure_database(f"sqlite:///{database_path.as_posix()}")

    yield

    if db._engine is not None:
        db._engine.dispose()


@pytest.mark.parametrize(
    "decision,expected_status",
    [
        (ApprovalDecision.APPROVED, IncidentStatus.RECOVERING),
        (ApprovalDecision.REJECTED, IncidentStatus.ESCALATED),
        (ApprovalDecision.TIMED_OUT, IncidentStatus.ESCALATED),
    ],
)
def test_high_risk_approval_pause_and_resume(
    tmp_path,
    temporary_database,
    decision,
    expected_status,
):
    incident_id = uuid4()

    alert = Alert(
        incident_id=incident_id,
        service=ServiceName.POSTGRES,
        alert_type=next(iter(AlertType)),
        severity="critical",
        description="Simulated database service failure.",
        observed_measurements={},
        timestamp=datetime.now(timezone.utc),
    )

    proposal = RemediationProposal(
        incident_id=incident_id,
        action=RecoveryAction.RESTART_CONTAINER,
        target=ServiceName.POSTGRES,
        parameters={},
        reason="Test high-risk recovery approval.",
        advisory_risk="high",
        expected_side_effects=["Temporary service interruption."],
    )

    # The incident must exist before saving its approval.
    assert db.save_incident(alert.model_dump(mode="json")) is None

    state = create_initial_state(alert)
    state["proposal"] = proposal

    checkpoint_path = str(tmp_path / "checkpoints.sqlite")

    config = {
        "configurable": {
            "thread_id": str(incident_id),
        }
    }

    # Start the graph and verify that it pauses.
    with open_approval_graph(checkpoint_path) as graph:
        paused = graph.invoke(state, config=config)

        assert "__interrupt__" in paused
        assert paused["status"] == IncidentStatus.PENDING_APPROVAL

        approval = paused["approval"]
        assert approval is not None

        approval_id = str(approval.approval_id)

        saved = db.get_approval(approval_id)
        assert saved is not None
        assert saved.status == ApprovalDecision.PENDING
        assert saved.risk == "high"

    # Record the decision in the authoritative database.
    if decision == ApprovalDecision.TIMED_OUT:
        assert db.timeout_approval_if_pending(approval_id)
    else:
        result = db.save_approval({
            "approval_id": approval_id,
            "status": decision.value,
            "approver": "test_reviewer",
        })
        assert result["ok"] is True

    # Reopen the checkpoint database and resume the graph.
    with open_approval_graph(checkpoint_path) as graph:
        resumed = graph.invoke(
            Command(resume=True),
            config=config,
        )

    assert resumed["status"] == expected_status
    assert resumed["approval"].status == decision

    # The approval gate must not execute the recovery itself.
    assert resumed["executor_result"] is None
