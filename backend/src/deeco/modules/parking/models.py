"""Parking tables.

Every table carries `tenant_id` with row-level security, a unique `(tenant_id, id)` and
composite foreign keys that include `tenant_id`, so a row can never point at another
tenant's row. Member, vehicle and company ids refer to Directory (#23) with `ON DELETE RESTRICT`
(migration 0004, after Directory in 0003).

PostgreSQL-only parts live in the migration, not here: the `btree_gist` extension, the
exclusion constraints that refuse double booking, and the row-level security policies.
"""

import uuid
from datetime import date, datetime

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from deeco.core.database import Base
from deeco.core.tenancy import TenantRow

VEHICLE_TYPES = ("car", "scooter")
ZONE_STATUSES = ("active", "inactive")
SPACE_STATUSES = ("active", "disabled")
CARD_STATUSES = ("in_stock", "active", "locked", "lost", "damaged", "retired")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


class Zone(TenantRow, Base):
    __tablename__ = "parking_zones"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_parking_zones_tenant_id_id"),
        CheckConstraint(_in("vehicle_type", VEHICLE_TYPES), name="vehicle_type"),
        CheckConstraint(_in("status", ZONE_STATUSES), name="status"),
        CheckConstraint("name = trim(name) AND name <> ''", name="name_trimmed"),
        Index(
            "uq_parking_zones_tenant_id_name", "tenant_id", func.lower(text("name")), unique=True
        ),
    )

    name: Mapped[str] = mapped_column(Text)
    vehicle_type: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, server_default="active")


class Space(TenantRow, Base):
    __tablename__ = "parking_spaces"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_parking_spaces_tenant_id_id"),
        ForeignKeyConstraint(
            ["tenant_id", "zone_id"],
            ["parking_zones.tenant_id", "parking_zones.id"],
            ondelete="RESTRICT",
        ),
        CheckConstraint(_in("status", SPACE_STATUSES), name="status"),
        CheckConstraint("number = trim(number) AND number <> ''", name="number_trimmed"),
        CheckConstraint(
            "status = 'active' OR (disabled_reason IS NOT NULL AND trim(disabled_reason) <> '')",
            name="disabled_reason",
        ),
        Index(
            "uq_parking_spaces_zone_id_number",
            "tenant_id",
            "zone_id",
            func.lower(text("number")),
            unique=True,
        ),
    )

    zone_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    number: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, server_default="active")
    disabled_reason: Mapped[str | None] = mapped_column(Text)


class Allocation(TenantRow, Base):
    """A named member's tenancy of one space for one vehicle; dates are inclusive."""

    __tablename__ = "parking_allocations"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_parking_allocations_tenant_id_id"),
        ForeignKeyConstraint(
            ["tenant_id", "space_id"],
            ["parking_spaces.tenant_id", "parking_spaces.id"],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "member_id"],
            ["directory_members.tenant_id", "directory_members.id"],
            name="fk_parking_allocations_member_directory_members",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "vehicle_id"],
            ["directory_vehicles.tenant_id", "directory_vehicles.id"],
            name="fk_parking_allocations_vehicle_directory_vehicles",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "company_id"],
            ["directory_companies.tenant_id", "directory_companies.id"],
            name="fk_parking_allocations_company_directory_companies",
            ondelete="RESTRICT",
        ),
        CheckConstraint("end_date IS NULL OR end_date >= start_date", name="dates"),
        CheckConstraint(
            "voided_at IS NULL OR (voided_reason IS NOT NULL AND trim(voided_reason) <> '')",
            name="voided_reason",
        ),
        Index("ix_parking_allocations_space_id", "space_id"),
        Index("ix_parking_allocations_vehicle_id", "vehicle_id"),
        Index("ix_parking_allocations_member_id", "member_id"),
    )

    space_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    member_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    vehicle_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    # Copied from the member at creation and never updated.
    company_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    start_date: Mapped[date] = mapped_column(Date)
    end_date: Mapped[date | None] = mapped_column(Date)
    # cancelled, swapped or ended_by_staff; checked in code.
    end_reason: Mapped[str | None] = mapped_column(Text)
    source_request_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    approved_by: Mapped[str | None] = mapped_column(Text)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ended_processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    voided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    voided_reason: Mapped[str | None] = mapped_column(Text)


class Card(TenantRow, Base):
    """A building-issued parking card (template column "Mã thẻ")."""

    __tablename__ = "parking_cards"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_parking_cards_tenant_id_id"),
        UniqueConstraint("tenant_id", "code", name="uq_parking_cards_tenant_id_code"),
        ForeignKeyConstraint(
            ["tenant_id", "allocation_id"],
            ["parking_allocations.tenant_id", "parking_allocations.id"],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "vehicle_id"],
            ["directory_vehicles.tenant_id", "directory_vehicles.id"],
            name="fk_parking_cards_vehicle_directory_vehicles",
            ondelete="RESTRICT",
        ),
        CheckConstraint(_in("status", CARD_STATUSES), name="status"),
        CheckConstraint("code = upper(trim(code)) AND code <> ''", name="code_normalised"),
        CheckConstraint(
            "(status = 'in_stock' AND allocation_id IS NULL AND vehicle_id IS NULL)"
            " OR (status IN ('active', 'locked', 'lost', 'damaged')"
            " AND allocation_id IS NOT NULL AND vehicle_id IS NOT NULL)"
            " OR status = 'retired'",
            name="links",
        ),
        CheckConstraint(
            "warranty_ends_on IS NULL OR issued_on IS NOT NULL", name="warranty_needs_issue"
        ),
        Index(
            "uq_parking_cards_allocation_id_current",
            "allocation_id",
            unique=True,
            postgresql_where=text("status IN ('active', 'locked')"),
            sqlite_where=text("status IN ('active', 'locked')"),
        ),
        Index(
            "uq_parking_cards_vehicle_id_active",
            "vehicle_id",
            unique=True,
            postgresql_where=text("status = 'active'"),
            sqlite_where=text("status = 'active'"),
        ),
    )

    code: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, server_default="in_stock")
    allocation_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    # For an active card this equals the allocation's current vehicle (kept by code).
    vehicle_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    issued_on: Mapped[date | None] = mapped_column(Date)
    # issued_on + 6 months, stored at issue; covers chip faults only.
    warranty_ends_on: Mapped[date | None] = mapped_column(Date)


class CardEvent(TenantRow, Base):
    """One change of a card: added to stock, issued, locked, unlocked, lost, retired...

    `allocation_id` and `vehicle_id` are who held the card when the change happened, so the
    history still shows the holder after the card moved on. Rows are only ever added.
    """

    __tablename__ = "parking_card_events"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_parking_card_events_tenant_id_id"),
        ForeignKeyConstraint(
            ["tenant_id", "card_id"],
            ["parking_cards.tenant_id", "parking_cards.id"],
            name="fk_parking_card_events_card_parking_cards",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "allocation_id"],
            ["parking_allocations.tenant_id", "parking_allocations.id"],
            name="fk_parking_card_events_allocation_parking_allocations",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "vehicle_id"],
            ["directory_vehicles.tenant_id", "directory_vehicles.id"],
            name="fk_parking_card_events_vehicle_directory_vehicles",
            ondelete="RESTRICT",
        ),
        CheckConstraint(_in("to_status", CARD_STATUSES), name="to_status"),
        CheckConstraint(
            f"from_status IS NULL OR {_in('from_status', CARD_STATUSES)}", name="from_status"
        ),
        CheckConstraint("reason IS NULL OR trim(reason) <> ''", name="reason_not_blank"),
        Index("ix_parking_card_events_card_id", "card_id", "occurred_at"),
    )

    card_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    # added, issued, locked, unlocked, lost, damaged, retired, returned_to_stock; checked in code.
    action: Mapped[str] = mapped_column(Text)
    # NULL when the card was added to stock.
    from_status: Mapped[str | None] = mapped_column(Text)
    to_status: Mapped[str] = mapped_column(Text)
    reason: Mapped[str | None] = mapped_column(Text)
    allocation_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    vehicle_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    # Set in code, not by the database: several events of one transaction keep their order.
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
