"""Hold a freed space for the waitlist (US-09 #50) and per-tenant Parking settings.

- `parking_space_holds`: a space held for one waitlist entry from `held_from` until
  `expires_at`. One active hold (`offered` or `confirmed`) per space and per entry, by
  partial unique indexes. `converted` links the allocation staff approved.
- `parking_settings`: one row per tenant; `offer_hold_days` is the days a customer has to
  confirm (BeBee to decide, 3 when there is no row).
- Forced row-level security by `tenant_id` on PostgreSQL, like the other Parking tables.

Revision ID: 0026
Revises: 0025
Create Date: 2026-11-28
"""

import sqlalchemy as sa
from alembic import op

revision = "0026"
down_revision = "0025"
branch_labels = None
depends_on = None

HOLDS = "parking_space_holds"
SETTINGS = "parking_settings"
ACTIVE = "status IN ('offered', 'confirmed')"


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
        HOLDS,
        *_tenant_columns(),
        sa.Column("space_id", sa.Uuid(), nullable=False),
        sa.Column("waitlist_entry_id", sa.Uuid(), nullable=False),
        sa.Column("held_from", sa.Date(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.Text(), nullable=False, server_default="offered"),
        sa.Column("status_reason", sa.Text(), nullable=True),
        sa.Column("allocation_id", sa.Uuid(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_parking_space_holds_tenant_id_id"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "space_id"],
            ["parking_spaces.tenant_id", "parking_spaces.id"],
            name="fk_parking_space_holds_space",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "waitlist_entry_id"],
            ["parking_waitlist_entries.tenant_id", "parking_waitlist_entries.id"],
            name="fk_parking_space_holds_waitlist_entry",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "allocation_id"],
            ["parking_allocations.tenant_id", "parking_allocations.id"],
            name="fk_parking_space_holds_allocation",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "status IN ('offered', 'confirmed', 'converted', 'expired', 'declined', 'released')",
            name="status",
        ),
        sa.CheckConstraint(
            "status NOT IN ('declined', 'released') OR"
            " (status_reason IS NOT NULL AND trim(status_reason) <> '')",
            name="ended_needs_reason",
        ),
        sa.CheckConstraint(
            "(status = 'converted') = (allocation_id IS NOT NULL)", name="converted_allocation"
        ),
    )
    op.create_index("ix_parking_space_holds_expires_at", HOLDS, ["expires_at"])
    for name, columns in (
        ("uq_parking_space_holds_space_active", ["tenant_id", "space_id"]),
        ("uq_parking_space_holds_entry_active", ["tenant_id", "waitlist_entry_id"]),
    ):
        op.create_index(
            name,
            HOLDS,
            columns,
            unique=True,
            postgresql_where=sa.text(ACTIVE),
            sqlite_where=sa.text(ACTIVE),
        )

    op.create_table(
        SETTINGS,
        *_tenant_columns(),
        sa.Column("offer_hold_days", sa.Integer(), nullable=False, server_default="3"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", name="uq_parking_settings_tenant_id"),
        sa.CheckConstraint("offer_hold_days BETWEEN 1 AND 30", name="offer_hold_days"),
    )

    if op.get_bind().dialect.name == "postgresql":
        for table in (HOLDS, SETTINGS):
            op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
            op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
            op.execute(
                f"CREATE POLICY tenant_isolation ON {table} "
                f"USING (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid) "
                f"WITH CHECK (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)"
            )


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        for table in (HOLDS, SETTINGS):
            op.execute(f"DROP POLICY IF EXISTS tenant_isolation ON {table}")
    op.drop_table(SETTINGS)
    for name in (
        "uq_parking_space_holds_entry_active",
        "uq_parking_space_holds_space_active",
        "ix_parking_space_holds_expires_at",
    ):
        op.drop_index(name, table_name=HOLDS)
    op.drop_table(HOLDS)
