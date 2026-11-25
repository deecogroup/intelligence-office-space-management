"""Remind staff about stale requests (US-18 #59).

- `requests.waiting_on_staff_since`: when the request last started waiting on staff (the
  reminder clock). Existing requests with staff get their last staff action, or their
  creation time.
- `request_reminder_settings`: when to remind, per tenant and request type (`default` for
  every other type).

Follows 0006: unique `(tenant_id, id)` and forced row-level security by `tenant_id` on
PostgreSQL.
"""

import sqlalchemy as sa
from alembic import op

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None

TABLE = "request_reminder_settings"
# statuses.GROUPS["needs_staff"] on 25 Nov 2026; a migration does not import app code.
NEEDS_STAFF = (
    "new",
    "no_text",
    "unknown_sender",
    "not_labelled",
    "not_authorised",
    "needs_review",
    "ai_draft_ready",
)


def upgrade() -> None:
    with op.batch_alter_table("requests") as batch:
        batch.add_column(
            sa.Column("waiting_on_staff_since", sa.DateTime(timezone=True), nullable=True)
        )
    in_list = ", ".join(f"'{status}'" for status in NEEDS_STAFF)
    op.execute(
        "UPDATE requests SET waiting_on_staff_since = "
        f"coalesce(last_staff_action_at, created_at) WHERE status IN ({in_list})"
    )

    op.create_table(
        TABLE,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("created_by", sa.Text(), server_default="system", nullable=False),
        sa.Column("request_type", sa.Text(), nullable=False),
        sa.Column("first_after_minutes", sa.Integer(), nullable=False),
        sa.Column("repeat_after_minutes", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=f"pk_{TABLE}"),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{TABLE}_tenant_id_id"),
        sa.UniqueConstraint("tenant_id", "request_type", name=f"uq_{TABLE}_tenant_id_type"),
        sa.CheckConstraint("first_after_minutes > 0", name=f"ck_{TABLE}_first_after"),
        sa.CheckConstraint("repeat_after_minutes > 0", name=f"ck_{TABLE}_repeat_after"),
    )

    if op.get_bind().dialect.name == "postgresql":
        op.execute(f"ALTER TABLE {TABLE} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {TABLE} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_isolation ON {TABLE} "
            f"USING (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid) "
            f"WITH CHECK (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)"
        )


def downgrade() -> None:
    op.drop_table(TABLE)
    with op.batch_alter_table("requests") as batch:
        batch.drop_column("waiting_on_staff_since")
