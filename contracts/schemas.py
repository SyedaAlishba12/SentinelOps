
from datetime import datetime, timezone
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field, field_validator

from contracts.enums import (
    AlertType,
    ApprovalDecision,
    RecoveryAction,
    RootCause,
    ServiceName,
)


class UTCModel(BaseModel):
    """Base model that validates and normalizes datetime fields to UTC."""

    @field_validator("*")
    @classmethod
    def ensure_utc(cls, value: Any) -> Any:
        if isinstance(value, datetime):
            if value.tzinfo is None or value.utcoffset() is None:
                raise ValueError("Timestamp must include timezone information.")

            return value.astimezone(timezone.utc)

        return value


class Alert(UTCModel):
    incident_id: UUID
    service: ServiceName
    alert_type: AlertType
    severity: str
    description: str
    observed_measurements: dict[str, Any]
    recent_deployment: bool | None = None
    related_to_incident_id: UUID | None = None
    timestamp: datetime


class Diagnosis(UTCModel):
    incident_id: UUID
    root_cause: RootCause
    confidence: float = Field(ge=0.0, le=1.0)
    evidence: list[str]
    investigation_history: list[str]


class RemediationProposal(UTCModel):
    incident_id: UUID
    action: RecoveryAction
    target: ServiceName
    parameters: dict[str, Any] = Field(default_factory=dict)
    reason: str
    advisory_risk: str
    expected_side_effects: list[str]


class ApprovalRecord(UTCModel):
    approval_id: UUID
    incident_id: UUID
    action: RecoveryAction
    target: ServiceName
    parameters: dict[str, Any] = Field(default_factory=dict)
    risk: Literal["low", "high"]
    status: ApprovalDecision
    approver: str | None = None
    requested_at: datetime
    decided_at: datetime | None = None
    consumed_at: datetime | None = None
    decision_reason: str | None = None


class ExecutorResult(UTCModel):
    incident_id: UUID
    action: RecoveryAction
    target: ServiceName
    success: bool
    message: str
    executed_at: datetime


class RecoveryVerification(UTCModel):
    incident_id: UUID
    service: ServiceName
    healthy: bool
    recovered: bool
    verified_at: datetime
