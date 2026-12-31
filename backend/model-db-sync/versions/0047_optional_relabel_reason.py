"""The reason for a staff relabel is optional (US-03, DC-99).

`label_corrections.reason` may be NULL. The check that a given reason is not blank stays.

Downgrade writes "No reason given" where there is none. The table forces row-level security,
which also binds the table owner the migration runs as: it is lifted for that write, inside
the migration's transaction (as 0020).
"""

import sqlalchemy as sa
from alembic import op

revision = "0047"
down_revision = "0046"
branch_labels = None
depends_on = None

TABLE = "label_corrections"


def upgrade() -> None:
    with op.batch_alter_table(TABLE) as batch:
        batch.alter_column("reason", existing_type=sa.Text(), nullable=True)


def downgrade() -> None:
    postgresql = op.get_bind().dialect.name == "postgresql"
    if postgresql:
        op.execute(f"ALTER TABLE {TABLE} NO FORCE ROW LEVEL SECURITY")
    op.execute(f"UPDATE {TABLE} SET reason = 'No reason given' WHERE reason IS NULL")
    if postgresql:
        op.execute(f"ALTER TABLE {TABLE} FORCE ROW LEVEL SECURITY")
    with op.batch_alter_table(TABLE) as batch:
        batch.alter_column("reason", existing_type=sa.Text(), nullable=False)
