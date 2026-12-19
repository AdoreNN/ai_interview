"""Add the PostgreSQL job queue."""

import sqlalchemy as sa

from alembic import op

revision = "20261218_0006"
down_revision = "20261218_0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "jobs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "session_id",
            sa.Uuid(),
            sa.ForeignKey("sessions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("job_type", sa.String(80), nullable=False),
        sa.Column("dedupe_key", sa.String(128), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("revision", sa.Integer()),
        sa.Column("status", sa.String(16), server_default="queued", nullable=False),
        sa.Column(
            "available_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("max_attempts", sa.Integer(), nullable=False),
        sa.Column("lease_token", sa.Uuid()),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True)),
        sa.Column("result", sa.JSON()),
        sa.Column("error", sa.JSON()),
        sa.UniqueConstraint("session_id", "job_type", "dedupe_key"),
        sa.CheckConstraint("status IN ('queued', 'running', 'succeeded', 'failed')", name="status"),
        sa.CheckConstraint(
            "attempts >= 0 AND attempts <= max_attempts AND max_attempts > 0", name="attempt_budget"
        ),
        sa.CheckConstraint("revision >= 0", name="nonnegative_revision"),
        sa.CheckConstraint(
            "(status = 'running' AND lease_token IS NOT NULL AND lease_expires_at IS NOT NULL)"
            " OR (status <> 'running' AND lease_token IS NULL AND lease_expires_at IS NULL)",
            name="lease",
        ),
    )
    op.create_index("ix_jobs_available", "jobs", ["status", "available_at", "id"])
    op.create_index("ix_jobs_lease_expiry", "jobs", ["status", "lease_expires_at"])


def downgrade() -> None:
    op.execute("LOCK TABLE jobs IN ACCESS EXCLUSIVE MODE")
    if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT 1 FROM jobs)")):
        raise RuntimeError("Cannot downgrade while jobs exist")
    op.drop_table("jobs")
