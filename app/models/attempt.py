import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class AttemptBalance(Base):
    __tablename__ = "attempt_balances"
    __table_args__ = (
        CheckConstraint("available_pack_credits >= 0", name="nonnegative_credits"),
        CheckConstraint(
            "(subscription_id IS NULL) = (unlimited_until IS NULL)", name="subscription_period"
        ),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    available_pack_credits: Mapped[int] = mapped_column(server_default="0")
    subscription_id: Mapped[uuid.UUID | None]
    unlimited_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AttemptReservation(Base):
    __tablename__ = "attempt_reservations"
    __table_args__ = (
        CheckConstraint("source IN ('unlimited', 'free', 'pack')", name="source"),
        CheckConstraint(
            "(status IN ('reserved', 'released') AND charge_event_id IS NULL AND charge_kind IS NULL)"
            " OR (status IN ('spent', 'compensated') AND charge_event_id IS NOT NULL"
            " AND charge_kind IS NOT NULL AND charge_kind IN ('answer', 'final_code'))",
            name="charge_state",
        ),
    )

    session_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("sessions.id", ondelete="CASCADE"), primary_key=True
    )
    source: Mapped[str] = mapped_column(String(12))
    status: Mapped[str] = mapped_column(String(12), server_default="reserved")
    charge_kind: Mapped[str | None] = mapped_column(String(12))
    charge_event_id: Mapped[uuid.UUID | None]
