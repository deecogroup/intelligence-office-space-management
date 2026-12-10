"""Freeze what a payment notice says once it is made and sent (DC-61 review, 10 Dec 2026).

billing_notices:
- issued_on DATE NULL, due_on DATE NULL: the invoice date and due date, set once when the
  notice is first sent (Vietnam date) and never rebuilt, so a resend or a reprint shows the
  same dates. Backfilled from sent_at for notices already sent.
- unique (tenant_id, notice_number): two "Make notices" at once can no longer give the same
  number.

billing_notice_lines:
- details JSON NULL: what the line was made from (plate, owner, card, dates; old and new card
  of a card fee; manual edits), so the vehicle list and the export are built from the notice
  instead of today's parking data.
- position INTEGER NULL: the order the lines were made in (lines of one notice share one
  created_at).
- line_type also allows 'other': a charge staff add by hand that is none of the others.
- One check replaces the four overlapping vehicle_type / billing_unit checks (two sets under
  two names, which let NULL through): an allocation line has both, any other line neither.
  Added NOT VALID on PostgreSQL, so lines already stored are not rechecked.
"""

import sqlalchemy as sa
from alembic import op

revision = "0044"
down_revision = "0043"
branch_labels = None
depends_on = None

LINES = "billing_notice_lines"
OLD_CHECKS = (
    "ck_billing_notice_lines_vehicle_type",
    "ck_billing_notice_lines_billing_unit",
    "ck_billing_notice_lines_ck_billing_notice_lines_vehicle_type",
    "ck_billing_notice_lines_ck_billing_notice_lines_billing_unit",
)
LINE_KIND = "ck_billing_notice_lines_line_kind"
LINE_KIND_SQL = (
    "(line_type = 'allocation' AND vehicle_type IN ('car', 'scooter') "
    "AND billing_unit IN ('full_month', 'half_month')) "
    "OR (line_type <> 'allocation' AND vehicle_type IS NULL AND billing_unit IS NULL)"
)
NUMBER_INDEX = "uq_billing_notices_tenant_id_notice_number"
LINE_TYPE = "ck_billing_notice_lines_line_type"
TYPES_NEW = "line_type IN ('allocation', 'card_fee', 'office_rent', 'office_service', 'other')"
TYPES_OLD = "line_type IN ('allocation', 'card_fee', 'office_rent', 'office_service')"


def upgrade() -> None:
    op.add_column("billing_notices", sa.Column("issued_on", sa.Date(), nullable=True))
    op.add_column("billing_notices", sa.Column("due_on", sa.Date(), nullable=True))
    op.add_column(LINES, sa.Column("details", sa.JSON(), nullable=True))
    op.add_column(LINES, sa.Column("position", sa.Integer(), nullable=True))
    op.create_index(
        NUMBER_INDEX,
        "billing_notices",
        ["tenant_id", "notice_number"],
        unique=True,
        postgresql_where=sa.text("notice_number IS NOT NULL"),
        sqlite_where=sa.text("notice_number IS NOT NULL"),
    )
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute(
        "UPDATE billing_notices SET "
        "issued_on = (sent_at AT TIME ZONE 'Asia/Ho_Chi_Minh')::date, "
        "due_on = (sent_at AT TIME ZONE 'Asia/Ho_Chi_Minh')::date + 9 "
        "WHERE sent_at IS NOT NULL"
    )
    op.execute(f'ALTER TABLE {LINES} DROP CONSTRAINT IF EXISTS "{LINE_TYPE}"')
    op.execute(f'ALTER TABLE {LINES} ADD CONSTRAINT "{LINE_TYPE}" CHECK ({TYPES_NEW})')
    for name in OLD_CHECKS:
        op.execute(f'ALTER TABLE {LINES} DROP CONSTRAINT IF EXISTS "{name}"')
    op.execute(
        f'ALTER TABLE {LINES} ADD CONSTRAINT "{LINE_KIND}" CHECK ({LINE_KIND_SQL}) NOT VALID'
    )


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.execute(f"DELETE FROM {LINES} WHERE line_type = 'other'")
        op.execute(f'ALTER TABLE {LINES} DROP CONSTRAINT IF EXISTS "{LINE_TYPE}"')
        op.execute(f'ALTER TABLE {LINES} ADD CONSTRAINT "{LINE_TYPE}" CHECK ({TYPES_OLD})')
        op.execute(f'ALTER TABLE {LINES} DROP CONSTRAINT IF EXISTS "{LINE_KIND}"')
        op.execute(
            f"ALTER TABLE {LINES} ADD CONSTRAINT ck_billing_notice_lines_vehicle_type "
            "CHECK (line_type = 'card_fee' OR vehicle_type IN ('car', 'scooter')) NOT VALID"
        )
        op.execute(
            f"ALTER TABLE {LINES} ADD CONSTRAINT ck_billing_notice_lines_billing_unit "
            "CHECK (line_type = 'card_fee' OR billing_unit IN ('full_month', 'half_month')) "
            "NOT VALID"
        )
    op.drop_index(NUMBER_INDEX, table_name="billing_notices")
    op.drop_column(LINES, "position")
    op.drop_column(LINES, "details")
    op.drop_column("billing_notices", "due_on")
    op.drop_column("billing_notices", "issued_on")
