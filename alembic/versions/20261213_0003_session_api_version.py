"""Keep MVP sessions on v1 during the v2 rollout."""

import sqlalchemy as sa
from alembic import op

revision = "20261213_0003"
down_revision = "20261002_0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Existing rows and inserts from a still-running MVP instance both belong to v1.
    op.add_column(
        "sessions",
        sa.Column(
            "api_version",
            sa.SmallInteger(),
            sa.CheckConstraint("api_version IN (1, 2)", name="api_version"),
            nullable=False,
            server_default="1",
        ),
    )


def downgrade() -> None:
    # Prevent a concurrent v2 insert between the check and dropping the discriminator.
    op.execute("LOCK TABLE sessions IN ACCESS EXCLUSIVE MODE")
    if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT 1 FROM sessions WHERE api_version <> 1)")):
        raise RuntimeError("Cannot downgrade while v2 sessions exist")
    op.drop_column("sessions", "api_version")
