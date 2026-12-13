"""Every zone is managed by its number of places; code numbers the spaces (DC-98).

- `parking_zones.next_space_number` (integer, not null, default 1, at least 1): the number
  the zone's next new space takes. `parking_spaces.legacy_number` (text, null): the number a
  space had before this migration, for the Spaces page search.
- Every active zone's name must be a valid number prefix (letters without accents, digits
  and single "-" between them, at least one letter, at most 12 characters, after trimming
  and in capitals); otherwise the migration stops and lists the names (zone names are not
  personal data). Rename them in the app first.
- Active zone names are saved in capitals, and each active zone's spaces are renumbered
  `<ZONE>-001`, `<ZONE>-002`... in their current order (number length, number ignoring case,
  id), the old number kept in `legacy_number`. Two passes, as the unique number index is
  checked row by row. `next_space_number` is the space count + 1.
- Inactive (deleted) zones keep their names and numbers: "<name> (deleted dd/mm/yyyy)" is
  no prefix, and nobody can open them.
- `parking_zones.capacity_only` (0033) is dropped: every zone works that way now.

Python with SQLAlchemy Core rather than PostgreSQL-only SQL, so the round trip also runs on
SQLite. Both tables force row-level security, which also binds the table owner the migration
runs as: it is lifted for this migration's reads and writes, inside its transaction (as
0020).

Downgrade puts `capacity_only` back (true for an active zone with spaces whose restored
numbers are all digits, as capacity zones numbered them: a best guess, the old value is not
kept), restores each renumbered space's old number, and drops the two columns. Each zone's
spaces all move to a temporary number first, then to their final one, so no order of rows
can clash. A space made since the upgrade (no `legacy_number`) keeps its number unless an
old number of its zone is the same, ignoring case (the gaps of old numbers already in the
new form, e.g. D1-003 and D1-010 became D1-001 and D1-002, and the app then made D1-003):
then it takes `<number>-2`, `-3`..., the first free one, in the zone's order. Names stay in
capitals: every lookup ignores case.
"""

import re

import sqlalchemy as sa
from alembic import op

revision = "0044"
down_revision = "0043"
branch_labels = None
depends_on = None

ZONES = "parking_zones"
SPACES = "parking_spaces"

# The rule of `parking.schemas.ZONE_PREFIX`, copied so this migration never changes with it.
PREFIX = re.compile(r"[A-Z0-9]+(?:-[A-Z0-9]+)*")
NAME_MAX = 12

zones = sa.table(
    ZONES,
    sa.column("id", sa.Uuid()),
    sa.column("tenant_id", sa.Uuid()),
    sa.column("name", sa.Text()),
    sa.column("status", sa.Text()),
    sa.column("next_space_number", sa.Integer()),
    sa.column("capacity_only", sa.Boolean()),
)
spaces = sa.table(
    SPACES,
    sa.column("id", sa.Uuid()),
    sa.column("tenant_id", sa.Uuid()),
    sa.column("zone_id", sa.Uuid()),
    sa.column("number", sa.Text()),
    sa.column("legacy_number", sa.Text()),
)


def _valid(name: str) -> bool:
    name = name.strip().upper()
    return (
        len(name) <= NAME_MAX
        and PREFIX.fullmatch(name) is not None
        and re.search(r"[A-Z]", name) is not None
    )


def _row_security(force: bool) -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    for table in (ZONES, SPACES):
        op.execute(f"ALTER TABLE {table} {'' if force else 'NO '}FORCE ROW LEVEL SECURITY")


def _zone_spaces(bind, tenant_id, zone_id) -> list[tuple]:
    """(id, number, legacy_number) of a zone's spaces in their order."""
    return bind.execute(
        sa.select(spaces.c.id, spaces.c.number, spaces.c.legacy_number)
        .where(spaces.c.tenant_id == tenant_id, spaces.c.zone_id == zone_id)
        .order_by(sa.func.length(spaces.c.number), sa.func.lower(spaces.c.number), spaces.c.id)
    ).all()


def _renumber(bind, tenant_id, numbers: dict) -> None:
    """Give each space id its number: a temporary one first, so no two rows of a zone ever
    share a number while the unique index is checked row by row."""
    if not numbers:
        return
    update = spaces.update().where(
        spaces.c.tenant_id == tenant_id, spaces.c.id == sa.bindparam("space_id")
    )
    bind.execute(
        update.values(number=sa.bindparam("value")),
        [{"space_id": i, "value": f"~{i}"} for i in numbers],
    )
    bind.execute(
        update.values(number=sa.bindparam("value")),
        [{"space_id": i, "value": n} for i, n in numbers.items()],
    )


def _restored(found: list[tuple]) -> dict:
    """The numbers a zone's spaces go back to on downgrade: the old number where it was
    kept; a space made since keeps its own unless one of the old numbers is the same
    (ignoring case, as the unique index), then it takes `<number>-2`, `-3`... the first not
    taken, in the zone's order."""
    numbers = {space_id: legacy for space_id, _, legacy in found if legacy is not None}
    old = {n.lower() for n in numbers.values()}
    newer = [(space_id, number) for space_id, number, legacy in found if legacy is None]
    taken = old | {number.lower() for _, number in newer}
    for space_id, number in newer:
        if number.lower() in old:
            k = 2
            while f"{number}-{k}".lower() in taken:
                k += 1
            number = f"{number}-{k}"
            taken.add(number.lower())
        numbers[space_id] = number
    return numbers


def upgrade() -> None:
    with op.batch_alter_table(ZONES) as batch:
        batch.add_column(
            sa.Column("next_space_number", sa.Integer(), server_default="1", nullable=False)
        )
        batch.create_check_constraint(f"ck_{ZONES}_next_space_number", "next_space_number >= 1")
    with op.batch_alter_table(SPACES) as batch:
        batch.add_column(sa.Column("legacy_number", sa.Text(), nullable=True))

    bind = op.get_bind()
    _row_security(force=False)
    rows = bind.execute(
        sa.select(zones.c.tenant_id, zones.c.id, zones.c.name, zones.c.status).order_by(
            zones.c.tenant_id, zones.c.name
        )
    ).all()
    wrong = sorted({name for _, _, name, status in rows if status == "active" and not _valid(name)})
    if wrong:
        raise RuntimeError(
            "Zone names that cannot be a space number prefix (letters without accents, digits "
            "and '-', at least one letter, at most 12 characters): "
            + ", ".join(repr(n) for n in wrong)
            + ". Rename them in the app, then run the migration again."
        )
    for tenant_id, zone_id, name, status in rows:
        found = _zone_spaces(bind, tenant_id, zone_id)
        values: dict = {"next_space_number": len(found) + 1}
        if status == "active":
            prefix = name.strip().upper()
            values["name"] = prefix
            bind.execute(
                spaces.update()
                .where(spaces.c.tenant_id == tenant_id, spaces.c.zone_id == zone_id)
                .values(legacy_number=spaces.c.number)
            )
            _renumber(
                bind,
                tenant_id,
                {space_id: f"{prefix}-{n:03d}" for n, (space_id, *_) in enumerate(found, 1)},
            )
        bind.execute(
            zones.update()
            .where(zones.c.tenant_id == tenant_id, zones.c.id == zone_id)
            .values(**values)
        )
    _row_security(force=True)

    with op.batch_alter_table(ZONES) as batch:
        batch.drop_column("capacity_only")


def downgrade() -> None:
    with op.batch_alter_table(ZONES) as batch:
        batch.add_column(
            sa.Column("capacity_only", sa.Boolean(), server_default=sa.false(), nullable=False)
        )

    bind = op.get_bind()
    _row_security(force=False)
    for tenant_id, zone_id in bind.execute(sa.select(zones.c.tenant_id, zones.c.id)).all():
        _renumber(bind, tenant_id, _restored(_zone_spaces(bind, tenant_id, zone_id)))
    active = sa.select(zones.c.tenant_id, zones.c.id).where(zones.c.status == "active")
    for tenant_id, zone_id in bind.execute(active).all():
        numbers = [number for _, number, _ in _zone_spaces(bind, tenant_id, zone_id)]
        if numbers and all(n.isdigit() for n in numbers):
            bind.execute(
                zones.update()
                .where(zones.c.tenant_id == tenant_id, zones.c.id == zone_id)
                .values(capacity_only=True)
            )
    _row_security(force=True)

    with op.batch_alter_table(SPACES) as batch:
        batch.drop_column("legacy_number")
    with op.batch_alter_table(ZONES) as batch:
        batch.drop_constraint(f"ck_{ZONES}_next_space_number", type_="check")
        batch.drop_column("next_space_number")
