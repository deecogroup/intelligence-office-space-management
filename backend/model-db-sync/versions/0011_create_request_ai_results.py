"""Create `request_ai_results` (#38, US-03 #44: the AI result per message, with model and
prompt version) and `label_corrections` (US-03: staff relabels, kept as history and as
candidate AI test set cases).

Follows 0006: composite foreign keys that include `tenant_id`, and forced row-level
security by `tenant_id` on PostgreSQL.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None

TABLES = ("request_ai_results", "label_corrections")
Json = sa.JSON().with_variant(JSONB(), "postgresql")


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


def _request_fk(table: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["tenant_id", "request_id"],
        ["requests.tenant_id", "requests.id"],
        name=f"fk_{table}_tenant_id_requests",
        ondelete="RESTRICT",
    )


def upgrade() -> None:
    op.create_table(
        "request_ai_results",
        *_tenant_columns(),
        sa.Column("request_id", sa.Uuid(), nullable=False),
        sa.Column("message_id", sa.Uuid(), nullable=False),
        sa.Column("task", sa.Text(), nullable=False),
        sa.Column("trigger", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("error_type", sa.Text(), nullable=True),
        sa.Column("model", sa.Text(), nullable=True),
        sa.Column("prompt_version", sa.Text(), nullable=False),
        sa.Column("type", sa.Text(), nullable=True),
        sa.Column("output", Json, nullable=True),
        sa.Column("extracted", Json, nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_request_ai_results"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_request_ai_results_tenant_id_id"),
        _request_fk("request_ai_results"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "message_id"],
            ["request_messages.tenant_id", "request_messages.id"],
            name="fk_request_ai_results_tenant_id_request_messages",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "status IN ('ok', 'invalid', 'error')", name="ck_request_ai_results_status"
        ),
        sa.CheckConstraint(
            "trigger IN ('ingest', 'retry', 'relabel')", name="ck_request_ai_results_trigger"
        ),
    )
    op.create_index(
        "ix_request_ai_results_request_id", "request_ai_results", ["request_id", "created_at"]
    )

    op.create_table(
        "label_corrections",
        *_tenant_columns(),
        sa.Column("request_id", sa.Uuid(), nullable=False),
        sa.Column("ai_result_id", sa.Uuid(), nullable=True),
        sa.Column("from_type", sa.Text(), nullable=True),
        sa.Column("from_source", sa.Text(), nullable=True),
        sa.Column("to_type", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_label_corrections"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_label_corrections_tenant_id_id"),
        _request_fk("label_corrections"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "ai_result_id"],
            ["request_ai_results.tenant_id", "request_ai_results.id"],
            name="fk_label_corrections_tenant_id_request_ai_results",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint("trim(reason) <> ''", name="ck_label_corrections_reason_not_blank"),
    )
    op.create_index("ix_label_corrections_request_id", "label_corrections", ["request_id"])

    if op.get_bind().dialect.name == "postgresql":
        for table in TABLES:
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
