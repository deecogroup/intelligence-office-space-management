"""Billing notice admin-ops: paid_at on notices, billing_notice_sends log table.

Adds:
- billing_notices.paid_at DATE NULL — date the company's payment was recorded (C1).
- billing_notice_sends table — full send history (original + resends) per notice.

DC-61 notice-admin-ops.
"""

import sqlalchemy as sa
from alembic import op

revision = "0035"
down_revision = "0034"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # C1: payment date on billing_notices.
    op.add_column("billing_notices", sa.Column("paid_at", sa.Date(), nullable=True))

    # Send-history log: one row per send attempt (original or resend).
    op.create_table(
        "billing_notice_sends",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("created_by", sa.Text(), nullable=False, server_default="system"),
        sa.Column("notice_id", sa.Uuid(), nullable=False),
        sa.Column("to_addresses", sa.JSON(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        # Constraints.
        sa.UniqueConstraint("tenant_id", "id", name="uq_billing_notice_sends_tenant_id_id"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "notice_id"],
            ["billing_notices.tenant_id", "billing_notices.id"],
            name="fk_billing_notice_sends_notice",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint("kind IN ('original', 'resend')", name="ck_billing_notice_sends_kind"),
        sa.CheckConstraint("status IN ('sent', 'failed')", name="ck_billing_notice_sends_status"),
    )
    op.create_index(
        "ix_billing_notice_sends_tenant_notice",
        "billing_notice_sends",
        ["tenant_id", "notice_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_billing_notice_sends_tenant_notice", table_name="billing_notice_sends")
    op.drop_table("billing_notice_sends")
    op.drop_column("billing_notices", "paid_at")
