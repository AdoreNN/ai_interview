import uuid

from sqlalchemy import JSON, CheckConstraint, ForeignKey
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class SessionRevision(Base):
    __tablename__ = "session_revisions"

    session_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("sessions.id", ondelete="CASCADE"), primary_key=True
    )
    revision: Mapped[int] = mapped_column(
        CheckConstraint("revision >= 0", name="nonnegative_revision"), primary_key=True
    )
    state: Mapped[dict] = mapped_column(JSON)
