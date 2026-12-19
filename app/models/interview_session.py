from __future__ import annotations

import enum
import uuid
from typing import TYPE_CHECKING

from sqlalchemy import (
    JSON,
    CheckConstraint,
    ForeignKey,
    Index,
    SmallInteger,
    String,
    Uuid,
)
from sqlalchemy import Enum as SqlEnum
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base
from app.models.mixins import TimestampMixin

if TYPE_CHECKING:
    from app.models.user import User


class ExperienceLevel(str, enum.Enum):
    INTERN = "intern"
    JUNIOR = "junior"
    MIDDLE = "middle"
    SENIOR = "senior"


class SessionStatus(str, enum.Enum):
    CREATED = "created"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    FAILED = "failed"


def enum_values(enum_type: type[enum.Enum]) -> list[str]:
    return [item.value for item in enum_type]


class InterviewSession(TimestampMixin, Base):
    __tablename__ = "sessions"
    __table_args__ = (
        Index("ix_sessions_user_id", "user_id"),
        Index("ix_sessions_owner_version_created", "user_id", "api_version", "created_at", "id"),
        CheckConstraint("status <> 'failed' OR api_version = 2", name="failed_v2_only"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    api_version: Mapped[int] = mapped_column(
        SmallInteger, CheckConstraint("api_version IN (1, 2)", name="api_version"), server_default="1"
    )
    mode: Mapped[str] = mapped_column(
        String(32), CheckConstraint("mode IN ('standard', 'portfolio_defense', 'targeted_drill')", name="mode"),
        server_default="standard",
    )
    answer_limit_seconds: Mapped[int] = mapped_column(
        SmallInteger, CheckConstraint("answer_limit_seconds BETWEEN 30 AND 600", name="answer_limit_seconds"),
        server_default="120",
    )
    title: Mapped[str] = mapped_column(String(120), nullable=False)
    target_position: Mapped[str] = mapped_column(String(160), nullable=False)
    experience_level: Mapped[ExperienceLevel] = mapped_column(
        SqlEnum(
            ExperienceLevel,
            name="experience_level",
            native_enum=False,
            create_constraint=True,
            values_callable=enum_values,
        ),
        nullable=False,
    )
    status: Mapped[SessionStatus] = mapped_column(
        SqlEnum(
            SessionStatus,
            name="session_status",
            native_enum=False,
            create_constraint=True,
            values_callable=enum_values,
        ),
        nullable=False,
        default=SessionStatus.CREATED,
        server_default=SessionStatus.CREATED.value,
    )
    resume_context: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    interview_state: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    user: Mapped["User"] = relationship(back_populates="sessions")
