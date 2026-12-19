"""Store interview revisions and idempotent session creation results."""

import sqlalchemy as sa

from alembic import op

revision = "20261218_0005"
down_revision = "20261213_0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "ix_sessions_owner_version_created",
        "sessions",
        ["user_id", "api_version", "created_at", "id"],
    )
    op.create_table(
        "session_revisions",
        sa.Column(
            "session_id",
            sa.Uuid(),
            sa.ForeignKey("sessions.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "revision",
            sa.Integer(),
            sa.CheckConstraint("revision >= 0", name="nonnegative_revision"),
            primary_key=True,
        ),
        sa.Column("state", sa.JSON(), nullable=False),
    )
    op.create_table(
        "session_creations",
        sa.Column(
            "user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
        ),
        sa.Column("idempotency_key", sa.String(128), primary_key=True),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("response", sa.JSON(), nullable=False),
    )


def downgrade() -> None:
    op.execute("LOCK TABLE sessions, session_revisions, session_creations IN ACCESS EXCLUSIVE MODE")
    if op.get_bind().scalar(
        sa.text(
            "SELECT EXISTS (SELECT 1 FROM session_revisions) OR EXISTS (SELECT 1 FROM session_creations)"
        )
    ):
        raise RuntimeError("Cannot downgrade while v2 sessions have revisions or creation results")
    op.drop_table("session_creations")
    op.drop_table("session_revisions")
    op.drop_index("ix_sessions_owner_version_created", table_name="sessions")
