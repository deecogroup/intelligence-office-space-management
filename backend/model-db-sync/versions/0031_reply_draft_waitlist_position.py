"""The queue number an AI reply told the customer (US-08 #49, DC-41).

`reply_drafts.waitlist_position`: set when the draft's free-space paragraph tells the
customer their place on the waitlist. The fixed "you are #N" email is then not sent, so the
customer gets one reply instead of two.
"""

import sqlalchemy as sa
from alembic import op

revision = "0031"
down_revision = "0030"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("reply_drafts", sa.Column("waitlist_position", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("reply_drafts", "waitlist_position")
