
from datetime import datetime

from sqlalchemy import ForeignKey, Index, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from sentinel_database.models.base import Base, UTCDateTime


class Approval(Base):
    """One row per approval request. A new request is always a new row."""

    __tablename__ = "approvals"

    approval_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    incident_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("incidents.incident_id"), nullable=False
    )
    action: Mapped[str] = mapped_column(String(50), nullable=False)
    target: Mapped[str] = mapped_column(String(50), nullable=False)

    # Canonical JSON text for exact Executor parameter comparison.
    parameters: Mapped[str] = mapped_column(Text, nullable=False)

    risk: Mapped[str] = mapped_column(String(10), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    approver: Mapped[str | None] = mapped_column(String(100))

    requested_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)
    decided_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    consumed_at: Mapped[datetime | None] = mapped_column(UTCDateTime)

    # Human-readable explanation from the original RemediationProposal.
    reason: Mapped[str | None] = mapped_column(Text)

    # JSON-encoded list from the original RemediationProposal.
    expected_side_effects: Mapped[str | None] = mapped_column(Text)

    # Explanation supplied by the human approver/rejector.
    decision_reason: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        Index("ix_approvals_incident", "incident_id"),
        Index("ix_approvals_status", "status"),
    )
