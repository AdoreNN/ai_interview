"""Add interview attempt balances and reservations."""

import sqlalchemy as sa

from alembic import op

revision = "20261218_0007"
down_revision = "20261218_0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "attempt_balances",
        sa.Column(
            "user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
        ),
        sa.Column("available_pack_credits", sa.Integer(), server_default="0", nullable=False),
        sa.Column("subscription_id", sa.Uuid()),
        sa.Column("unlimited_until", sa.DateTime(timezone=True)),
        sa.CheckConstraint("available_pack_credits >= 0", name="nonnegative_credits"),
        sa.CheckConstraint(
            "(subscription_id IS NULL) = (unlimited_until IS NULL)", name="subscription_period"
        ),
    )
    op.create_table(
        "attempt_reservations",
        sa.Column(
            "session_id",
            sa.Uuid(),
            sa.ForeignKey("sessions.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("source", sa.String(12), nullable=False),
        sa.Column("status", sa.String(12), server_default="reserved", nullable=False),
        sa.Column("charge_kind", sa.String(12)),
        sa.Column("charge_event_id", sa.Uuid()),
        sa.CheckConstraint("source IN ('unlimited', 'free', 'pack')", name="source"),
        sa.CheckConstraint(
            "(status IN ('reserved', 'released') AND charge_event_id IS NULL AND charge_kind IS NULL)"
            " OR (status IN ('spent', 'compensated') AND charge_event_id IS NOT NULL"
            " AND charge_kind IS NOT NULL AND charge_kind IN ('answer', 'final_code'))",
            name="charge_state",
        ),
    )


def downgrade() -> None:
    op.execute("LOCK TABLE attempt_balances, attempt_reservations IN ACCESS EXCLUSIVE MODE")
    if op.get_bind().scalar(
        sa.text(
            "SELECT EXISTS (SELECT 1 FROM attempt_balances) OR EXISTS (SELECT 1 FROM attempt_reservations)"
        )
    ):
        raise RuntimeError("Cannot downgrade while attempt records exist")
    op.drop_table("attempt_reservations")
    op.drop_table("attempt_balances")
