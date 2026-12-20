from uuid import UUID

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from contracts.enums import ApprovalDecision
from contracts.schemas import ApprovalRecord
from supervisor.approval_service import approval_service


app = FastAPI(
    title="SentinelOps Approval API",
    description="Manages human approval requests for recovery actions.",
    version="1.0.0",
)


class DecisionRequest(BaseModel):
    decision: ApprovalDecision
    approver: str = Field(min_length=1)


@app.get("/health")
def health_check():
    return {
        "status": "healthy",
        "service": "approval-api",
    }


@app.get(
    "/approvals/pending",
    response_model=list[ApprovalRecord],
)
def get_pending_approvals():
    return approval_service.list_pending()


@app.get(
    "/approvals/{approval_id}",
    response_model=ApprovalRecord,
)
def get_approval(approval_id: UUID):
    try:
        return approval_service.get(approval_id)

    except ValueError as exc:
        raise HTTPException(
            status_code=404,
            detail=str(exc),
        ) from exc


@app.post(
    "/approvals/{approval_id}/decision",
    response_model=ApprovalRecord,
)
def submit_decision(
    approval_id: UUID,
    request: DecisionRequest,
):
    try:
        return approval_service.decide(
            approval_id=approval_id,
            decision=request.decision,
            approver=request.approver,
        )

    except ValueError as exc:
        message = str(exc)

        if message == "Approval not found.":
            status_code = 404

        elif message == "Approval is no longer pending.":
            status_code = 409

        else:
            status_code = 400

        raise HTTPException(
            status_code=status_code,
            detail=message,
        ) from exc