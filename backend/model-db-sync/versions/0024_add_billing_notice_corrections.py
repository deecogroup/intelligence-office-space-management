"""Corrected payment notices (US-14, issue #55).

A correction is a new notice for the same company and month that points at the notice it
replaces (`corrects_notice_id`, added in 0008). It is `proposed` until accounting approves
it; approving marks the old notice `superseded`, which is kept and never deleted.

- Statuses: adds `proposed` and `superseded` to the notice status check.
- Who proposed it: `proposed_by` and `proposed_at`, so a second approver can be required.
- One notice per company and month (index from 0022) now counts only the notices in force:
  a proposed correction sits next to the notice it corrects, and a superseded notice next
  to the correction that replaced it. A notice has at most one open (proposed) correction.

Decisions: docs/decisions/DC-55-us-14-correct-wrong-notice.md.
"""

import sqlalchemy as sa
from alembic import op

revision = "0024"
down_revision = "0023"
branch_labels = None
depends_on = None

TABLE = "billing_notices"
# Statuses before and after this migration.
OLD_STATUSES = "('draft', 'approved', 'sent', 'failed')"
NEW_STATUSES = "('draft', 'proposed', 'approved', 'sent', 'failed', 'superseded')"
# Notices that do not count as the company's notice for the month.
NOT_IN_FORCE = "status NOT IN ('proposed', 'superseded')"


def upgrade() -> None:
    is_postgres = op.get_bind().dialect.name == "postgresql"

    # Who proposed a correction, and when (null for notices made by the monthly run).
    op.add_column(TABLE, sa.Column("proposed_by", sa.Text(), nullable=True))
    op.add_column(TABLE, sa.Column("proposed_at", sa.DateTime(timezone=True), nullable=True))

    # Status check: PostgreSQL only, as in 0022 (SQLite cannot alter a check constraint).
    if is_postgres:
        op.execute(f"ALTER TABLE {TABLE} DROP CONSTRAINT IF EXISTS ck_billing_notices_status")
        op.execute(
            f"ALTER TABLE {TABLE} ADD CONSTRAINT ck_billing_notices_status"
            f" CHECK (status IN {NEW_STATUSES})"
        )

    # One notice in force per company and month; proposed and superseded ones do not count.
    op.drop_index("uq_billing_notices_tenant_company_period", table_name=TABLE)
    op.create_index(
        "uq_billing_notices_tenant_company_period",
        TABLE,
        ["tenant_id", "company_id", "period_year", "period_month"],
        unique=True,
        postgresql_where=sa.text(NOT_IN_FORCE),
        sqlite_where=sa.text(NOT_IN_FORCE),
    )
    # At most one open correction per notice, so a double click cannot propose two.
    op.create_index(
        "uq_billing_notices_open_correction",
        TABLE,
        ["tenant_id", "corrects_notice_id"],
        unique=True,
        postgresql_where=sa.text("status = 'proposed'"),
        sqlite_where=sa.text("status = 'proposed'"),
    )


def downgrade() -> None:
    # Fails while corrections exist (two notices for one company and month); remove them
    # first. That is intended: a downgrade must not silently drop a correction.
    is_postgres = op.get_bind().dialect.name == "postgresql"
    op.drop_index("uq_billing_notices_open_correction", table_name=TABLE)
    op.drop_index("uq_billing_notices_tenant_company_period", table_name=TABLE)
    op.create_index(
        "uq_billing_notices_tenant_company_period",
        TABLE,
        ["tenant_id", "company_id", "period_year", "period_month"],
        unique=True,
    )
    if is_postgres:
        op.execute(f"ALTER TABLE {TABLE} DROP CONSTRAINT IF EXISTS ck_billing_notices_status")
        op.execute(
            f"ALTER TABLE {TABLE} ADD CONSTRAINT ck_billing_notices_status"
            f" CHECK (status IN {OLD_STATUSES})"
        )
    op.drop_column(TABLE, "proposed_at")
    op.drop_column(TABLE, "proposed_by")
