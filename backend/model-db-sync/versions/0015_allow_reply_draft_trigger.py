"""Allow the `reply` trigger on `reply_drafts` (US-06 #47: when a customer reply fills or
leaves out details, the draft is written again, as a follow-up question or the next step).
"""

from alembic import op

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None

TABLE = "reply_drafts"


def upgrade() -> None:
    with op.batch_alter_table(TABLE) as batch:
        batch.drop_constraint(f"ck_{TABLE}_trigger", type_="check")
        batch.create_check_constraint(
            f"ck_{TABLE}_trigger", "trigger IN ('auto', 'staff', 'language_switch', 'reply')"
        )


def downgrade() -> None:
    # Rows are kept; a draft written after a reply reads like an automatic one.
    op.execute(f"UPDATE {TABLE} SET trigger = 'auto' WHERE trigger = 'reply'")
    with op.batch_alter_table(TABLE) as batch:
        batch.drop_constraint(f"ck_{TABLE}_trigger", type_="check")
        batch.create_check_constraint(
            f"ck_{TABLE}_trigger", "trigger IN ('auto', 'staff', 'language_switch')"
        )
