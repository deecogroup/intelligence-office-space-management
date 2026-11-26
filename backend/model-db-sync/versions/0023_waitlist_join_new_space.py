"""Join the waitlist for a new space (US-08 #49), on the table from 0021 (US-11).

- `parking_waitlist_entries.plate`: the normalised plate a new-space customer gave, often
  not a Directory vehicle yet; a foreign key for `vehicle_id` to Directory's vehicles.
- Partial unique indexes keep one active `new` entry per company, type and plate; per member
  and type while the plate is unknown; and per request. Swap entries (US-11) are not
  covered: `join_swap_waitlist` keeps one per allocation and type.
- Forced row-level security by `tenant_id` on PostgreSQL, like the other Parking tables
  (0021 created the table without it).
- `requests.waitlist_entry_id`: the entry a request joined or found (a customer already
  waiting who writes again in a new thread points at the same entry). A plain uuid, like
  the request's Directory ids.
"""

import sqlalchemy as sa
from alembic import op

revision = "0023"
down_revision = "0022"
branch_labels = None
depends_on = None

TABLE = "parking_waitlist_entries"
ACTIVE_NEW = "kind = 'new' AND status IN ('waiting', 'offered')"
INDEXES = {
    "uq_parking_waitlist_entries_company_plate_active": (
        ["tenant_id", "company_id", "vehicle_type", "plate"],
        f"{ACTIVE_NEW} AND plate IS NOT NULL",
    ),
    "uq_parking_waitlist_entries_member_no_plate_active": (
        ["tenant_id", "member_id", "vehicle_type"],
        f"{ACTIVE_NEW} AND plate IS NULL",
    ),
    "uq_parking_waitlist_entries_request_active": (
        ["tenant_id", "request_id"],
        f"{ACTIVE_NEW} AND request_id IS NOT NULL",
    ),
}


def upgrade() -> None:
    with op.batch_alter_table(TABLE) as batch:
        batch.add_column(sa.Column("plate", sa.Text(), nullable=True))
        batch.create_check_constraint(
            f"ck_{TABLE}_plate", "plate IS NULL OR (plate = trim(plate) AND plate <> '')"
        )
        batch.create_foreign_key(
            "fk_parking_waitlist_entries_vehicle_directory_vehicles",
            "directory_vehicles",
            ["tenant_id", "vehicle_id"],
            ["tenant_id", "id"],
            ondelete="RESTRICT",
        )
    for name, (columns, condition) in INDEXES.items():
        op.create_index(
            name,
            TABLE,
            columns,
            unique=True,
            postgresql_where=sa.text(condition),
            sqlite_where=sa.text(condition),
        )

    if op.get_bind().dialect.name == "postgresql":
        op.execute(f"ALTER TABLE {TABLE} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {TABLE} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_isolation ON {TABLE} "
            f"USING (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid) "
            f"WITH CHECK (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)"
        )

    with op.batch_alter_table("requests") as batch:
        batch.add_column(sa.Column("waitlist_entry_id", sa.Uuid(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("requests") as batch:
        batch.drop_column("waitlist_entry_id")

    if op.get_bind().dialect.name == "postgresql":
        op.execute(f"DROP POLICY IF EXISTS tenant_isolation ON {TABLE}")
        op.execute(f"ALTER TABLE {TABLE} NO FORCE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {TABLE} DISABLE ROW LEVEL SECURITY")

    for name in INDEXES:
        op.drop_index(name, table_name=TABLE)
    with op.batch_alter_table(TABLE) as batch:
        batch.drop_constraint(
            "fk_parking_waitlist_entries_vehicle_directory_vehicles", "foreignkey"
        )
        batch.drop_constraint(f"ck_{TABLE}_plate", "check")
        batch.drop_column("plate")
