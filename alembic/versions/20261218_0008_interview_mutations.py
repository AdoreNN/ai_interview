"""Preserve original responses for v2 interview mutations."""

import sqlalchemy as sa

from alembic import op

revision = "20261218_0008"
down_revision = "20261218_0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "interview_mutations",
        sa.Column(
            "user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
        ),
        sa.Column("operation", sa.String(12), primary_key=True),
        sa.Column("idempotency_key", sa.String(128), primary_key=True),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("response", sa.JSON(), nullable=False),
    )


def downgrade() -> None:
    op.execute("LOCK TABLE interview_mutations IN ACCESS EXCLUSIVE MODE")
    if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT 1 FROM interview_mutations)")):
        raise RuntimeError("Cannot downgrade while interview mutations exist")
    op.drop_table("interview_mutations")
