"""Billing settings: per-tenant VAT percent, editable without a restart.

Adds billing_settings table (one row per tenant) so staff can change the
parking-fee VAT rate from Admin → Rates and settings.  When no row exists the
BILLING_VAT_PERCENT env var is used as the fallback (default 10 %).

DC-61 notice-admin-ops.
"""

import sqlalchemy as sa
from alembic import op

revision = "0033"
down_revision = "0032"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "billing_settings",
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
        sa.Column("vat_percent", sa.Integer(), nullable=False),
        # Constraints.
        sa.UniqueConstraint("tenant_id", "id", name="uq_billing_settings_tenant_id_id"),
        sa.UniqueConstraint("tenant_id", name="uq_billing_settings_tenant_id"),
        sa.CheckConstraint(
            "vat_percent >= 0 AND vat_percent <= 100",
            name="ck_billing_settings_vat_percent",
        ),
    )


def downgrade() -> None:
    op.drop_table("billing_settings")
