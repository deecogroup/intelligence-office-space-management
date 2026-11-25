"""Make a member's email optional (issue #26).

Decided 25 Nov 2026: BeBee's monthly parking list has no email column, and the import loads
its vehicle owners (Chủ xe) as members without one. Staff add the email later, so the
member can then be recognised as a sender (US-02).

The format check and the per-tenant unique constraint stay: both allow NULL, and several
members may have none.
"""

import sqlalchemy as sa
from alembic import op

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None

TABLE = "directory_members"


def upgrade() -> None:
    # Batch mode rebuilds the table on SQLite, which cannot alter a column.
    with op.batch_alter_table(TABLE) as batch:
        batch.alter_column("email", existing_type=sa.Text(), nullable=True)


def downgrade() -> None:
    # Fails while any member has no email; give them one or remove them first.
    with op.batch_alter_table(TABLE) as batch:
        batch.alter_column("email", existing_type=sa.Text(), nullable=False)
