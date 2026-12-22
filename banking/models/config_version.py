import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import JSON, CheckConstraint, DateTime, Integer, String, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from banking.database import Base, utc_now


class ConfigVersion(Base):
    """One row per configuration change. Rows are never edited or deleted."""

    __tablename__ = "config_versions"
    __table_args__ = (
        UniqueConstraint("key", "version", name="uq_config_key_version"),
        CheckConstraint("version >= 1", name="ck_config_version_positive"),
        CheckConstraint(
            "source IN ('operator', 'application', 'recovery')", name="ck_config_source"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    key: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    value: Mapped[Any] = mapped_column(JSON, nullable=False)
    source: Mapped[str] = mapped_column(String(20), nullable=False)
    changed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    restored_from_version: Mapped[int | None] = mapped_column(Integer, nullable=True)