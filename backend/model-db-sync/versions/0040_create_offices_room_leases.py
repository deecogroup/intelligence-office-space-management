"""Room leases (DC-77) and company space limits taken from them.

- `offices_room_leases`: a room leased to a Directory company, a whole private office or seats
  in a cowork room, with the fees, parking and deposit copied when it was made. Ended by its
  last day or voided before it starts; never deleted (rooms and companies are RESTRICT).
- `directory_companies.space_limit_from_leases`: set while a company leases a room; its car
  and scooter space limits are then the sum of its running leases' parking.
- Forced row-level security by `tenant_id` on PostgreSQL for the new table.

Revision ID: 0040
Revises: 0039
Create Date: 2026-12-03
"""

import sqlalchemy as sa
from alembic import op

revision = "0040"
down_revision = "0039"
branch_labels = None
depends_on = None

TABLE = "offices_room_leases"


def upgrade() -> None:
    op.add_column(
        "directory_companies",
        sa.Column(
            "space_limit_from_leases", sa.Boolean(), server_default=sa.false(), nullable=False
        ),
    )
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
        sa.Column("room_id", sa.Uuid(), nullable=False),
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("seats", sa.Integer(), nullable=True),
        sa.Column("car_parking", sa.Integer(), server_default="0", nullable=False),
        sa.Column("scooter_parking", sa.Integer(), server_default="0", nullable=False),
        sa.Column("monthly_fee", sa.BigInteger(), nullable=False),
        sa.Column("seat_fee", sa.BigInteger(), nullable=True),
        sa.Column("service_fee", sa.BigInteger(), nullable=True),
        sa.Column("deposit", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("deposit_received_on", sa.Date(), nullable=True),
        sa.Column("deposit_returned_on", sa.Date(), nullable=True),
        sa.Column("start_date", sa.Date(), nullable=False),
        sa.Column("end_date", sa.Date(), nullable=True),
        sa.Column("status", sa.Text(), server_default="active", nullable=False),
        sa.Column("voided_reason", sa.Text(), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_offices_room_leases"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_offices_room_leases_tenant_id_id"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "room_id"],
            ["offices_rooms.tenant_id", "offices_rooms.id"],
            name="fk_offices_room_leases_room",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "company_id"],
            ["directory_companies.tenant_id", "directory_companies.id"],
            name="fk_offices_room_leases_company",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "kind IN ('private_office', 'cowork')", name="ck_offices_room_leases_kind"
        ),
        sa.CheckConstraint("status IN ('active', 'voided')", name="ck_offices_room_leases_status"),
        sa.CheckConstraint(
            "(kind = 'private_office' AND seats IS NULL) OR (kind = 'cowork' AND seats >= 1)",
            name="ck_offices_room_leases_seats",
        ),
        sa.CheckConstraint(
            "car_parking >= 0 AND scooter_parking >= 0", name="ck_offices_room_leases_parking"
        ),
        sa.CheckConstraint(
            "monthly_fee >= 0 AND (service_fee IS NULL OR service_fee >= 0) AND deposit >= 0",
            name="ck_offices_room_leases_money",
        ),
        sa.CheckConstraint(
            "end_date IS NULL OR end_date >= start_date", name="ck_offices_room_leases_dates"
        ),
        sa.CheckConstraint(
            "deposit_returned_on IS NULL OR (deposit_received_on IS NOT NULL "
            "AND deposit_returned_on >= deposit_received_on)",
            name="ck_offices_room_leases_deposit_dates",
        ),
    )
    op.create_index("ix_offices_room_leases_room", TABLE, ["tenant_id", "room_id"])
    op.create_index("ix_offices_room_leases_company", TABLE, ["tenant_id", "company_id"])
    if op.get_bind().dialect.name == "postgresql":
        op.execute(f"ALTER TABLE {TABLE} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {TABLE} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_isolation ON {TABLE} "
            f"USING (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid) "
            f"WITH CHECK (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)"
        )


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.execute(f"DROP POLICY IF EXISTS tenant_isolation ON {TABLE}")
    op.drop_index("ix_offices_room_leases_company", table_name=TABLE)
    op.drop_index("ix_offices_room_leases_room", table_name=TABLE)
    op.drop_table(TABLE)
    with op.batch_alter_table("directory_companies") as batch:
        batch.drop_column("space_limit_from_leases")
