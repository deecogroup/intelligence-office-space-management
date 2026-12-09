"""Help assistant answers (DC-85).

- `help_questions`: one row per question the help assistant sent to the AI: a hash of the
  cleaned-up question and the guide ids (`question_key`, never the text) and the guide it
  picked. Gives saved answers and the daily count per staff user.

Follows 0006: unique `(tenant_id, id)` and forced row-level security by `tenant_id` on
PostgreSQL.
"""

import sqlalchemy as sa
from alembic import op

revision = "0037"
down_revision = "0036"
branch_labels = None
depends_on = None

TABLE = "help_questions"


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
        sa.Column("question_key", sa.Text(), nullable=False),
        sa.Column("guide_id", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=f"pk_{TABLE}"),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{TABLE}_tenant_id_id"),
    )
    op.create_index(f"ix_{TABLE}_tenant_id_question_key", TABLE, ["tenant_id", "question_key"])
    op.create_index(
        f"ix_{TABLE}_tenant_id_created_by_created_at",
        TABLE,
        ["tenant_id", "created_by", "created_at"],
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
