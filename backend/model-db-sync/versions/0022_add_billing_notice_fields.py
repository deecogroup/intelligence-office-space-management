"""Add company, status, notice number and send tracking columns to billing_notices.

Also adds line_type to billing_notice_lines to distinguish allocation lines from
one-off card-fee lines, and relaxes the vehicle_type / billing_unit constraints
so card-fee lines (line_type = 'card_fee') may leave those columns NULL.

US-20 (#61): Send monthly payment notices.
"""

import sqlalchemy as sa
from alembic import op

revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None


def upgrade() -> None:
    is_postgres = op.get_bind().dialect.name == "postgresql"

    # --- billing_notices: new columns ---
    # Every notice belongs to exactly one company.
    op.add_column("billing_notices", sa.Column("company_id", sa.Uuid(), nullable=True))
    # Sequential human-readable number, e.g. BEE-2026-11-003.
    op.add_column("billing_notices", sa.Column("notice_number", sa.Text(), nullable=True))
    # Lifecycle: draft → approved → sent | failed.
    op.add_column(
        "billing_notices",
        sa.Column("status", sa.Text(), nullable=True),
    )
    # Backfill defaults for pre-existing rows (there should be none in production yet).
    op.execute("UPDATE billing_notices SET status = 'draft' WHERE status IS NULL")
    # Batch mode: a plain ALTER on PostgreSQL, a table rebuild on SQLite (no ALTER COLUMN).
    with op.batch_alter_table("billing_notices") as batch:
        batch.alter_column("status", existing_type=sa.Text(), nullable=False)

    # Staff user id who approved this notice for sending.
    op.add_column("billing_notices", sa.Column("approved_by", sa.Text(), nullable=True))
    op.add_column(
        "billing_notices",
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
    )
    # When the email was successfully delivered.
    op.add_column(
        "billing_notices",
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
    )
    # Error message if the send attempt failed.
    op.add_column("billing_notices", sa.Column("failed_reason", sa.Text(), nullable=True))
    # Email address the notice was sent to (snapshot: company email may change later).
    op.add_column("billing_notices", sa.Column("email_to", sa.Text(), nullable=True))

    # Check constraint on status (PostgreSQL only; SQLite ignores ADD CONSTRAINT CHECK).
    if is_postgres:
        op.execute(
            "ALTER TABLE billing_notices ADD CONSTRAINT ck_billing_notices_status"
            " CHECK (status IN ('draft', 'approved', 'sent', 'failed'))"
        )
    # One notice per company per billing period per tenant.
    # Use create_index (unique=True) instead of create_unique_constraint: the latter
    # calls ADD CONSTRAINT which SQLite doesn't support outside batch mode.
    op.create_index(
        "uq_billing_notices_tenant_company_period",
        "billing_notices",
        ["tenant_id", "company_id", "period_year", "period_month"],
        unique=True,
    )

    # --- billing_notice_lines: add line_type, relax vehicle/unit constraints ---
    # 'allocation' lines carry vehicle_type and billing_unit.
    # 'card_fee' lines carry only the monetary amounts (vehicle_type and billing_unit are NULL).
    op.add_column(
        "billing_notice_lines",
        sa.Column("line_type", sa.Text(), nullable=True),
    )
    op.execute("UPDATE billing_notice_lines SET line_type = 'allocation' WHERE line_type IS NULL")
    with op.batch_alter_table("billing_notice_lines") as batch:
        batch.alter_column("line_type", existing_type=sa.Text(), nullable=False)

    if is_postgres:
        op.execute(
            "ALTER TABLE billing_notice_lines ADD CONSTRAINT ck_billing_notice_lines_line_type"
            " CHECK (line_type IN ('allocation', 'card_fee'))"
        )

    # Drop old CHECK on vehicle_type and billing_unit so card_fee lines may be NULL.
    # Use IF EXISTS: the constraint may not be present if the table was created without it.
    if is_postgres:
        op.execute(
            "ALTER TABLE billing_notice_lines"
            " DROP CONSTRAINT IF EXISTS ck_billing_notice_lines_vehicle_type"
        )
        op.execute(
            "ALTER TABLE billing_notice_lines"
            " DROP CONSTRAINT IF EXISTS ck_billing_notice_lines_billing_unit"
        )
    with op.batch_alter_table("billing_notice_lines") as batch:
        batch.alter_column("vehicle_type", existing_type=sa.Text(), nullable=True)
        batch.alter_column("billing_unit", existing_type=sa.Text(), nullable=True)

    # Re-add the constraints with NULL allowed for card_fee lines.
    if is_postgres:
        op.execute(
            "ALTER TABLE billing_notice_lines"
            " ADD CONSTRAINT ck_billing_notice_lines_vehicle_type"
            " CHECK (line_type = 'card_fee' OR vehicle_type IN ('car', 'scooter'))"
        )
        op.execute(
            "ALTER TABLE billing_notice_lines"
            " ADD CONSTRAINT ck_billing_notice_lines_billing_unit"
            " CHECK (line_type = 'card_fee' OR billing_unit IN ('full_month', 'half_month'))"
        )

    # Optional: store description for card_fee lines (e.g. card code, reason).
    op.add_column(
        "billing_notice_lines",
        sa.Column("description", sa.Text(), nullable=True),
    )


def downgrade() -> None:
    is_postgres = op.get_bind().dialect.name == "postgresql"

    # Reverse billing_notice_lines changes first.
    op.drop_column("billing_notice_lines", "description")
    if is_postgres:
        op.execute(
            "ALTER TABLE billing_notice_lines"
            " DROP CONSTRAINT IF EXISTS ck_billing_notice_lines_vehicle_type"
        )
        op.execute(
            "ALTER TABLE billing_notice_lines"
            " DROP CONSTRAINT IF EXISTS ck_billing_notice_lines_billing_unit"
        )
    with op.batch_alter_table("billing_notice_lines") as batch:
        batch.alter_column("vehicle_type", existing_type=sa.Text(), nullable=False)
        batch.alter_column("billing_unit", existing_type=sa.Text(), nullable=False)
    if is_postgres:
        op.execute(
            "ALTER TABLE billing_notice_lines"
            " ADD CONSTRAINT ck_billing_notice_lines_vehicle_type"
            " CHECK (vehicle_type IN ('car', 'scooter'))"
        )
        op.execute(
            "ALTER TABLE billing_notice_lines"
            " ADD CONSTRAINT ck_billing_notice_lines_billing_unit"
            " CHECK (billing_unit IN ('full_month', 'half_month'))"
        )
    if is_postgres:
        op.execute(
            "ALTER TABLE billing_notice_lines"
            " DROP CONSTRAINT IF EXISTS ck_billing_notice_lines_line_type"
        )
    op.drop_column("billing_notice_lines", "line_type")

    # Reverse billing_notices changes.
    # Unique index: drop on all DBs (was added as an index in upgrade).
    op.drop_index("uq_billing_notices_tenant_company_period", table_name="billing_notices")
    if is_postgres:
        op.execute(
            "ALTER TABLE billing_notices DROP CONSTRAINT IF EXISTS ck_billing_notices_status"
        )
    op.drop_column("billing_notices", "email_to")
    op.drop_column("billing_notices", "failed_reason")
    op.drop_column("billing_notices", "sent_at")
    op.drop_column("billing_notices", "approved_at")
    op.drop_column("billing_notices", "approved_by")
    op.drop_column("billing_notices", "status")
    op.drop_column("billing_notices", "notice_number")
    op.drop_column("billing_notices", "company_id")
