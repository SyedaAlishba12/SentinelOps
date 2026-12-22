
from datetime import datetime, timezone
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from contracts.enums import (
    AlertType,
    ApprovalDecision,
    RecoveryAction,
    ServiceName,
)
from contracts.schemas import Alert, ApprovalRecord
from sentinel_database import db
from supervisor.approval_api import app


@pytest.fixture
def temporary_database(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "_engine", None)
    monkeypatch.setattr(db, "_session_factory", None)

    database_path = tmp_path / "test_approval_api.sqlite"
    db.configure_database(f"sqlite:///{database_path.as_posix()}")

    yield

    if db._engine is not None:
        db._engine.dispose()


def test_approval_workflow(temporary_database):
    client = TestClient(app)

    incident_id = uuid4()
    approval_id = uuid4()

    alert = Alert(
        incident_id=incident_id,
        service=ServiceName.POSTGRES,
        alert_type=AlertType.SERVICE_DOWN,
        severity="critical",
        description="Test database failure.",
        observed_measurements={},
        timestamp=datetime.now(timezone.utc),
    )

    assert db.save_incident(alert.model_dump(mode="json")) is None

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

    # Pending approvals
    response = client.get("/approvals/pending")
    assert response.status_code == 200
    assert any(
        item["approval_id"] == str(approval_id)
        for item in response.json()
    )

    # Retrieve approval
    response = client.get(f"/approvals/{approval_id}")
    assert response.status_code == 200
    assert response.json()["status"] == "PENDING"

    # Approve request
    response = client.post(
        f"/approvals/{approval_id}/decision",
        json={
            "decision": "APPROVED",
            "approver": "test-admin",
        },
    )

    assert response.status_code == 200
    assert response.json()["status"] == "APPROVED"

    # Duplicate decision must be rejected
    response = client.post(
        f"/approvals/{approval_id}/decision",
        json={
            "decision": "REJECTED",
            "approver": "test-admin",
        },
    )

    assert response.status_code == 409

    # Nonexistent approval
    response = client.get(f"/approvals/{uuid4()}")
    assert response.status_code == 404
