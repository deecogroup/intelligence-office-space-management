"""Create parking card replacements (issue #65, US-23 replace a lost or damaged card).

One row per replaced card: the old and new card, the vehicle and company, the reason, and
the fee line the month-end notice (US-20) picks up. Follows 0004, 0007 and 0008: composite foreign
keys that include `tenant_id`, and forced row-level security by `tenant_id` on PostgreSQL.
"""

import sqlalchemy as sa
from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None

TABLE = "parking_card_replacements"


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
        sa.Column("old_card_id", sa.Uuid(), nullable=False),
        sa.Column("new_card_id", sa.Uuid(), nullable=False),
        sa.Column("allocation_id", sa.Uuid(), nullable=False),
        sa.Column("vehicle_id", sa.Uuid(), nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("under_warranty", sa.Boolean(), nullable=False),
        sa.Column("fee_amount", sa.Integer(), nullable=False),
        sa.Column("vat_rate_percent", sa.Integer(), nullable=False),
        sa.Column("vat_amount", sa.Integer(), nullable=False),
        sa.Column("total_amount", sa.Integer(), nullable=False),
        sa.Column("billing_month", sa.Date(), nullable=False),
        sa.Column("replaced_on", sa.Date(), nullable=False),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("source_request_id", sa.Uuid(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=f"pk_{TABLE}"),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{TABLE}_tenant_id_id"),
        sa.UniqueConstraint("tenant_id", "old_card_id", name=f"uq_{TABLE}_tenant_id_old_card_id"),
        sa.UniqueConstraint("tenant_id", "new_card_id", name=f"uq_{TABLE}_tenant_id_new_card_id"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "old_card_id"],
            ["parking_cards.tenant_id", "parking_cards.id"],
            name="fk_parking_card_replacements_old_card_parking_cards",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "new_card_id"],
            ["parking_cards.tenant_id", "parking_cards.id"],
            name="fk_parking_card_replacements_new_card_parking_cards",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "allocation_id"],
            ["parking_allocations.tenant_id", "parking_allocations.id"],
            name="fk_parking_card_replacements_allocation_parking_allocations",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "vehicle_id"],
            ["directory_vehicles.tenant_id", "directory_vehicles.id"],
            name="fk_parking_card_replacements_vehicle_directory_vehicles",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "company_id"],
            ["directory_companies.tenant_id", "directory_companies.id"],
            name="fk_parking_card_replacements_company_directory_companies",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "reason IN ('lost', 'damaged', 'chip_fault')", name=f"ck_{TABLE}_reason"
        ),
        sa.CheckConstraint("old_card_id <> new_card_id", name=f"ck_{TABLE}_different_cards"),
        sa.CheckConstraint(
            "fee_amount >= 0 AND vat_amount >= 0 AND vat_rate_percent >= 0"
            " AND total_amount = fee_amount + vat_amount",
            name=f"ck_{TABLE}_amounts",
        ),
        sa.CheckConstraint(
            "NOT under_warranty OR (reason = 'chip_fault' AND total_amount = 0)",
            name=f"ck_{TABLE}_warranty_is_free",
        ),
        sa.CheckConstraint("note IS NULL OR trim(note) <> ''", name=f"ck_{TABLE}_note_not_blank"),
    )
    op.create_index("ix_parking_card_replacements_vehicle_id", TABLE, ["vehicle_id", "replaced_on"])
    op.create_index("ix_parking_card_replacements_billing_month", TABLE, ["billing_month"])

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
