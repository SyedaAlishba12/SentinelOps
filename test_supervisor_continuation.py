
from datetime import datetime, timezone
from uuid import uuid4

import pytest

from contracts.enums import (
    AlertType,
    ApprovalDecision,
    IncidentStatus,
    RecoveryAction,
    ServiceName,
)
from contracts.schemas import Alert, ApprovalRecord, RemediationProposal
from sentinel_database import db
from supervisor.continuation import continue_after_approval
from supervisor.state import create_initial_state


@pytest.fixture
def temporary_database(tmp_path, monkeypatch):
    # Keep test data separate from the project's actual database.
    monkeypatch.setattr(db, "_engine", None)
    monkeypatch.setattr(db, "_session_factory", None)

    database_path = tmp_path / "test_continuation.sqlite"
    db.configure_database(f"sqlite:///{database_path.as_posix()}")

    yield

    if db._engine is not None:
        db._engine.dispose()


def make_pending_state():
    incident_id = uuid4()

    alert = Alert(
        incident_id=incident_id,
        service=ServiceName.POSTGRES,
        alert_type=AlertType.SERVICE_DOWN,
        severity="critical",
        description="Test database failure.",
        observed_measurements={},
        timestamp=datetime.now(timezone.utc),
    )

    proposal = RemediationProposal(
        incident_id=incident_id,
        action=RecoveryAction.RESTART_CONTAINER,
        target=ServiceName.POSTGRES,
        parameters={},
        reason="Testing Supervisor continuation.",
        advisory_risk="high",
        expected_side_effects=[],
    )

    # Save the incident first because approvals reference it.
    assert db.save_incident(alert.model_dump(mode="json")) is None

    state = create_initial_state(alert)
    state["proposal"] = proposal

    approval_id = uuid4()

    record = ApprovalRecord(
        approval_id=approval_id,
        incident_id=incident_id,
        action=RecoveryAction.RESTART_CONTAINER,
        target=ServiceName.POSTGRES,
        parameters={},
        risk="high",
        status=ApprovalDecision.PENDING,
        requested_at=datetime.now(timezone.utc),
    )

    saved = db.save_approval(record.model_dump(mode="json"))
    assert saved["ok"] is True

    # Load the authoritative approval record from the database.
    state["approval"] = db.get_approval(str(approval_id))
    assert state["approval"] is not None

    return state


@pytest.mark.parametrize(
    "decision,expected_status",
    [
        (None, IncidentStatus.PENDING_APPROVAL),
        (ApprovalDecision.APPROVED, IncidentStatus.RECOVERING),
        (ApprovalDecision.REJECTED, IncidentStatus.ESCALATED),
    ],
)
def test_approval_continuation(
    temporary_database,
    decision,
    expected_status,
):
    state = make_pending_state()

    if decision is not None:
        result = db.save_approval({
            "approval_id": str(state["approval"].approval_id),
            "status": decision.value,
            "approver": "test-admin",
        })
        assert result["ok"] is True

    updated_state = continue_after_approval(state)

    assert updated_state["status"] == expected_status
    assert updated_state["approval"].status == (
        decision or ApprovalDecision.PENDING
    )


def test_missing_approval_continuation(temporary_database):
    state = make_pending_state()
    state["approval"] = None

    updated_state = continue_after_approval(state)

    assert updated_state["status"] == IncidentStatus.FAILED
    assert any(
        "approval record is missing" in error.lower()
        for error in updated_state["errors"]
    )
