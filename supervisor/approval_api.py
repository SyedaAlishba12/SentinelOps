from datetime import datetime, timezone
from uuid import UUID

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field, field_validator

from contracts.enums import ApprovalDecision
from contracts.schemas import ApprovalRecord
from sentinel_database import get_approval, list_approvals, save_approval


app = FastAPI(
    title="SentinelOps Approval API",
    description="Manages human approval requests using the shared database.",
    version="2.0.0",
)


class DecisionRequest(BaseModel):
    decision: ApprovalDecision
    approver: str = Field(min_length=1, max_length=200)

    @field_validator("decision")
    @classmethod
    def validate_decision(cls, value):
        if value not in (
            ApprovalDecision.APPROVED,
            ApprovalDecision.REJECTED,
        ):
            raise ValueError("Only APPROVED or REJECTED decisions are accepted.")
        return value


@app.get("/health")
def health_check():
    return {"status": "healthy", "service": "approval-api"}


@app.get("/approvals/pending", response_model=list[ApprovalRecord])
def get_pending_approvals():
    return list_approvals(status=ApprovalDecision.PENDING.value)


@app.get("/approvals/{approval_id}", response_model=ApprovalRecord)
def get_approval_endpoint(approval_id: UUID):
    record = get_approval(str(approval_id))

    if record is None:
        raise HTTPException(status_code=404, detail="Approval not found.")

    return record


@app.post("/approvals/{approval_id}/decision", response_model=ApprovalRecord)
def submit_decision(approval_id: UUID, request: DecisionRequest):
    existing = get_approval(str(approval_id))

    if existing is None:
        raise HTTPException(status_code=404, detail="Approval not found.")

    if existing.status != ApprovalDecision.PENDING:
        raise HTTPException(
            status_code=409,
            detail="Approval is no longer pending.",
        )

    decision_data = existing.model_dump(mode="json")
    decision_data.update({
        "status": request.decision.value,
        "approver": request.approver.strip(),
        "decided_at": datetime.now(timezone.utc).isoformat(),
    })

    result = save_approval(decision_data)

    if not isinstance(result, dict) or not result.get("ok"):
        error_code = (
            result.get("error_code", "DECISION_SAVE_FAILED")
            if isinstance(result, dict)
            else "DECISION_SAVE_FAILED"
        )

        status_code = 409 if error_code in (
            "APPROVAL_NOT_PENDING",
            "APPROVAL_ALREADY_DECIDED",
        ) else 400

        raise HTTPException(
            status_code=status_code,
            detail=error_code,
        )

    updated = get_approval(str(approval_id))

    if updated is None:
        raise HTTPException(
            status_code=500,
            detail="Decision saved but approval could not be retrieved.",
        )

    return updated
