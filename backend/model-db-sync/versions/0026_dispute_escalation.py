"""Escalate an unclear fee dispute to accounting (US-15, issue #56).

- `requests.assigned_group`: the group a request is with besides staff; only `accounting`
  for now (a dispute the recheck cannot settle). `assigned_at` is when it was assigned and
  `handback_note` what accounting wrote when they handed it back. The existing
  `assigned_to` (0006, a staff user id, never used) is left for assigning a person.
- `billing_dispute_escalations`: one row per dispute sent to accounting: the request, the
  notice, the recheck's reason and accounting's outcome (`open` until they set it).
  `request_id` is a plain uuid: Channels owns requests.

Follows 0006: unique `(tenant_id, id)` and forced row-level security by `tenant_id` on
PostgreSQL. Decisions: docs/decisions/DC-56-us-15-escalate-dispute.md.
"""

import sqlalchemy as sa
from alembic import op

revision = "0026"
down_revision = "0025"
branch_labels = None
depends_on = None

REQUESTS = "requests"
ESCALATIONS = "billing_dispute_escalations"
GROUPS = "('accounting')"
STATUSES = "('open', 'mismatch', 'notice_correct', 'handed_back')"


def upgrade() -> None:
    with op.batch_alter_table(REQUESTS) as batch:
        batch.add_column(sa.Column("assigned_group", sa.Text(), nullable=True))
        batch.add_column(sa.Column("assigned_at", sa.DateTime(timezone=True), nullable=True))
        batch.add_column(sa.Column("handback_note", sa.Text(), nullable=True))
        batch.create_check_constraint(
            "ck_requests_assigned_group", f"assigned_group IS NULL OR assigned_group IN {GROUPS}"
        )
    op.create_index(
        "ix_requests_tenant_id_assigned_group", REQUESTS, ["tenant_id", "assigned_group"]
    )

    op.create_table(
        ESCALATIONS,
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
        sa.Column("notice_id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.Text(), server_default="open", nullable=False),
        sa.Column("recheck_reason", sa.Text(), nullable=True),
        sa.Column("outcome_note", sa.Text(), nullable=True),
        sa.Column("resolved_by", sa.Text(), nullable=True),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id", name=f"pk_{ESCALATIONS}"),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{ESCALATIONS}_tenant_id_id"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "notice_id"],
            ["billing_notices.tenant_id", "billing_notices.id"],
            name=f"fk_{ESCALATIONS}_tenant_id_billing_notices",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(f"status IN {STATUSES}", name=f"ck_{ESCALATIONS}_status"),
        sa.CheckConstraint(
            "(status = 'open') = (resolved_at IS NULL)", name=f"ck_{ESCALATIONS}_resolved"
        ),
    )
    op.create_index(
        f"ix_{ESCALATIONS}_tenant_id_notice_id", ESCALATIONS, ["tenant_id", "notice_id"]
    )
    # At most one open escalation per request and notice: asking twice returns it.
    op.create_index(
        f"uq_{ESCALATIONS}_open",
        ESCALATIONS,
        ["tenant_id", "request_id", "notice_id"],
        unique=True,
        postgresql_where=sa.text("status = 'open'"),
        sqlite_where=sa.text("status = 'open'"),
    )

    if op.get_bind().dialect.name == "postgresql":
        op.execute(f"ALTER TABLE {ESCALATIONS} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {ESCALATIONS} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_isolation ON {ESCALATIONS} "
            f"USING (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid) "
            f"WITH CHECK (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)"
        )


def downgrade() -> None:
    op.drop_index(f"uq_{ESCALATIONS}_open", table_name=ESCALATIONS)
    op.drop_index(f"ix_{ESCALATIONS}_tenant_id_notice_id", table_name=ESCALATIONS)
    op.drop_table(ESCALATIONS)
    op.drop_index("ix_requests_tenant_id_assigned_group", table_name=REQUESTS)
    with op.batch_alter_table(REQUESTS) as batch:
        batch.drop_constraint("ck_requests_assigned_group", type_="check")
        batch.drop_column("handback_note")
        batch.drop_column("assigned_at")
        batch.drop_column("assigned_group")
