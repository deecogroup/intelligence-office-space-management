"""Create parking card events (issue #64, US-22 manage parking cards).

Follows 0004: composite foreign keys that include `tenant_id`, and forced row-level
security by `tenant_id` on PostgreSQL.
"""

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None

TABLE = "parking_card_events"
STATUSES = "('in_stock', 'active', 'locked', 'lost', 'damaged', 'retired')"


def upgrade() -> None:
    op.create_table(
        TABLE,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("created_by", sa.Text(), server_default="system", nullable=False),
        sa.Column("card_id", sa.Uuid(), nullable=False),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column("from_status", sa.Text(), nullable=True),
        sa.Column("to_status", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("allocation_id", sa.Uuid(), nullable=True),
        sa.Column("vehicle_id", sa.Uuid(), nullable=True),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=f"pk_{TABLE}"),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{TABLE}_tenant_id_id"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "card_id"],
            ["parking_cards.tenant_id", "parking_cards.id"],
            name="fk_parking_card_events_card_parking_cards",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "allocation_id"],
            ["parking_allocations.tenant_id", "parking_allocations.id"],
            name="fk_parking_card_events_allocation_parking_allocations",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "vehicle_id"],
            ["directory_vehicles.tenant_id", "directory_vehicles.id"],
            name="fk_parking_card_events_vehicle_directory_vehicles",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(f"to_status IN {STATUSES}", name=f"ck_{TABLE}_to_status"),
        sa.CheckConstraint(
            f"from_status IS NULL OR from_status IN {STATUSES}", name=f"ck_{TABLE}_from_status"
        ),
        sa.CheckConstraint(
            "reason IS NULL OR trim(reason) <> ''", name=f"ck_{TABLE}_reason_not_blank"
        ),
    )
    op.create_index("ix_parking_card_events_card_id", TABLE, ["card_id", "occurred_at"])

    if op.get_bind().dialect.name == "postgresql":
        op.execute(f"ALTER TABLE {TABLE} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {TABLE} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_isolation ON {TABLE} "
            f"USING (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid) "
            f"WITH CHECK (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)"
        )


def downgrade() -> None:
    op.drop_table(TABLE)
