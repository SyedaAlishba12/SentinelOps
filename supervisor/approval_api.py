
import os
from datetime import datetime, timedelta, timezone
from uuid import UUID

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field, field_validator

from contracts.enums import ApprovalDecision
from contracts.schemas import ApprovalRecord
from sentinel_database import (
    get_approval,
    get_approval_details,
    list_approvals,
    save_approval,
)


app = FastAPI(
    title="SentinelOps Approval API",
    description="Manages human approval requests using the shared database.",
    version="2.0.0",
)


class ApprovalDetailsResponse(ApprovalRecord):
    """Approval record enriched with its original proposal details."""

    reason: str | None = None
    expected_side_effects: list[str] = Field(default_factory=list)
    expires_at: datetime


class DecisionRequest(BaseModel):
    decision: ApprovalDecision
    approver: str = Field(min_length=1, max_length=200)
    decision_reason: str | None = Field(default=None, max_length=1000)

    @field_validator("decision")
    @classmethod
    def validate_decision(cls, value):
        if value not in (
            ApprovalDecision.APPROVED,
            ApprovalDecision.REJECTED,
        ):
            raise ValueError("Only APPROVED or REJECTED decisions are accepted.")
        return value


def _approval_timeout_seconds() -> float:
    return max(
        1.0,
        float(os.getenv("APPROVAL_TIMEOUT_SECONDS", "300")),
    )


def _approval_details_response(
    approval_id: str,
) -> ApprovalDetailsResponse | None:
    details = get_approval_details(approval_id)

    if details is None:
        return None

    record = ApprovalRecord.model_validate(details)
    expires_at = record.requested_at + timedelta(
        seconds=_approval_timeout_seconds()
    )

    return ApprovalDetailsResponse(
        **record.model_dump(),
        reason=details.get("reason"),
        expected_side_effects=details.get("expected_side_effects") or [],
        expires_at=expires_at,
    )


def _approval_list_response(
    records: list[ApprovalRecord],
) -> list[ApprovalDetailsResponse]:
    responses = []

    for record in records:
        details = _approval_details_response(str(record.approval_id))

        if details is None:
            raise HTTPException(
                status_code=500,
                detail="An approval record could not be retrieved.",
            )

        responses.append(details)

    return responses


@app.get("/health")
def health_check():
    return {"status": "healthy", "service": "approval-api"}


@app.get(
    "/approvals/pending",
    response_model=list[ApprovalDetailsResponse],
)
def get_pending_approvals():
    from sentinel_database import timeout_approval_if_pending

    now = datetime.now(timezone.utc)
    timeout = timedelta(seconds=_approval_timeout_seconds())

    records = list_approvals(status=ApprovalDecision.PENDING.value)

    for record in records:
        if now >= record.requested_at + timeout:
            timeout_approval_if_pending(str(record.approval_id))

    # Reload after expiry and any concurrent decisions.
    records = list_approvals(status=ApprovalDecision.PENDING.value)
    records = [
        record for record in records
        if now < record.requested_at + timeout
    ]

    return _approval_list_response(records)


@app.get(
    "/approvals/history",
    response_model=list[ApprovalDetailsResponse],
)
def get_approval_history():
    return _approval_list_response(list_approvals())


@app.get(
    "/approvals/{approval_id}",
    response_model=ApprovalDetailsResponse,
)
def get_approval_endpoint(approval_id: UUID):
    response = _approval_details_response(str(approval_id))

    if response is None:
        raise HTTPException(status_code=404, detail="Approval not found.")

    return response


@app.post(
    "/approvals/{approval_id}/decision",
    response_model=ApprovalDetailsResponse,
)
def submit_decision(approval_id: UUID, request: DecisionRequest):
    existing = get_approval(str(approval_id))

    if existing is None:
        raise HTTPException(status_code=404, detail="Approval not found.")

    if existing.status != ApprovalDecision.PENDING:
        raise HTTPException(
            status_code=409,
            detail="Approval is no longer pending.",
        )

    decision_reason = (
        request.decision_reason.strip()
        if request.decision_reason and request.decision_reason.strip()
        else None
    )

    decision_data = existing.model_dump(mode="json")
    decision_data.update({
        "status": request.decision.value,
        "approver": request.approver.strip(),
        "decided_at": datetime.now(timezone.utc).isoformat(),
        "decision_reason": decision_reason,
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

    updated = _approval_details_response(str(approval_id))

    if updated is None:
        raise HTTPException(
            status_code=500,
            detail="Decision saved but approval could not be retrieved.",
        )

    return updated
