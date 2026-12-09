"""One waitlist entry per vehicle of a request (US-08 follow-up, DC-81).

- `parking_waitlist_entries.request_vehicle`: the entry's number among its request's entries
  of the same vehicle type (1 for an entry with no request, and for every entry until now).
- The partial unique index "one active new entry per request" becomes one per request,
  vehicle type and number; "per member and type while the plate is unknown" also takes the
  number, so two scooters of one request with no plates yet wait together. One per company,
  type and plate stays.
- `request_waitlist_entries`: the entries a request joined or found (a customer already
  waiting who writes again in a new thread links to the same entry). Replaces
  `requests.waitlist_entry_id`, which held one; its values are copied over. Plain entry
  ids, like the request's Directory ids. Unique `(tenant_id, id)` and forced row-level
  security by `tenant_id` on PostgreSQL, as 0006.

Downgrade keeps each request's newest link, and fails if a request has several active
entries of one type (the old index allows one).
"""

import uuid

import sqlalchemy as sa
from alembic import op

revision = "0032"
down_revision = "0031"
branch_labels = None
depends_on = None

ENTRIES = "parking_waitlist_entries"
LINKS = "request_waitlist_entries"
ACTIVE_NEW = "kind = 'new' AND status IN ('waiting', 'offered')"

OLD_INDEXES = {
    f"uq_{ENTRIES}_member_no_plate_active": (
        ["tenant_id", "member_id", "vehicle_type"],
        f"{ACTIVE_NEW} AND plate IS NULL",
    ),
    f"uq_{ENTRIES}_request_active": (
        ["tenant_id", "request_id"],
        f"{ACTIVE_NEW} AND request_id IS NOT NULL",
    ),
}
NEW_INDEXES = {
    f"uq_{ENTRIES}_member_no_plate_active": (
        ["tenant_id", "member_id", "vehicle_type", "request_vehicle"],
        f"{ACTIVE_NEW} AND plate IS NULL",
    ),
    f"uq_{ENTRIES}_request_vehicle_active": (
        ["tenant_id", "request_id", "vehicle_type", "request_vehicle"],
        f"{ACTIVE_NEW} AND request_id IS NOT NULL",
    ),
}
# Partial indexes SQLite's batch mode would lose when it rebuilds the table.
KEPT_INDEX = (
    f"uq_{ENTRIES}_company_plate_active",
    ["tenant_id", "company_id", "vehicle_type", "plate"],
    f"{ACTIVE_NEW} AND plate IS NOT NULL",
)


def _create(indexes: dict[str, tuple[list[str], str]]) -> None:
    for name, (columns, condition) in indexes.items():
        op.create_index(
            name,
            ENTRIES,
            columns,
            unique=True,
            postgresql_where=sa.text(condition),
            sqlite_where=sa.text(condition),
        )


def _drop(indexes: dict[str, tuple[list[str], str]]) -> None:
    for name in indexes:
        op.drop_index(name, table_name=ENTRIES)


def upgrade() -> None:
    _drop(OLD_INDEXES)
    op.drop_index(KEPT_INDEX[0], table_name=ENTRIES)
    with op.batch_alter_table(ENTRIES) as batch:
        batch.add_column(
            sa.Column("request_vehicle", sa.SmallInteger(), server_default="1", nullable=False)
        )
        batch.create_check_constraint(f"ck_{ENTRIES}_request_vehicle", "request_vehicle >= 1")
    _create(NEW_INDEXES)
    _create({KEPT_INDEX[0]: (KEPT_INDEX[1], KEPT_INDEX[2])})

    op.create_table(
        LINKS,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("created_by", sa.Text(), server_default="system", nullable=False),
        sa.Column("request_id", sa.Uuid(), nullable=False),
        sa.Column("entry_id", sa.Uuid(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=f"pk_{LINKS}"),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{LINKS}_tenant_id_id"),
        sa.UniqueConstraint(
            "tenant_id", "request_id", "entry_id", name=f"uq_{LINKS}_tenant_id_request_id_entry_id"
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "request_id"],
            ["requests.tenant_id", "requests.id"],
            name=f"fk_{LINKS}_tenant_id_requests",
            ondelete="RESTRICT",
        ),
    )
    op.create_index(f"ix_{LINKS}_request_id", LINKS, ["request_id"])
    op.create_index(f"ix_{LINKS}_entry_id", LINKS, ["entry_id"])

    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute(f"ALTER TABLE {LINKS} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {LINKS} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_isolation ON {LINKS} "
            f"USING (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid) "
            f"WITH CHECK (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)"
        )

    requests = sa.table(
        "requests",
        sa.column("id", sa.Uuid()),
        sa.column("tenant_id", sa.Uuid()),
        sa.column("updated_at", sa.DateTime(timezone=True)),
        sa.column("waitlist_entry_id", sa.Uuid()),
    )
    links = sa.table(
        LINKS,
        sa.column("id", sa.Uuid()),
        sa.column("tenant_id", sa.Uuid()),
        sa.column("request_id", sa.Uuid()),
        sa.column("entry_id", sa.Uuid()),
        sa.column("created_at", sa.DateTime(timezone=True)),
    )
    rows = bind.execute(
        sa.select(
            requests.c.tenant_id, requests.c.id, requests.c.waitlist_entry_id, requests.c.updated_at
        ).where(requests.c.waitlist_entry_id.is_not(None))
    ).all()
    if rows:
        op.bulk_insert(
            links,
            [
                {
                    "id": uuid.uuid4(),
                    "tenant_id": tenant_id,
                    "request_id": request_id,
                    "entry_id": entry_id,
                    "created_at": updated_at,
                }
                for tenant_id, request_id, entry_id, updated_at in rows
            ],
        )
    with op.batch_alter_table("requests") as batch:
        batch.drop_column("waitlist_entry_id")


def downgrade() -> None:
    with op.batch_alter_table("requests") as batch:
        batch.add_column(sa.Column("waitlist_entry_id", sa.Uuid(), nullable=True))
    bind = op.get_bind()
    links = sa.table(
        LINKS,
        sa.column("request_id", sa.Uuid()),
        sa.column("entry_id", sa.Uuid()),
        sa.column("created_at", sa.DateTime(timezone=True)),
    )
    requests = sa.table(
        "requests", sa.column("id", sa.Uuid()), sa.column("waitlist_entry_id", sa.Uuid())
    )
    newest: dict = {}
    for request_id, entry_id, _ in bind.execute(
        sa.select(links.c.request_id, links.c.entry_id, links.c.created_at).order_by(
            links.c.created_at
        )
    ):
        newest[request_id] = entry_id
    for request_id, entry_id in newest.items():
        bind.execute(
            requests.update().where(requests.c.id == request_id).values(waitlist_entry_id=entry_id)
        )
    op.drop_index(f"ix_{LINKS}_entry_id", table_name=LINKS)
    op.drop_index(f"ix_{LINKS}_request_id", table_name=LINKS)
    op.drop_table(LINKS)

    _drop(NEW_INDEXES)
    op.drop_index(KEPT_INDEX[0], table_name=ENTRIES)
    with op.batch_alter_table(ENTRIES) as batch:
        batch.drop_constraint(f"ck_{ENTRIES}_request_vehicle", type_="check")
        batch.drop_column("request_vehicle")
    _create(OLD_INDEXES)
    _create({KEPT_INDEX[0]: (KEPT_INDEX[1], KEPT_INDEX[2])})
