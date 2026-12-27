from datetime import datetime, timezone
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

import supervisor.approval_api as approval_api
from contracts.enums import ApprovalDecision, RecoveryAction, ServiceName
from contracts.schemas import ApprovalRecord


@pytest.mark.parametrize(
    "reason, expected_reason",
    [
        ("Looks safe.", "Looks safe."),
        ("  Reviewer checked the proposal.  ", "Reviewer checked the proposal."),
        ("   ", None),
        (None, None),
    ],
)
def test_decision_reason_is_saved_and_returned(
    monkeypatch,
    reason,
    expected_reason,
):
    approval_id = uuid4()
    incident_id = uuid4()
    now = datetime.now(timezone.utc)

    pending = ApprovalRecord(
        approval_id=approval_id,
        incident_id=incident_id,
        action=RecoveryAction.RESTART_CONTAINER,
        target=ServiceName.POSTGRES,
        risk="high",
        status=ApprovalDecision.PENDING,
        requested_at=now,
    )

    updated = pending.model_copy(
        update={
            "status": ApprovalDecision.APPROVED,
            "approver": "admin",
            "decided_at": now,
            "decision_reason": expected_reason,
        }
    )

    get_calls = {"count": 0}
    saved_data = {}

    def fake_get_approval(requested_id):
        assert requested_id == str(approval_id)
        get_calls["count"] += 1
        return pending if get_calls["count"] == 1 else updated

    def fake_save_approval(data):
        saved_data.update(data)
        return {"ok": True}

    def fake_get_approval_details(requested_id):
        assert requested_id == str(approval_id)
        return {
            **updated.model_dump(mode="json"),
            "reason": "Restart proposed after reviewing the incident.",
            "expected_side_effects": [
                "Temporary service interruption",
            ],
        }

    monkeypatch.setattr(approval_api, "get_approval", fake_get_approval)
    monkeypatch.setattr(approval_api, "save_approval", fake_save_approval)
    monkeypatch.setattr(
        approval_api,
        "get_approval_details",
        fake_get_approval_details,
    )

    client = TestClient(approval_api.app)

    response = client.post(
        f"/approvals/{approval_id}/decision",
        json={
            "decision": "APPROVED",
            "approver": " admin ",
            "decision_reason": reason,
        },
    )

    assert response.status_code == 200
    assert saved_data["decision_reason"] == expected_reason
    assert saved_data["approver"] == "admin"
    assert response.json()["decision_reason"] == expected_reason
    assert response.json()["status"] == "APPROVED"

def test_pending_endpoint_expires_old_requests(monkeypatch):
    from datetime import timedelta
    import sentinel_database

    now = datetime.now(timezone.utc)

    def make_record(age_seconds):
        return ApprovalRecord(
            approval_id=uuid4(),
            incident_id=uuid4(),
            action=RecoveryAction.RESTART_CONTAINER,
            target=ServiceName.POSTGRES,
            risk="high",
            status=ApprovalDecision.PENDING,
            requested_at=now - timedelta(seconds=age_seconds),
        )

    expired = make_record(600)
    active = make_record(10)
    records = [expired, active]
    timed_out = []

    def fake_list_approvals(status=None):
        assert status == ApprovalDecision.PENDING.value
        return list(records)

    def fake_timeout(approval_id):
        timed_out.append(approval_id)
        records[:] = [
            r for r in records
            if str(r.approval_id) != approval_id
        ]
        return True

    def fake_details(approval_id):
        record = next(
            r for r in records
            if str(r.approval_id) == approval_id
        )
        return record.model_dump(mode="json")

    monkeypatch.setenv("APPROVAL_TIMEOUT_SECONDS", "300")
    monkeypatch.setattr(
        approval_api, "list_approvals", fake_list_approvals
    )
    monkeypatch.setattr(
        sentinel_database, "timeout_approval_if_pending", fake_timeout
    )
    monkeypatch.setattr(
        approval_api, "get_approval_details", fake_details
    )

    client = TestClient(approval_api.app)
    response = client.get("/approvals/pending")

    assert response.status_code == 200
    assert timed_out == [str(expired.approval_id)]
    assert len(response.json()) == 1
    assert response.json()[0]["approval_id"] == str(active.approval_id)
