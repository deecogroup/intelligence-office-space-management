"""Capacity-only zones (DC-70).

`parking_zones.capacity_only`: staff manage the zone by its number of places, not space by
space (a scooter zone of 50, say). The zone still keeps one numbered space per place, which
the code adds, blocks or removes when the capacity changes, so registrations, overlap rules,
holds and the waitlist work as before. False for every zone until now.
"""

import sqlalchemy as sa
from alembic import op

revision = "0033"
down_revision = "0032"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "parking_zones",
        sa.Column("capacity_only", sa.Boolean(), server_default=sa.false(), nullable=False),
    )


def downgrade() -> None:
    op.drop_column("parking_zones", "capacity_only")
