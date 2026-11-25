"""Vehicle history of allocations, and one active card per allocation (US-10, issue #51).

`parking_allocation_vehicles` is the `allocation_vehicles` table of the Parking data model
(#28): which vehicle used an allocation's space from which day to which day, inclusive. On
PostgreSQL an exclusion constraint refuses one vehicle on two spaces on the same day, and a
second one refuses two vehicles in one allocation on the same day; rows of voided
allocations (`voided_at`) are ignored, as in 0004. Existing allocations get their first row
here, so the history is complete from the start.

The card index from 0004, "at most one active or locked card per allocation", becomes "at
most one active card per allocation": a vehicle change with a new card locks the old card,
which keeps the old plate, on the same allocation (DC-51 decision 1,
`docs/decisions/DC-51-us-10-change-vehicle.md`). "At most one active card per vehicle"
is unchanged.
"""

import uuid

import sqlalchemy as sa
from alembic import op

revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None

TABLE = "parking_allocation_vehicles"
VALID_RANGE = "daterange(valid_from, coalesce(valid_to, 'infinity'::date), '[]')"


def upgrade() -> None:
    bind = op.get_bind()
    is_postgres = bind.dialect.name == "postgresql"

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
        sa.Column("allocation_id", sa.Uuid(), nullable=False),
        sa.Column("vehicle_id", sa.Uuid(), nullable=False),
        sa.Column("valid_from", sa.Date(), nullable=False),
        sa.Column("valid_to", sa.Date(), nullable=True),
        sa.Column("changed_by", sa.Text(), nullable=False),
        sa.Column("voided_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id", name=f"pk_{TABLE}"),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{TABLE}_tenant_id_id"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "allocation_id"],
            ["parking_allocations.tenant_id", "parking_allocations.id"],
            name=f"fk_{TABLE}_allocation_parking_allocations",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "vehicle_id"],
            ["directory_vehicles.tenant_id", "directory_vehicles.id"],
            name=f"fk_{TABLE}_vehicle_directory_vehicles",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint("valid_to IS NULL OR valid_to >= valid_from", name=f"ck_{TABLE}_dates"),
        sa.CheckConstraint(
            "changed_by = trim(changed_by) AND changed_by <> ''", name=f"ck_{TABLE}_changed_by"
        ),
    )
    op.create_index(f"ix_{TABLE}_allocation_id", TABLE, ["allocation_id", "valid_from"])
    op.create_index(f"ix_{TABLE}_vehicle_id", TABLE, ["vehicle_id"])

    _backfill(bind, is_postgres)

    if is_postgres:
        for column in ("vehicle_id", "allocation_id"):
            op.execute(
                f"ALTER TABLE {TABLE} ADD CONSTRAINT ex_{TABLE}_{column}_dates "
                f"EXCLUDE USING gist ({column} WITH =, {VALID_RANGE} WITH &&) "
                f"WHERE (voided_at IS NULL)"
            )
        op.execute(f"ALTER TABLE {TABLE} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {TABLE} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_isolation ON {TABLE} "
            f"USING (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid) "
            f"WITH CHECK (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)"
        )

    op.drop_index("uq_parking_cards_allocation_id_current", table_name="parking_cards")
    op.create_index(
        "uq_parking_cards_allocation_id_active",
        "parking_cards",
        ["allocation_id"],
        unique=True,
        postgresql_where=sa.text("status = 'active'"),
        sqlite_where=sa.text("status = 'active'"),
    )


def _backfill(bind, is_postgres: bool) -> None:
    """One row per existing allocation: its vehicle for its whole period.

    `parking_allocations` forces row-level security, which also binds the table owner the
    migration runs as. It is lifted for this one read, inside the migration's transaction.
    """
    if is_postgres:
        op.execute("ALTER TABLE parking_allocations NO FORCE ROW LEVEL SECURITY")
    rows = bind.execute(
        sa.text(
            "SELECT tenant_id, id, vehicle_id, start_date, end_date, voided_at,"
            " coalesce(approved_by, created_by) FROM parking_allocations"
        )
    ).all()
    if is_postgres:
        op.execute("ALTER TABLE parking_allocations FORCE ROW LEVEL SECURITY")
    if not rows:
        return
    table = sa.table(
        TABLE,
        sa.column("id", sa.Uuid()),
        sa.column("tenant_id", sa.Uuid()),
        sa.column("allocation_id", sa.Uuid()),
        sa.column("vehicle_id", sa.Uuid()),
        sa.column("valid_from", sa.Date()),
        sa.column("valid_to", sa.Date()),
        sa.column("changed_by", sa.Text()),
        sa.column("voided_at", sa.DateTime(timezone=True)),
    )
    op.bulk_insert(
        table,
        [
            {
                "id": uuid.uuid4(),
                "tenant_id": tenant_id,
                "allocation_id": allocation_id,
                "vehicle_id": vehicle_id,
                "valid_from": start,
                "valid_to": end,
                "changed_by": (actor or "system").strip() or "system",
                "voided_at": voided_at,
            }
            for tenant_id, allocation_id, vehicle_id, start, end, voided_at, actor in rows
        ],
    )


def downgrade() -> None:
    # Fails if an allocation has a locked card next to its active one (a vehicle change
    # with a new card): the 0004 index does not allow that. Retire the old card first.
    op.drop_index("uq_parking_cards_allocation_id_active", table_name="parking_cards")
    op.create_index(
        "uq_parking_cards_allocation_id_current",
        "parking_cards",
        ["allocation_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('active', 'locked')"),
        sqlite_where=sa.text("status IN ('active', 'locked')"),
    )
    op.drop_table(TABLE)
