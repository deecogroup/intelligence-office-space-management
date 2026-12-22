"""Attachment scans (US-32 #99).

- `attachment_scans`: one row per PNG, JPEG, CSV, Excel or PDF file attached to a customer
  email: its status, the rows read from it (owner name, plate, start date, brand, one per
  vehicle), which of those fields it has, and staff's decision (`continue` or `ignore`).
  The file itself is not kept. Unique per message and attachment index, so a file is
  scanned once.

Follows 0006: unique `(tenant_id, id)`, foreign keys with the tenant, and forced row-level
security by `tenant_id` on PostgreSQL.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0046"
down_revision = "0045"
branch_labels = None
depends_on = None

TABLE = "attachment_scans"
_JSON = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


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
        sa.Column("request_id", sa.Uuid(), nullable=False),
        sa.Column("message_id", sa.Uuid(), nullable=False),
        sa.Column("attachment_index", sa.Integer(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), server_default="pending", nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("rows", _JSON, nullable=False),
        sa.Column("fields_found", _JSON, nullable=False),
        sa.Column("rows_cut", sa.Integer(), server_default="0", nullable=False),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("scanned_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("decision", sa.Text(), nullable=True),
        sa.Column("decided_by", sa.Text(), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id", name=f"pk_{TABLE}"),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{TABLE}_tenant_id_id"),
        sa.UniqueConstraint("tenant_id", "message_id", "attachment_index", name=f"uq_{TABLE}_file"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "request_id"],
            ["requests.tenant_id", "requests.id"],
            name=f"fk_{TABLE}_tenant_id_requests",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "message_id"],
            ["request_messages.tenant_id", "request_messages.id"],
            name=f"fk_{TABLE}_tenant_id_request_messages",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "kind IN ('spreadsheet', 'csv', 'image', 'pdf')", name=f"ck_{TABLE}_kind"
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'found', 'nothing_found', 'unreadable', 'failed')",
            name=f"ck_{TABLE}_status",
        ),
        sa.CheckConstraint(
            "decision IS NULL OR decision IN ('continue', 'ignore')",
            name=f"ck_{TABLE}_decision",
        ),
    )
    op.create_index(f"ix_{TABLE}_request_id", TABLE, ["request_id"])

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
