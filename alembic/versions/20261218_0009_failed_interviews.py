"""Allow terminal failures for version 2 interviews."""

import sqlalchemy as sa

from alembic import op

revision = "20261218_0009"
down_revision = "20261218_0008"
branch_labels = None
depends_on = None

STATUS_CONSTRAINT = "ck_sessions_session_status"
FAILED_CONSTRAINT = "ck_sessions_failed_v2_only"


def upgrade() -> None:
    op.drop_constraint(op.f(STATUS_CONSTRAINT), "sessions", type_="check")
    op.create_check_constraint(
        op.f(STATUS_CONSTRAINT),
        "sessions",
        "status IN ('created', 'in_progress', 'completed', 'cancelled', 'failed')",
    )
    op.create_check_constraint(
        op.f(FAILED_CONSTRAINT),
        "sessions",
        "status <> 'failed' OR api_version = 2",
    )


def downgrade() -> None:
    op.execute("LOCK TABLE sessions IN ACCESS EXCLUSIVE MODE")
    if op.get_bind().scalar(
        sa.text("SELECT EXISTS (SELECT 1 FROM sessions WHERE status = 'failed')")
    ):
        raise RuntimeError("Cannot downgrade while failed interviews exist")
    op.drop_constraint(op.f(FAILED_CONSTRAINT), "sessions", type_="check")
    op.drop_constraint(op.f(STATUS_CONSTRAINT), "sessions", type_="check")
    op.create_check_constraint(
        op.f(STATUS_CONSTRAINT),
        "sessions",
        "status IN ('created', 'in_progress', 'completed', 'cancelled')",
    )
