"""Hold spaces for a service request until the customer confirms (US-24 #70).

- `parking_space_holds`: a hold is for a waitlist entry (US-09) or for a service request
  (`request_id`, with `company_id` for the lease count); exactly one of the two.
- `requests.status` allows `space_held`; `requests.hold_answer` (`confirm`, `decline`,
  `unclear`), `hold_answered_by`, `hold_answered_at`, `hold_answer_message_id`.

Revision ID: 0029
Revises: 0028
Create Date: 2026-12-01
"""

import sqlalchemy as sa
from alembic import op

revision = "0029"
down_revision = "0028"
branch_labels = None
depends_on = None

HOLDS = "parking_space_holds"
REQUESTS = "requests"
_ACTIVE_HOLD = "status IN ('offered', 'confirmed')"
_PARTIAL = (
    (f"uq_{HOLDS}_space_active", ["tenant_id", "space_id"]),
    (f"uq_{HOLDS}_entry_active", ["tenant_id", "waitlist_entry_id"]),
)

STATUSES = (
    "new",
    "no_text",
    "unknown_sender",
    "not_labelled",
    "not_authorised",
    "needs_review",
    "ai_draft_ready",
    "needs_info",
    "waiting_for_reply",
    "space_held",
    "sent",
    "handled_manually",
    "closed_no_reply",
    "forwarded",
    "closed",
)
ANSWERS = ("confirm", "decline", "unclear")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def _drop_partial_indexes() -> None:
    for name, _ in _PARTIAL:
        op.drop_index(name, table_name=HOLDS)


def _create_partial_indexes() -> None:
    for name, columns in _PARTIAL:
        op.create_index(
            name,
            HOLDS,
            columns,
            unique=True,
            postgresql_where=sa.text(_ACTIVE_HOLD),
            sqlite_where=sa.text(_ACTIVE_HOLD),
        )


def upgrade() -> None:
    # SQLite rebuilds the table in batch mode; the partial indexes are made again after.
    _drop_partial_indexes()
    with op.batch_alter_table(HOLDS) as batch:
        batch.alter_column("waitlist_entry_id", existing_type=sa.Uuid(), nullable=True)
        batch.add_column(sa.Column("request_id", sa.Uuid(), nullable=True))
        batch.add_column(sa.Column("company_id", sa.Uuid(), nullable=True))
        batch.create_check_constraint(
            f"ck_{HOLDS}_entry_or_request", "(waitlist_entry_id IS NULL) <> (request_id IS NULL)"
        )
        batch.create_check_constraint(
            f"ck_{HOLDS}_request_company", "request_id IS NULL OR company_id IS NOT NULL"
        )
    _create_partial_indexes()
    op.create_index(f"ix_{HOLDS}_request_id", HOLDS, ["tenant_id", "request_id"])

    with op.batch_alter_table(REQUESTS) as batch:
        batch.drop_constraint(f"ck_{REQUESTS}_status", type_="check")
        batch.create_check_constraint(f"ck_{REQUESTS}_status", _in("status", STATUSES))
        batch.add_column(sa.Column("hold_answer", sa.Text(), nullable=True))
        batch.add_column(sa.Column("hold_answered_by", sa.Text(), nullable=True))
        batch.add_column(sa.Column("hold_answered_at", sa.DateTime(timezone=True), nullable=True))
        batch.add_column(sa.Column("hold_answer_message_id", sa.Uuid(), nullable=True))
        batch.create_check_constraint(
            f"ck_{REQUESTS}_hold_answer", f"hold_answer IS NULL OR {_in('hold_answer', ANSWERS)}"
        )


def downgrade() -> None:
    # A held request goes back to waiting for the customer's reply; request holds end.
    op.execute(f"UPDATE {REQUESTS} SET status = 'waiting_for_reply' WHERE status = 'space_held'")
    with op.batch_alter_table(REQUESTS) as batch:
        batch.drop_constraint(f"ck_{REQUESTS}_hold_answer", type_="check")
        batch.drop_column("hold_answer_message_id")
        batch.drop_column("hold_answered_at")
        batch.drop_column("hold_answered_by")
        batch.drop_column("hold_answer")
        batch.drop_constraint(f"ck_{REQUESTS}_status", type_="check")
        batch.create_check_constraint(
            f"ck_{REQUESTS}_status", _in("status", tuple(s for s in STATUSES if s != "space_held"))
        )

    op.drop_index(f"ix_{HOLDS}_request_id", table_name=HOLDS)
    op.execute(f"DELETE FROM {HOLDS} WHERE request_id IS NOT NULL")
    _drop_partial_indexes()
    with op.batch_alter_table(HOLDS) as batch:
        batch.drop_constraint(f"ck_{HOLDS}_request_company", type_="check")
        batch.drop_constraint(f"ck_{HOLDS}_entry_or_request", type_="check")
        batch.drop_column("company_id")
        batch.drop_column("request_id")
        batch.alter_column("waitlist_entry_id", existing_type=sa.Uuid(), nullable=False)
    _create_partial_indexes()
