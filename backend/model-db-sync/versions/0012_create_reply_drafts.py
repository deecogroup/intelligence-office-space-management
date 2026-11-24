"""Create `reply_drafts` (US-04 #45: the AI reply draft per request, in the customer's
language, with every earlier draft kept as history) and allow the `reply` trigger on
`request_ai_results` (a customer reply is read again, so the latest email sets the
language).

Follows 0006: composite foreign keys that include `tenant_id`, and forced row-level
security by `tenant_id` on PostgreSQL.
"""

import sqlalchemy as sa
from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None

TABLE = "reply_drafts"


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
        sa.Column("language", sa.Text(), nullable=False),
        sa.Column("detected_language", sa.Text(), nullable=True),
        sa.Column("language_note", sa.Text(), nullable=True),
        sa.Column("trigger", sa.Text(), nullable=False),
        sa.Column("instruction", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("subject", sa.Text(), nullable=True),
        sa.Column("body", sa.Text(), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("error_type", sa.Text(), nullable=True),
        sa.Column("model", sa.Text(), nullable=True),
        sa.Column("prompt_version", sa.Text(), nullable=False),
        sa.Column("replaced_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id", name=f"pk_{TABLE}"),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{TABLE}_tenant_id_id"),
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
        sa.CheckConstraint("language IN ('vi', 'en')", name=f"ck_{TABLE}_language"),
        sa.CheckConstraint(
            "trigger IN ('auto', 'staff', 'language_switch')", name=f"ck_{TABLE}_trigger"
        ),
        sa.CheckConstraint(
            "status IN ('current', 'replaced', 'failed')", name=f"ck_{TABLE}_status"
        ),
        sa.CheckConstraint(
            "status = 'failed' OR body IS NOT NULL", name=f"ck_{TABLE}_body_unless_failed"
        ),
    )
    op.create_index(f"ix_{TABLE}_request_id", TABLE, ["request_id", "created_at"])
    # At most one current draft per request.
    op.create_index(
        f"uq_{TABLE}_one_current",
        TABLE,
        ["tenant_id", "request_id"],
        unique=True,
        postgresql_where=sa.text("status = 'current'"),
        sqlite_where=sa.text("status = 'current'"),
    )

    with op.batch_alter_table("request_ai_results") as batch:
        batch.drop_constraint("ck_request_ai_results_trigger", type_="check")
        batch.create_check_constraint(
            "ck_request_ai_results_trigger", "trigger IN ('ingest', 'retry', 'relabel', 'reply')"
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
    # Rows are kept (a relabel may point at one); a reply run reads like a retry.
    op.execute("UPDATE request_ai_results SET trigger = 'retry' WHERE trigger = 'reply'")
    with op.batch_alter_table("request_ai_results") as batch:
        batch.drop_constraint("ck_request_ai_results_trigger", type_="check")
        batch.create_check_constraint(
            "ck_request_ai_results_trigger", "trigger IN ('ingest', 'retry', 'relabel')"
        )
    op.drop_table(TABLE)
