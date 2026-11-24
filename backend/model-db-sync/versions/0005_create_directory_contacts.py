"""Create directory company emails and member identities (issue #23).

Follows 0003: composite foreign keys, and forced row-level security by `tenant_id` on
PostgreSQL.

CONFIRM(#20, Di): the retrofit's `apply_tenant_rls` has to replace the `tenant_isolation`
policies that 0003, 0004 and this revision create, because a second CREATE POLICY with
the same name fails.
"""

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None

EMAILS = "directory_company_emails"
IDENTITIES = "directory_member_identities"


def _common_columns() -> list[sa.Column]:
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
        sa.Column("status", sa.Text(), server_default="active", nullable=False),
        sa.Column("deactivated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("deactivated_reason", sa.Text(), nullable=True),
    ]


def _removal_checks(table: str) -> list[sa.CheckConstraint]:
    return [
        sa.CheckConstraint("status IN ('active', 'removed')", name=f"ck_{table}_status"),
        sa.CheckConstraint(
            "(status = 'removed') = (deactivated_at IS NOT NULL)", name=f"ck_{table}_removed_at"
        ),
        sa.CheckConstraint(
            "deactivated_at IS NULL OR deactivated_reason IS NOT NULL",
            name=f"ck_{table}_deactivated_reason",
        ),
    ]


def upgrade() -> None:
    op.create_table(
        EMAILS,
        *_common_columns(),
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("email", sa.Text(), nullable=False),
        sa.Column("label", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=f"pk_{EMAILS}"),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{EMAILS}_tenant_id_id"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "company_id"],
            ["directory_companies.tenant_id", "directory_companies.id"],
            name=f"fk_{EMAILS}_tenant_id_directory_companies",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "email = lower(trim(email)) AND email LIKE '%_@_%'", name=f"ck_{EMAILS}_email"
        ),
        *_removal_checks(EMAILS),
    )
    op.create_index(
        f"uq_{EMAILS}_active",
        EMAILS,
        ["tenant_id", "company_id", "email"],
        unique=True,
        postgresql_where=sa.text("status = 'active'"),
        sqlite_where=sa.text("status = 'active'"),
    )
    op.create_index(f"ix_{EMAILS}_company", EMAILS, ["tenant_id", "company_id"])

    op.create_table(
        IDENTITIES,
        *_common_columns(),
        sa.Column("member_id", sa.Uuid(), nullable=False),
        # Text, not an enum: a new channel needs no migration.
        sa.Column("channel", sa.Text(), nullable=False),
        sa.Column("external_id", sa.Text(), nullable=False),
        sa.Column("display_name", sa.Text(), nullable=True),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("verified_by", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=f"pk_{IDENTITIES}"),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{IDENTITIES}_tenant_id_id"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "member_id"],
            ["directory_members.tenant_id", "directory_members.id"],
            name=f"fk_{IDENTITIES}_tenant_id_directory_members",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "channel = lower(trim(channel)) AND channel <> ''", name=f"ck_{IDENTITIES}_channel"
        ),
        sa.CheckConstraint(
            "external_id = trim(external_id) AND external_id <> ''",
            name=f"ck_{IDENTITIES}_external_id",
        ),
        sa.CheckConstraint(
            "channel <> 'email' OR external_id = lower(external_id)",
            name=f"ck_{IDENTITIES}_email_lower",
        ),
        *_removal_checks(IDENTITIES),
    )
    op.create_index(
        f"uq_{IDENTITIES}_active",
        IDENTITIES,
        ["tenant_id", "channel", "external_id"],
        unique=True,
        postgresql_where=sa.text("status = 'active'"),
        sqlite_where=sa.text("status = 'active'"),
    )
    op.create_index(f"ix_{IDENTITIES}_member", IDENTITIES, ["tenant_id", "member_id"])

    if op.get_bind().dialect.name == "postgresql":
        for table in (EMAILS, IDENTITIES):
            op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
            op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
            op.execute(
                f"CREATE POLICY tenant_isolation ON {table} "
                f"USING (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid) "
                f"WITH CHECK (tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid)"
            )


def downgrade() -> None:
    op.drop_table(IDENTITIES)
    op.drop_table(EMAILS)
