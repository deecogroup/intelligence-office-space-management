"""Office rent and service charge on payment notices (DC-78).

- `billing_notice_lines.line_type` also allows `office_rent` and `office_service`. Like card
  fees, office lines leave `vehicle_type` and `billing_unit` NULL (the existing checks on
  those columns already let NULL through).
- `billing_notice_lines.source_id`: the room lease an office line charges for, so the recheck
  can find the inputs it was worked out from in the notice's snapshot. NULL for parking lines.

Revision ID: 0035
Revises: 0034
Create Date: 2026-12-03
"""

import sqlalchemy as sa
from alembic import op

revision = "0035"
down_revision = "0034"
branch_labels = None
depends_on = None

TABLE = "billing_notice_lines"
NAME = "ck_billing_notice_lines_line_type"
NEW = "line_type IN ('allocation', 'card_fee', 'office_rent', 'office_service')"
OLD = "line_type IN ('allocation', 'card_fee')"


def _swap(condition: str | None, *, drop_source: bool = False) -> None:
    """Replace the line_type check with `condition` (None: no check). It exists on PostgreSQL;
    SQLite lost it when 0030 rebuilt the table, so it is dropped only where present. op.f: the
    name is final, not prefixed again by the naming convention. On SQLite the batch rebuilds
    the table, once for every change."""
    names = {ck["name"] for ck in sa.inspect(op.get_bind()).get_check_constraints(TABLE)}
    with op.batch_alter_table(TABLE, recreate="auto") as batch:
        if drop_source:
            batch.drop_column("source_id")
        if NAME in names:
            batch.drop_constraint(op.f(NAME), type_="check")
        if condition is not None:
            batch.create_check_constraint(op.f(NAME), condition)


def upgrade() -> None:
    _swap(NEW)
    op.add_column(TABLE, sa.Column("source_id", sa.Uuid(), nullable=True))


def downgrade() -> None:
    # Office lines cannot exist under the old check; remove them before narrowing it back.
    op.execute(f"DELETE FROM {TABLE} WHERE line_type IN ('office_rent', 'office_service')")
    # Leave each database as 0034 had it: the old check on PostgreSQL, none on SQLite (an
    # older downgrade drops line_type there, which a check on it would block).
    postgres = op.get_bind().dialect.name == "postgresql"
    _swap(OLD if postgres else None, drop_source=True)
