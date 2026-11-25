"""Create parking_waitlist_entries (US-11, US-08).

Revision ID: 0021
Revises: 0020
Create Date: 2026-11-26
"""

import sqlalchemy as sa
from alembic import op

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "parking_waitlist_entries",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            onupdate=sa.func.now(),
            nullable=False,
        ),
        sa.Column("created_by", sa.Text(), server_default="system", nullable=False),
        sa.Column("member_id", sa.Uuid(), nullable=False),
        sa.Column("vehicle_type", sa.Text(), nullable=False),
        sa.Column("vehicle_id", sa.Uuid(), nullable=True),
        sa.Column("company_id", sa.Uuid(), nullable=False),
        sa.Column("request_id", sa.Uuid(), nullable=True),
        sa.Column("kind", sa.Text(), nullable=False, server_default="new"),
        sa.Column("swap_from_allocation_id", sa.Uuid(), nullable=True),
        sa.Column(
            "queued_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("status", sa.Text(), nullable=False, server_default="waiting"),
        sa.Column("status_reason", sa.Text(), nullable=True),
        # Primary key
        sa.PrimaryKeyConstraint("id"),
        # Tenant isolation
        sa.UniqueConstraint("tenant_id", "id", name="uq_parking_waitlist_entries_tenant_id_id"),
        # FK to members
        sa.ForeignKeyConstraint(
            ["tenant_id", "member_id"],
            ["directory_members.tenant_id", "directory_members.id"],
            name="fk_parking_waitlist_entries_member_directory_members",
            ondelete="RESTRICT",
        ),
        # FK to companies
        sa.ForeignKeyConstraint(
            ["tenant_id", "company_id"],
            ["directory_companies.tenant_id", "directory_companies.id"],
            name="fk_parking_waitlist_entries_company_directory_companies",
            ondelete="RESTRICT",
        ),
        # FK to allocation being swapped out of (nullable — only for kind='swap')
        sa.ForeignKeyConstraint(
            ["tenant_id", "swap_from_allocation_id"],
            ["parking_allocations.tenant_id", "parking_allocations.id"],
            name="fk_parking_waitlist_entries_swap_from_allocation",
            ondelete="RESTRICT",
        ),
        # Enum checks
        sa.CheckConstraint(
            "vehicle_type IN ('car', 'scooter')",
            name="vehicle_type",
        ),
        sa.CheckConstraint(
            "kind IN ('new', 'swap')",
            name="kind",
        ),
        sa.CheckConstraint(
            "status IN ('waiting', 'offered', 'allocated', 'declined',"
            " 'expired', 'withdrawn', 'removed')",
            name="status",
        ),
        # swap entries must carry the allocation they are swapping from
        sa.CheckConstraint(
            "kind <> 'swap' OR swap_from_allocation_id IS NOT NULL",
            name="swap_needs_allocation",
        ),
        # declined / withdrawn / removed must give a reason
        sa.CheckConstraint(
            "status NOT IN ('declined', 'withdrawn', 'removed') OR"
            " (status_reason IS NOT NULL AND trim(status_reason) <> '')",
            name="closed_needs_reason",
        ),
    )
    op.create_index(
        "ix_parking_waitlist_entries_member_id",
        "parking_waitlist_entries",
        ["member_id"],
    )
    op.create_index(
        "ix_parking_waitlist_entries_vehicle_type_queued_at",
        "parking_waitlist_entries",
        ["vehicle_type", "queued_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_parking_waitlist_entries_vehicle_type_queued_at",
        table_name="parking_waitlist_entries",
    )
    op.drop_index(
        "ix_parking_waitlist_entries_member_id",
        table_name="parking_waitlist_entries",
    )
    op.drop_table("parking_waitlist_entries")
