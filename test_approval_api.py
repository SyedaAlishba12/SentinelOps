from datetime import datetime, timezone
from uuid import uuid4

from fastapi.testclient import TestClient

from contracts.enums import (
    ApprovalDecision,
    RecoveryAction,
    ServiceName,
)
from contracts.schemas import ApprovalRecord
from supervisor.approval_api import app
from supervisor.approval_service import approval_service


client = TestClient(app)


def test_approval_workflow():
    approval_id = uuid4()

    record = ApprovalRecord(
        approval_id=approval_id,
        incident_id=uuid4(),
        action=RecoveryAction.RESTART_CONTAINER,
        target=ServiceName.POSTGRES,
        parameters={},
        risk="high",
        status=ApprovalDecision.PENDING,
        requested_at=datetime.now(timezone.utc),
    )

    # Create a temporary approval.
    approval_service.create(record)

    # Test pending approvals.
    response = client.get("/approvals/pending")
    assert response.status_code == 200
    assert any(
        item["approval_id"] == str(approval_id)
        for item in response.json()
    )
    print("Pending approvals test passed!")

    # Test retrieving an approval.
    response = client.get(f"/approvals/{approval_id}")
    assert response.status_code == 200
    assert response.json()["status"] == "PENDING"
    print("Get approval test passed!")

    # Test approving the request.
    response = client.post(
        f"/approvals/{approval_id}/decision",
        json={
            "decision": "APPROVED",
            "approver": "test-admin",
        },
    )

    assert response.status_code == 200
    assert response.json()["status"] == "APPROVED"
    print("Approve request test passed!")

    # Test duplicate decision.
    response = client.post(
        f"/approvals/{approval_id}/decision",
        json={
            "decision": "REJECTED",
            "approver": "test-admin",
        },
    )

    assert response.status_code == 409
    print("Duplicate decision test passed!")

    # Test nonexistent approval.
    response = client.get(f"/approvals/{uuid4()}")
    assert response.status_code == 404
    print("Approval not found test passed!")

    print("\nAll approval API tests passed!")


if __name__ == "__main__":
    test_approval_workflow()