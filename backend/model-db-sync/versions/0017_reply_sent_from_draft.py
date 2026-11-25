"""Staff send replies from the app (US-17 #58).

- `outbound_messages.reply_draft_id`: the AI draft a sent reply started from (empty when
  staff wrote it from scratch), so history shows the draft next to the text sent.
- `reply_drafts.status` gains `sent`: the draft that went out is no longer the current one.

Follows 0006: composite foreign key that includes `tenant_id`.
"""

import sqlalchemy as sa
from alembic import op

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("outbound_messages") as batch:
        batch.add_column(sa.Column("reply_draft_id", sa.Uuid(), nullable=True))
        batch.create_foreign_key(
            "fk_outbound_messages_tenant_id_reply_drafts",
            "reply_drafts",
            ["tenant_id", "reply_draft_id"],
            ["tenant_id", "id"],
            ondelete="RESTRICT",
        )
    with op.batch_alter_table("reply_drafts") as batch:
        batch.drop_constraint("ck_reply_drafts_status", type_="check")
        batch.create_check_constraint(
            "ck_reply_drafts_status", "status IN ('current', 'replaced', 'failed', 'sent')"
        )


def downgrade() -> None:
    # A sent draft reads as replaced; the link to it is dropped.
    op.execute("UPDATE reply_drafts SET status = 'replaced' WHERE status = 'sent'")
    with op.batch_alter_table("reply_drafts") as batch:
        batch.drop_constraint("ck_reply_drafts_status", type_="check")
        batch.create_check_constraint(
            "ck_reply_drafts_status", "status IN ('current', 'replaced', 'failed')"
        )
    with op.batch_alter_table("outbound_messages") as batch:
        batch.drop_constraint("fk_outbound_messages_tenant_id_reply_drafts", type_="foreignkey")
        batch.drop_column("reply_draft_id")
