"""Create directory companies, members and vehicles (issue #23).

On PostgreSQL the tables get row-level security by `tenant_id`, as Parking does.
"""

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

TABLES = ("directory_companies", "directory_members", "directory_vehicles")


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
        sa.Column("deactivated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("deactivated_reason", sa.Text(), nullable=True),
    ]


def _deactivation_check(table: str) -> sa.CheckConstraint:
    return sa.CheckConstraint(
        "deactivated_at IS NULL OR deactivated_reason IS NOT NULL",
        name=f"ck_{table}_deactivated_reason",
    )


def upgrade() -> None:
    op.create_table(
        "directory_companies",
        *_common_columns(),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("tax_code", sa.Text(), nullable=True),
        sa.Column("billing_address", sa.Text(), nullable=True),
        sa.Column("phone", sa.Text(), nullable=True),
        sa.Column("unit", sa.Text(), nullable=True),
        sa.Column("language", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_directory_companies"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_directory_companies_tenant_id_id"),
        sa.CheckConstraint(
            "name = trim(name) AND name <> ''", name="ck_directory_companies_name_trimmed"
        ),
        sa.CheckConstraint(
            "language IS NULL OR language IN ('vi', 'en')", name="ck_directory_companies_language"
        ),
        _deactivation_check("directory_companies"),
    )
    op.create_index(
        "uq_directory_companies_tenant_id_name",
        "directory_companies",
        ["tenant_id", sa.text("lower(name)")],
        unique=True,
    )

    op.create_table(
        "directory_members",
        *_common_columns(),
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("full_name", sa.Text(), nullable=False),
        sa.Column("email", sa.Text(), nullable=False),
        sa.Column("phone", sa.Text(), nullable=True),
        sa.Column("role", sa.Text(), server_default="member", nullable=False),
        sa.Column("job_title", sa.Text(), nullable=True),
        sa.Column("is_company_contact", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("language", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_directory_members"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_directory_members_tenant_id_id"),
        sa.UniqueConstraint("tenant_id", "email", name="uq_directory_members_tenant_id_email"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "company_id"],
            ["directory_companies.tenant_id", "directory_companies.id"],
            name="fk_directory_members_tenant_id_directory_companies",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "full_name = trim(full_name) AND full_name <> ''",
            name="ck_directory_members_name_trimmed",
        ),
        sa.CheckConstraint(
            "email = lower(trim(email)) AND email LIKE '%_@_%'", name="ck_directory_members_email"
        ),
        sa.CheckConstraint(
            "language IS NULL OR language IN ('vi', 'en')", name="ck_directory_members_language"
        ),
        _deactivation_check("directory_members"),
    )
    op.create_index("ix_directory_members_company_id", "directory_members", ["company_id"])

    op.create_table(
        "directory_vehicles",
        *_common_columns(),
        sa.Column("member_id", sa.Uuid(), nullable=False),
        sa.Column("plate", sa.Text(), nullable=False),
        sa.Column("plate_raw", sa.Text(), nullable=False),
        sa.Column("plate_verified", sa.Boolean(), nullable=False),
        sa.Column("vehicle_type", sa.Text(), nullable=False),
        sa.Column("brand_model", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_directory_vehicles"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_directory_vehicles_tenant_id_id"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "member_id"],
            ["directory_members.tenant_id", "directory_members.id"],
            name="fk_directory_vehicles_tenant_id_directory_members",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "vehicle_type IN ('car', 'scooter')", name="ck_directory_vehicles_vehicle_type"
        ),
        sa.CheckConstraint(
            "plate = upper(plate) AND plate <> ''", name="ck_directory_vehicles_plate_normalised"
        ),
        _deactivation_check("directory_vehicles"),
    )
    op.create_index(
        "uq_directory_vehicles_tenant_id_plate_active",
        "directory_vehicles",
        ["tenant_id", "plate"],
        unique=True,
        postgresql_where=sa.text("deactivated_at IS NULL"),
        sqlite_where=sa.text("deactivated_at IS NULL"),
    )
    op.create_index("ix_directory_vehicles_member_id", "directory_vehicles", ["member_id"])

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
