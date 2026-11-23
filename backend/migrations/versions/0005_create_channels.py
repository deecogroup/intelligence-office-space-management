"""Create channel accounts, requests, messages and status history (#38), and the poll
state and ignored-message tables (#41), for US-01 (#42).

On PostgreSQL every table except `channel_accounts` gets row-level security by
`tenant_id`. `channel_accounts` is read across tenants by the poller to find the tenant.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None

RLS_TABLES = (
    "requests",
    "request_messages",
    "request_status_history",
    "channel_poll_state",
    "inbound_ignored",
)
TABLES = ("channel_accounts", *RLS_TABLES)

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
    "sent",
    "handled_manually",
    "closed_no_reply",
    "forwarded",
    "closed",
)

Json = sa.JSON().with_variant(JSONB(), "postgresql")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def _tenant_columns() -> list[sa.Column]:
    return [
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("created_by", sa.Text(), server_default="system", nullable=False),
    ]


def _account_fk(table: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["tenant_id", "channel_account_id"],
        ["channel_accounts.tenant_id", "channel_accounts.id"],
        name=f"fk_{table}_tenant_id_channel_accounts",
        ondelete="RESTRICT",
    )


def _request_fk(table: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["tenant_id", "request_id"],
        ["requests.tenant_id", "requests.id"],
        name=f"fk_{table}_tenant_id_requests",
        ondelete="RESTRICT",
    )


def upgrade() -> None:
    op.create_table(
        "channel_accounts",
        *_tenant_columns(),
        sa.Column("channel", sa.Text(), nullable=False),
        sa.Column("external_id", sa.Text(), nullable=False),
        sa.Column("display_name", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), server_default="active", nullable=False),
        sa.Column("secret_ref", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_channel_accounts"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_channel_accounts_tenant_id_id"),
        sa.UniqueConstraint("channel", "external_id", name="uq_channel_accounts_channel"),
        sa.CheckConstraint("status IN ('active', 'disabled')", name="ck_channel_accounts_status"),
    )

    op.create_table(
        "requests",
        *_tenant_columns(),
        sa.Column("request_number", sa.Integer(), nullable=False),
        sa.Column("status", sa.Text(), server_default="new", nullable=False),
        sa.Column("status_reason", sa.Text(), nullable=True),
        sa.Column("type", sa.Text(), nullable=True),
        sa.Column("type_source", sa.Text(), nullable=True),
        sa.Column("language", sa.Text(), nullable=True),
        sa.Column("summary", sa.Text(), nullable=True),
        sa.Column("summary_en", sa.Text(), nullable=True),
        sa.Column("extracted", Json, nullable=True),
        sa.Column("sender_external_id", sa.Text(), nullable=False),
        sa.Column("member_id", sa.Uuid(), nullable=True),
        sa.Column("company_id", sa.Uuid(), nullable=True),
        sa.Column("last_customer_message_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_staff_action_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("assigned_to", sa.Uuid(), nullable=True),
        sa.Column("reminder_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("last_reminder_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("handled_note", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_requests"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_requests_tenant_id_id"),
        sa.UniqueConstraint("tenant_id", "request_number", name="uq_requests_tenant_id_number"),
        sa.CheckConstraint(_in("status", STATUSES), name="ck_requests_status"),
    )
    op.create_index("ix_requests_tenant_id_status", "requests", ["tenant_id", "status"])

    op.create_table(
        "request_messages",
        *_tenant_columns(),
        sa.Column("request_id", sa.Uuid(), nullable=False),
        sa.Column("channel", sa.Text(), nullable=False),
        sa.Column("channel_account_id", sa.Uuid(), nullable=False),
        sa.Column("direction", sa.Text(), nullable=False),
        sa.Column("external_message_id", sa.Text(), nullable=False),
        sa.Column("external_thread_id", sa.Text(), nullable=True),
        sa.Column("sender_external_id", sa.Text(), nullable=False),
        sa.Column("sender_name", sa.Text(), nullable=True),
        sa.Column("member_identity_id", sa.Uuid(), nullable=True),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("subject", sa.Text(), nullable=True),
        sa.Column("body_text", sa.Text(), server_default="", nullable=False),
        sa.Column("body_raw", sa.Text(), nullable=True),
        sa.Column("has_text", sa.Boolean(), nullable=False),
        sa.Column("attachments", Json, nullable=False),
        sa.Column("channel_data", Json, nullable=False),
        sa.Column("sent_by", sa.Text(), nullable=True),
        sa.Column("outbound_message_id", sa.Uuid(), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_request_messages"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_request_messages_tenant_id_id"),
        sa.UniqueConstraint(
            "channel_account_id",
            "external_message_id",
            name="uq_request_messages_channel_account_id",
        ),
        _request_fk("request_messages"),
        _account_fk("request_messages"),
        sa.CheckConstraint("direction IN ('in', 'out')", name="ck_request_messages_direction"),
    )
    op.create_index("ix_request_messages_request_id", "request_messages", ["request_id"])
    op.create_index(
        "ix_request_messages_thread",
        "request_messages",
        ["channel_account_id", "external_thread_id"],
    )

    op.create_table(
        "request_status_history",
        *_tenant_columns(),
        sa.Column("request_id", sa.Uuid(), nullable=False),
        sa.Column("from_status", sa.Text(), nullable=True),
        sa.Column("to_status", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_request_status_history"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_request_status_history_tenant_id_id"),
        _request_fk("request_status_history"),
    )
    op.create_index(
        "ix_request_status_history_request_id", "request_status_history", ["request_id"]
    )

    op.create_table(
        "channel_poll_state",
        sa.Column("channel_account_id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("cursor", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_polled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_success_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("error_count", sa.Integer(), server_default="0", nullable=False),
        sa.PrimaryKeyConstraint("channel_account_id", name="pk_channel_poll_state"),
        sa.UniqueConstraint(
            "tenant_id", "channel_account_id", name="uq_channel_poll_state_tenant_id_account"
        ),
        _account_fk("channel_poll_state"),
    )

    op.create_table(
        "inbound_ignored",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("channel_account_id", sa.Uuid(), nullable=False),
        sa.Column("external_message_id", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.PrimaryKeyConstraint("id", name="pk_inbound_ignored"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_inbound_ignored_tenant_id_id"),
        sa.UniqueConstraint(
            "channel_account_id",
            "external_message_id",
            name="uq_inbound_ignored_channel_account_id",
        ),
        _account_fk("inbound_ignored"),
    )

    if op.get_bind().dialect.name == "postgresql":
        for table in RLS_TABLES:
            op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
            op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
            op.execute(
                f"CREATE POLICY tenant_isolation ON {table} "
                f"USING (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid) "
                f"WITH CHECK (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)"
            )


def downgrade() -> None:
    for table in reversed(TABLES):
        op.drop_table(table)
