"""Store billing money amounts as whole VND (BigInteger) instead of Numeric(12, 2).

VND has no sub-unit, so money amounts are always integers; the 2 decimal places were
always .00. The amount columns on billing_rate_cards, billing_notice_lines and
billing_one_off_fees become BigInteger. billing_notice_lines.vat_rate stays Numeric(5, 4):
it is a rate (0.1000), not money.

US-20 (#61): rate-card admin follow-up.
"""

import sqlalchemy as sa
from alembic import op

revision = "0030"
down_revision = "0029"
branch_labels = None
depends_on = None

# (table, column) pairs holding whole-VND money amounts.
_MONEY_COLUMNS = [
    ("billing_rate_cards", "amount"),
    ("billing_notice_lines", "amount"),
    ("billing_notice_lines", "vat_amount"),
    ("billing_notice_lines", "total"),
    ("billing_one_off_fees", "amount"),
]


def upgrade() -> None:
    is_postgres = op.get_bind().dialect.name == "postgresql"
    for table, column in _MONEY_COLUMNS:
        if is_postgres:
            # round(): the stored values are already whole, this is a safe explicit cast.
            op.alter_column(
                table,
                column,
                type_=sa.BigInteger(),
                existing_type=sa.Numeric(12, 2),
                existing_nullable=False,
                postgresql_using=f"round({column})::bigint",
            )
        else:
            # SQLite has no ALTER COLUMN TYPE: batch mode rebuilds the table.
            with op.batch_alter_table(table) as batch:
                batch.alter_column(
                    column,
                    type_=sa.BigInteger(),
                    existing_type=sa.Numeric(12, 2),
                    existing_nullable=False,
                )


def downgrade() -> None:
    is_postgres = op.get_bind().dialect.name == "postgresql"
    for table, column in _MONEY_COLUMNS:
        if is_postgres:
            op.alter_column(
                table,
                column,
                type_=sa.Numeric(12, 2),
                existing_type=sa.BigInteger(),
                existing_nullable=False,
                postgresql_using=f"{column}::numeric(12, 2)",
            )
        else:
            with op.batch_alter_table(table) as batch:
                batch.alter_column(
                    column,
                    type_=sa.Numeric(12, 2),
                    existing_type=sa.BigInteger(),
                    existing_nullable=False,
                )
