"""Create parking zones, spaces, allocations and cards (issue #28).

On PostgreSQL this also enables `btree_gist`, adds the exclusion constraints that refuse
double booking a space or a vehicle, and turns on row-level security by `tenant_id`.
Members, vehicles and companies are Directory rows (`ON DELETE RESTRICT`).
On Azure, `btree_gist` must be allow-listed in `azure.extensions` before this runs.
"""

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

TABLES = ("parking_zones", "parking_spaces", "parking_allocations", "parking_cards")
ALLOCATION_RANGE = "daterange(start_date, coalesce(end_date, 'infinity'::date), '[]')"


def _audit_columns() -> list[sa.Column]:
    return [
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("created_by", sa.Text(), server_default="system", nullable=False),
    ]


def upgrade() -> None:
    is_postgres = op.get_bind().dialect.name == "postgresql"
    if is_postgres:
        op.execute("CREATE EXTENSION IF NOT EXISTS btree_gist WITH SCHEMA public")

    op.create_table(
        "parking_zones",
        *_audit_columns(),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("vehicle_type", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), server_default="active", nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_parking_zones"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_parking_zones_tenant_id_id"),
        sa.CheckConstraint(
            "vehicle_type IN ('car', 'scooter')", name="ck_parking_zones_vehicle_type"
        ),
        sa.CheckConstraint("status IN ('active', 'inactive')", name="ck_parking_zones_status"),
        sa.CheckConstraint(
            "name = trim(name) AND name <> ''", name="ck_parking_zones_name_trimmed"
        ),
    )
    op.create_index(
        "uq_parking_zones_tenant_id_name",
        "parking_zones",
        ["tenant_id", sa.text("lower(name)")],
        unique=True,
    )

    op.create_table(
        "parking_spaces",
        *_audit_columns(),
        sa.Column("zone_id", sa.Uuid(), nullable=False),
        sa.Column("number", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), server_default="active", nullable=False),
        sa.Column("disabled_reason", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_parking_spaces"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_parking_spaces_tenant_id_id"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "zone_id"],
            ["parking_zones.tenant_id", "parking_zones.id"],
            name="fk_parking_spaces_tenant_id_parking_zones",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint("status IN ('active', 'disabled')", name="ck_parking_spaces_status"),
        sa.CheckConstraint(
            "number = trim(number) AND number <> ''", name="ck_parking_spaces_number_trimmed"
        ),
        sa.CheckConstraint(
            "status = 'active' OR (disabled_reason IS NOT NULL AND trim(disabled_reason) <> '')",
            name="ck_parking_spaces_disabled_reason",
        ),
    )
    op.create_index(
        "uq_parking_spaces_zone_id_number",
        "parking_spaces",
        ["tenant_id", "zone_id", sa.text("lower(number)")],
        unique=True,
    )

    op.create_table(
        "parking_allocations",
        *_audit_columns(),
        sa.Column("space_id", sa.Uuid(), nullable=False),
        sa.Column("member_id", sa.Uuid(), nullable=False),
        sa.Column("vehicle_id", sa.Uuid(), nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("start_date", sa.Date(), nullable=False),
        sa.Column("end_date", sa.Date(), nullable=True),
        sa.Column("end_reason", sa.Text(), nullable=True),
        sa.Column("source_request_id", sa.Uuid(), nullable=True),
        sa.Column("approved_by", sa.Text(), nullable=True),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ended_processed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("voided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("voided_reason", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_parking_allocations"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_parking_allocations_tenant_id_id"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "space_id"],
            ["parking_spaces.tenant_id", "parking_spaces.id"],
            name="fk_parking_allocations_tenant_id_parking_spaces",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "member_id"],
            ["directory_members.tenant_id", "directory_members.id"],
            name="fk_parking_allocations_member_directory_members",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "vehicle_id"],
            ["directory_vehicles.tenant_id", "directory_vehicles.id"],
            name="fk_parking_allocations_vehicle_directory_vehicles",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "company_id"],
            ["directory_companies.tenant_id", "directory_companies.id"],
            name="fk_parking_allocations_company_directory_companies",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "end_date IS NULL OR end_date >= start_date", name="ck_parking_allocations_dates"
        ),
        sa.CheckConstraint(
            "voided_at IS NULL OR (voided_reason IS NOT NULL AND trim(voided_reason) <> '')",
            name="ck_parking_allocations_voided_reason",
        ),
    )
    op.create_index("ix_parking_allocations_space_id", "parking_allocations", ["space_id"])
    op.create_index("ix_parking_allocations_vehicle_id", "parking_allocations", ["vehicle_id"])
    op.create_index("ix_parking_allocations_member_id", "parking_allocations", ["member_id"])
    if is_postgres:
        for column in ("space_id", "vehicle_id"):
            op.execute(
                f"ALTER TABLE parking_allocations "
                f"ADD CONSTRAINT ex_parking_allocations_{column}_dates "
                f"EXCLUDE USING gist ({column} WITH =, {ALLOCATION_RANGE} WITH &&) "
                f"WHERE (voided_at IS NULL)"
            )

    op.create_table(
        "parking_cards",
        *_audit_columns(),
        sa.Column("code", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), server_default="in_stock", nullable=False),
        sa.Column("allocation_id", sa.Uuid(), nullable=True),
        sa.Column("vehicle_id", sa.Uuid(), nullable=True),
        sa.Column("issued_on", sa.Date(), nullable=True),
        sa.Column("warranty_ends_on", sa.Date(), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_parking_cards"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_parking_cards_tenant_id_id"),
        sa.UniqueConstraint("tenant_id", "code", name="uq_parking_cards_tenant_id_code"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "allocation_id"],
            ["parking_allocations.tenant_id", "parking_allocations.id"],
            name="fk_parking_cards_tenant_id_parking_allocations",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "vehicle_id"],
            ["directory_vehicles.tenant_id", "directory_vehicles.id"],
            name="fk_parking_cards_vehicle_directory_vehicles",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "status IN ('in_stock', 'active', 'locked', 'lost', 'damaged', 'retired')",
            name="ck_parking_cards_status",
        ),
        sa.CheckConstraint(
            "code = upper(trim(code)) AND code <> ''", name="ck_parking_cards_code_normalised"
        ),
        sa.CheckConstraint(
            "(status = 'in_stock' AND allocation_id IS NULL AND vehicle_id IS NULL)"
            " OR (status IN ('active', 'locked', 'lost', 'damaged')"
            " AND allocation_id IS NOT NULL AND vehicle_id IS NOT NULL)"
            " OR status = 'retired'",
            name="ck_parking_cards_links",
        ),
        sa.CheckConstraint(
            "warranty_ends_on IS NULL OR issued_on IS NOT NULL",
            name="ck_parking_cards_warranty_needs_issue",
        ),
    )
    op.create_index(
        "uq_parking_cards_allocation_id_current",
        "parking_cards",
        ["allocation_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('active', 'locked')"),
        sqlite_where=sa.text("status IN ('active', 'locked')"),
    )
    op.create_index(
        "uq_parking_cards_vehicle_id_active",
        "parking_cards",
        ["vehicle_id"],
        unique=True,
        postgresql_where=sa.text("status = 'active'"),
        sqlite_where=sa.text("status = 'active'"),
    )

    if is_postgres:
        for table in TABLES:
            op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
            op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
            op.execute(
                f"CREATE POLICY tenant_isolation ON {table} "
                f"USING (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid) "
                f"WITH CHECK (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)"
            )


def downgrade() -> None:
    # btree_gist is left installed: other schemas or tables may use it.
    for table in reversed(TABLES):
        op.drop_table(table)
