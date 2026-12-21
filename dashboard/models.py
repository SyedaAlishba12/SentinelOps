from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator


class ApprovalView(BaseModel):
    """One approval as returned by the approval service (docs/supervisor_interfaces.md, section 5)."""

    model_config = ConfigDict(extra="ignore")

    approval_id: str
    incident_id: str
    action: str
    target: str
    parameters: dict[str, Any] = Field(default_factory=dict)
    reason: str | None = None
    expected_side_effects: list[str] = Field(default_factory=list)
    risk: str | None = None
    status: str
    requested_at: datetime | None = None
    expires_at: datetime | None = None
    approver: str | None = None
    decided_at: datetime | None = None
    decision_reason: str | None = None

    @field_validator("requested_at", "expires_at", "decided_at")
    @classmethod
    def _assume_utc(cls, value: datetime | None) -> datetime | None:
        if value is not None and value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value


def seconds_remaining(approval: ApprovalView, now: datetime | None = None) -> int | None:
    """Whole seconds left to decide, or None if the approval is not waiting for a decision."""
    if approval.status != "PENDING" or approval.expires_at is None:
        return None
    now = now or datetime.now(timezone.utc)
    return max(0, int((approval.expires_at - now).total_seconds()))


def format_countdown(seconds: int | None) -> str:
    if seconds is None:
        return "-"
    if seconds <= 0:
        return "expired"
    minutes, secs = divmod(seconds, 60)
    return f"{minutes}m {secs:02d}s"


def format_time(value: datetime | None) -> str:
    return value.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC") if value else "-"