"""Blocked senders (DC-82, US-02 follow-up).

- `blocked_senders`: an address (`name@example.com`) or a whole domain (`example.com`) staff
  blocked. Mail from it is stored in `inbound_ignored` (reason `blocked_sender`) at ingest
  and never becomes a request. Lower case, one row per tenant and value.

Follows 0006: unique `(tenant_id, id)` and forced row-level security by `tenant_id` on
PostgreSQL.
"""

import sqlalchemy as sa
from alembic import op

revision = "0034"
down_revision = "0033"
branch_labels = None
depends_on = None

TABLE = "blocked_senders"


def upgrade() -> None:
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
        sa.Column("value", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("note", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=f"pk_{TABLE}"),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{TABLE}_tenant_id_id"),
        sa.UniqueConstraint("tenant_id", "value", name=f"uq_{TABLE}_tenant_id_value"),
        sa.CheckConstraint("kind IN ('address', 'domain')", name=f"ck_{TABLE}_kind"),
        sa.CheckConstraint("value = lower(trim(value)) AND value <> ''", name=f"ck_{TABLE}_value"),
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
