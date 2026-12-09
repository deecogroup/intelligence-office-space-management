"""Office spaces (DC-75): floors, floor plan images and rooms.

- `offices_floors`: a floor of the building, unique name per tenant.
- `offices_floor_plans`: the floor's current plan image (bytes in the row), one per floor;
  removed with its floor.
- `offices_rooms`: a private office or cowork room on a floor, with its seats, parking, area,
  fees and its outline on the plan (fractions of the image size, JSON).
- Forced row-level security by `tenant_id` on PostgreSQL, like the other modules' tables.

Revision ID: 0038
Revises: 0036
Create Date: 2026-12-03
"""

import sqlalchemy as sa
from alembic import op

revision = "0038"
down_revision = "0036"
branch_labels = None
depends_on = None

FLOORS = "offices_floors"
PLANS = "offices_floor_plans"
ROOMS = "offices_rooms"
TABLES = (FLOORS, PLANS, ROOMS)


def _tenant_columns() -> list[sa.Column]:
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
    op.create_table(
        FLOORS,
        *_tenant_columns(),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("sort_order", sa.Integer(), server_default="0", nullable=False),
        sa.Column("status", sa.Text(), server_default="active", nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_offices_floors"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_offices_floors_tenant_id_id"),
        sa.UniqueConstraint("tenant_id", "name", name="uq_offices_floors_tenant_id_name"),
        sa.CheckConstraint("status IN ('active', 'inactive')", name="ck_offices_floors_status"),
    )
    op.create_table(
        PLANS,
        *_tenant_columns(),
        sa.Column("floor_id", sa.Uuid(), nullable=False),
        sa.Column("content_type", sa.Text(), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("width", sa.Integer(), nullable=False),
        sa.Column("height", sa.Integer(), nullable=False),
        sa.Column("data", sa.LargeBinary(), nullable=False),
        sa.Column("uploaded_by", sa.Text(), nullable=False),
        sa.Column("uploaded_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_offices_floor_plans"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_offices_floor_plans_tenant_id_id"),
        sa.UniqueConstraint(
            "tenant_id", "floor_id", name="uq_offices_floor_plans_tenant_id_floor_id"
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "floor_id"],
            ["offices_floors.tenant_id", "offices_floors.id"],
            name="fk_offices_floor_plans_tenant_id_offices_floors",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            "content_type IN ('image/png', 'image/jpeg', 'image/webp')",
            name="ck_offices_floor_plans_content_type",
        ),
        sa.CheckConstraint("width > 0 AND height > 0", name="ck_offices_floor_plans_size_positive"),
    )
    op.create_table(
        ROOMS,
        *_tenant_columns(),
        sa.Column("floor_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("max_seats", sa.Integer(), nullable=False),
        sa.Column("car_parking", sa.Integer(), server_default="0", nullable=False),
        sa.Column("scooter_parking", sa.Integer(), server_default="0", nullable=False),
        sa.Column("area_m2", sa.Numeric(8, 2), nullable=False),
        sa.Column("monthly_fee", sa.BigInteger(), nullable=False),
        sa.Column("service_fee_per_m2", sa.BigInteger(), nullable=True),
        sa.Column("deposit_months", sa.Integer(), server_default="2", nullable=False),
        sa.Column("features", sa.JSON(), nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("outline", sa.JSON(), nullable=True),
        sa.Column("outline_source", sa.Text(), nullable=True),
        sa.Column("outline_to_check", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("status", sa.Text(), server_default="active", nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_offices_rooms"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_offices_rooms_tenant_id_id"),
        sa.UniqueConstraint(
            "tenant_id", "floor_id", "name", name="uq_offices_rooms_tenant_id_floor_id_name"
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "floor_id"],
            ["offices_floors.tenant_id", "offices_floors.id"],
            name="fk_offices_rooms_tenant_id_offices_floors",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint("kind IN ('private_office', 'cowork')", name="ck_offices_rooms_kind"),
        sa.CheckConstraint("status IN ('active', 'inactive')", name="ck_offices_rooms_status"),
        sa.CheckConstraint(
            "outline_source IS NULL OR outline_source IN ('ai', 'staff')",
            name="ck_offices_rooms_outline_source",
        ),
        sa.CheckConstraint("max_seats > 0", name="ck_offices_rooms_max_seats_positive"),
        sa.CheckConstraint(
            "car_parking >= 0 AND scooter_parking >= 0", name="ck_offices_rooms_parking"
        ),
        sa.CheckConstraint("area_m2 > 0", name="ck_offices_rooms_area_positive"),
        sa.CheckConstraint("monthly_fee >= 0", name="ck_offices_rooms_monthly_fee"),
        sa.CheckConstraint(
            "service_fee_per_m2 IS NULL OR (service_fee_per_m2 >= 0 AND kind = 'private_office')",
            name="ck_offices_rooms_service_fee",
        ),
        sa.CheckConstraint(
            "deposit_months BETWEEN 0 AND 12", name="ck_offices_rooms_deposit_months"
        ),
    )
    if op.get_bind().dialect.name == "postgresql":
        for table in TABLES:
            op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
            op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
            op.execute(
                f"CREATE POLICY tenant_isolation ON {table} "
                f"USING (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid) "
                f"WITH CHECK (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)"
            )


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        for table in TABLES:
            op.execute(f"DROP POLICY IF EXISTS tenant_isolation ON {table}")
    for table in reversed(TABLES):
        op.drop_table(table)
