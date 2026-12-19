"""The request a vehicle change came from (DC-88).

Adds to parking_allocation_vehicles:
- source_request_id UUID NULL: the service request staff approved the change from (US-10);
  NULL for the first row of an allocation, imports, and changes made in the admin portal.
- card_action TEXT NULL: what the change did with the card ('keep' or 'replace'); NULL on
  rows that are not a vehicle change. Without it the request could not say which it was.
- an index (tenant_id, source_request_id) so a request finds its changes.
"""

import sqlalchemy as sa
from alembic import op

revision = "0043"
down_revision = "0042"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "parking_allocation_vehicles", sa.Column("source_request_id", sa.Uuid(), nullable=True)
    )
    op.add_column("parking_allocation_vehicles", sa.Column("card_action", sa.Text(), nullable=True))
    # Batch mode so SQLite (the default test database) can add the constraint; on
    # PostgreSQL it is the same ALTER TABLE.
    with op.batch_alter_table("parking_allocation_vehicles") as batch:
        batch.create_check_constraint(
            "ck_parking_allocation_vehicles_card_action",
            "card_action IS NULL OR card_action IN ('keep', 'replace')",
        )
    op.create_index(
        "ix_parking_allocation_vehicles_source_request_id",
        "parking_allocation_vehicles",
        ["tenant_id", "source_request_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_parking_allocation_vehicles_source_request_id",
        table_name="parking_allocation_vehicles",
    )
    with op.batch_alter_table("parking_allocation_vehicles") as batch:
        batch.drop_constraint("ck_parking_allocation_vehicles_card_action", type_="check")
    op.drop_column("parking_allocation_vehicles", "card_action")
    op.drop_column("parking_allocation_vehicles", "source_request_id")
