from datetime import datetime

from sqlalchemy import JSON, ForeignKey, Index, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from sentinel_database.models.base import Base, UTCDateTime


class Escalation(Base):
    __tablename__ = "escalations"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    incident_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("incidents.incident_id"), nullable=False
    )
    reason: Mapped[str] = mapped_column(String(100), nullable=False)
    diagnosis_attempts: Mapped[list | None] = mapped_column(JSON(none_as_null=True))
    actions_proposed: Mapped[list | None] = mapped_column(JSON(none_as_null=True))
    actions_attempted: Mapped[list | None] = mapped_column(JSON(none_as_null=True))
    execution_outcomes: Mapped[list | None] = mapped_column(JSON(none_as_null=True))
    last_health_state: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))
    recommended_investigation: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False)

    __table_args__ = (Index("ix_escalations_incident", "incident_id"),)
