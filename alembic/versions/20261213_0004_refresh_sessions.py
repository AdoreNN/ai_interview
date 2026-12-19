"""Store v2 refresh sessions and settings for the owner-only session view."""

import sqlalchemy as sa
from alembic import op

revision = "20261213_0004"
down_revision = "20261213_0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "sessions",
        sa.Column(
            "mode",
            sa.String(32),
            sa.CheckConstraint(
                "mode IN ('standard', 'portfolio_defense', 'targeted_drill')", name="mode"
            ),
            nullable=False,
            server_default="standard",
        ),
    )
    op.add_column(
        "sessions",
        sa.Column(
            "answer_limit_seconds",
            sa.SmallInteger(),
            sa.CheckConstraint(
                "answer_limit_seconds BETWEEN 30 AND 600", name="answer_limit_seconds"
            ),
            nullable=False,
            server_default="120",
        ),
    )
    op.create_table(
        "refresh_sessions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("token_hash", sa.String(64), unique=True, nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_refresh_sessions_user_id", "refresh_sessions", ["user_id"])
    op.create_index("ix_refresh_sessions_expires_at", "refresh_sessions", ["expires_at"])


def downgrade() -> None:
    op.execute("LOCK TABLE sessions IN ACCESS EXCLUSIVE MODE")
    if op.get_bind().scalar(
        sa.text("SELECT EXISTS (SELECT 1 FROM sessions WHERE api_version = 2)")
    ):
        raise RuntimeError("Cannot downgrade while v2 sessions exist")
    op.drop_table("refresh_sessions")
    op.drop_column("sessions", "answer_limit_seconds")
    op.drop_column("sessions", "mode")
