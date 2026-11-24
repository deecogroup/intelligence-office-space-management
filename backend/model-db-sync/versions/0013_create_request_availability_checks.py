"""Create `request_availability_checks` (US-05 #46: the free-space check for a New space
request, a snapshot from Parking's `check_availability`, kept per check).

Follows 0006: composite foreign key that includes `tenant_id`, and forced row-level
security by `tenant_id` on PostgreSQL.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None

TABLE = "request_availability_checks"
Json = sa.JSON().with_variant(JSONB(), "postgresql")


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
        sa.Column("trigger", sa.Text(), nullable=False),
        sa.Column("vehicle_type", sa.Text(), nullable=False),
        sa.Column("start_date", sa.Date(), nullable=False),
        sa.Column("start_date_source", sa.Text(), nullable=False),
        sa.Column("free_count", sa.Integer(), nullable=False),
        sa.Column("candidates", Json, nullable=False),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=f"pk_{TABLE}"),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{TABLE}_tenant_id_id"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "request_id"],
            ["requests.tenant_id", "requests.id"],
            name=f"fk_{TABLE}_tenant_id_requests",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "trigger IN ('labelled', 'details_updated', 'staff')", name=f"ck_{TABLE}_trigger"
        ),
        sa.CheckConstraint("vehicle_type IN ('car', 'scooter')", name=f"ck_{TABLE}_vehicle_type"),
        sa.CheckConstraint(
            "start_date_source IN ('requested', 'earliest')", name=f"ck_{TABLE}_start_source"
        ),
        sa.CheckConstraint("free_count >= 0", name=f"ck_{TABLE}_free_count"),
    )
    op.create_index(f"ix_{TABLE}_request_id", TABLE, ["request_id", "checked_at"])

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
