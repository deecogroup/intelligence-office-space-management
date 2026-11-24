"""Add each company's car and scooter space limits (issue #23).

BeBee confirmed on 24 Nov 2026 that each company's lease limits its spaces, separately for
cars and scooters, and that Parking blocks an allocation past the limit. Null means no limit
has been set, so existing companies keep working.
"""

import sqlalchemy as sa
from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None

TABLE = "directory_companies"
COLUMNS = ("car_space_limit", "scooter_space_limit")


def upgrade() -> None:
    for column in COLUMNS:
        op.add_column(TABLE, sa.Column(column, sa.Integer(), nullable=True))
    # SQLite cannot add a constraint to an existing table; the application checks there too.
    if op.get_bind().dialect.name == "postgresql":
        for column in COLUMNS:
            op.create_check_constraint(f"ck_{TABLE}_{column}", TABLE, f"{column} >= 0")


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        for column in COLUMNS:
            op.drop_constraint(f"ck_{TABLE}_{column}", TABLE, type_="check")
    for column in COLUMNS:
        op.drop_column(TABLE, column)
