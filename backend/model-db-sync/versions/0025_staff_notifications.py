"""Staff email notifications (US-16 #57).

- `staff_notification_recipients`: who gets the staff emails, per tenant (a shared inbox or
  named addresses). Without an active row the parking mailbox gets them, as before.
- `staff_notifications`: one row per staff email (new request, customer follow-up,
  waitlist joined), with its idempotency key, what was sent and its `outbound_messages`
  row, so a retry sends the same email once.

Follows 0006: unique `(tenant_id, id)` and forced row-level security by `tenant_id` on
PostgreSQL.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0025"
down_revision = "0024"
branch_labels = None
depends_on = None

RECIPIENTS = "staff_notification_recipients"
NOTIFICATIONS = "staff_notifications"
Json = sa.JSON().with_variant(JSONB(), "postgresql")
STATUSES = "('waiting', 'pending', 'sent', 'failed')"


def _base_columns() -> list[sa.Column]:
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


def upgrade() -> None:
    op.create_table(
        RECIPIENTS,
        *_base_columns(),
        sa.Column("email", sa.Text(), nullable=False),
        sa.Column("label", sa.Text(), nullable=True),
        sa.Column("active", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=f"pk_{RECIPIENTS}"),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{RECIPIENTS}_tenant_id_id"),
        sa.UniqueConstraint("tenant_id", "email", name=f"uq_{RECIPIENTS}_tenant_id_email"),
        sa.CheckConstraint(
            "email = lower(trim(email)) AND email <> ''", name=f"ck_{RECIPIENTS}_email"
        ),
    )

    op.create_table(
        NOTIFICATIONS,
        *_base_columns(),
        sa.Column("event_type", sa.Text(), nullable=False),
        sa.Column("request_id", sa.Uuid(), nullable=False),
        sa.Column("message_id", sa.Uuid(), nullable=True),
        sa.Column("idempotency_key", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("subject", sa.Text(), nullable=True),
        sa.Column("body", sa.Text(), nullable=True),
        sa.Column("recipients", Json, nullable=True),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("outbound_message_id", sa.Uuid(), nullable=True),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id", name=f"pk_{NOTIFICATIONS}"),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{NOTIFICATIONS}_tenant_id_id"),
        sa.UniqueConstraint(
            "tenant_id", "idempotency_key", name=f"uq_{NOTIFICATIONS}_tenant_id_idempotency_key"
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "request_id"],
            ["requests.tenant_id", "requests.id"],
            name=f"fk_{NOTIFICATIONS}_tenant_id_requests",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "outbound_message_id"],
            ["outbound_messages.tenant_id", "outbound_messages.id"],
            name=f"fk_{NOTIFICATIONS}_tenant_id_outbound_messages",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(f"status IN {STATUSES}", name=f"ck_{NOTIFICATIONS}_status"),
        sa.CheckConstraint("attempts >= 0", name=f"ck_{NOTIFICATIONS}_attempts"),
        sa.CheckConstraint(
            "status = 'waiting' OR (subject IS NOT NULL AND body IS NOT NULL)",
            name=f"ck_{NOTIFICATIONS}_content",
        ),
    )
    op.create_index(f"ix_{NOTIFICATIONS}_tenant_id_status", NOTIFICATIONS, ["tenant_id", "status"])
    op.create_index(f"ix_{NOTIFICATIONS}_request_id", NOTIFICATIONS, ["request_id"])

    if op.get_bind().dialect.name == "postgresql":
        for table in (RECIPIENTS, NOTIFICATIONS):
            op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
            op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
            op.execute(
                f"CREATE POLICY tenant_isolation ON {table} "
                f"USING (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid) "
                f"WITH CHECK (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)"
            )


def downgrade() -> None:
    op.drop_index(f"ix_{NOTIFICATIONS}_request_id", table_name=NOTIFICATIONS)
    op.drop_index(f"ix_{NOTIFICATIONS}_tenant_id_status", table_name=NOTIFICATIONS)
    op.drop_table(NOTIFICATIONS)
    op.drop_table(RECIPIENTS)
