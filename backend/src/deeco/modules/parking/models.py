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
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    SmallInteger,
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
REPLACEMENT_REASONS = ("lost", "damaged", "chip_fault")
WAITLIST_KINDS = ("new", "swap")
# Waitlist (US-08, US-11): `waiting` and `offered` are in the queue; the rest have left it.
WAITLIST_STATUSES = (
    "waiting",
    "offered",
    "allocated",
    "declined",
    "expired",
    "withdrawn",
    "removed",
)
WAITLIST_ACTIVE = ("waiting", "offered")
# Space holds (US-09): `offered` waits for the customer, `confirmed` means they said yes and
# staff are approving; both keep the space out of availability. The rest have ended.
HOLD_STATUSES = ("offered", "confirmed", "converted", "expired", "declined", "released")
HOLD_ACTIVE = ("offered", "confirmed")
_ACTIVE_HOLD = "status IN ('offered', 'confirmed')"
# US-09: days a customer has to confirm an offer, until BeBee decides (a per-tenant setting).
DEFAULT_OFFER_HOLD_DAYS = 3
# US-08: a new-space entry in the queue (swap entries, US-11, have their own rule).
_ACTIVE_NEW = "kind = 'new' AND status IN ('waiting', 'offered')"


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


class Zone(TenantRow, Base):
    __tablename__ = "parking_zones"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_parking_zones_tenant_id_id"),
        CheckConstraint(_in("vehicle_type", VEHICLE_TYPES), name="vehicle_type"),
        CheckConstraint(_in("status", ZONE_STATUSES), name="status"),
        CheckConstraint("name = trim(name) AND name <> ''", name="name_trimmed"),
        CheckConstraint("next_space_number >= 1", name="next_space_number"),
        Index(
            "uq_parking_zones_tenant_id_name", "tenant_id", func.lower(text("name")), unique=True
        ),
    )

    name: Mapped[str] = mapped_column(Text)
    vehicle_type: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, server_default="active")
    # DC-98: the number the zone's next new space takes (`<name>-<nnn>`); never given twice,
    # even after its space is deleted. Read and raised only by `_set_capacity`.
    next_space_number: Mapped[int] = mapped_column(Integer, server_default="1")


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
    # DC-98: the number before migration 0044 renumbered the space, so the Spaces page
    # search still finds a number a customer quotes. NULL for spaces made since.
    legacy_number: Mapped[str | None] = mapped_column(Text)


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


class AllocationVehicle(TenantRow, Base):
    """Which vehicle used an allocation's space on which days (US-10, #28).

    One row per period, dates inclusive; `valid_to` NULL means open-ended, like the
    allocation. The first row is written with the allocation and the last row always ends on
    the allocation's end date; `change_vehicle` closes the current row the day before the
    effective date and opens one for the new vehicle. Rows of a voided allocation carry
    `voided_at` and count nowhere (not in #28's field list: needed so the exclusion
    constraint in migration 0017 ignores them, as the allocations one does).
    """

    __tablename__ = "parking_allocation_vehicles"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_parking_allocation_vehicles_tenant_id_id"),
        ForeignKeyConstraint(
            ["tenant_id", "allocation_id"],
            ["parking_allocations.tenant_id", "parking_allocations.id"],
            name="fk_parking_allocation_vehicles_allocation_parking_allocations",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "vehicle_id"],
            ["directory_vehicles.tenant_id", "directory_vehicles.id"],
            name="fk_parking_allocation_vehicles_vehicle_directory_vehicles",
            ondelete="RESTRICT",
        ),
        CheckConstraint("valid_to IS NULL OR valid_to >= valid_from", name="dates"),
        CheckConstraint("changed_by = trim(changed_by) AND changed_by <> ''", name="changed_by"),
        Index("ix_parking_allocation_vehicles_allocation_id", "allocation_id", "valid_from"),
        Index("ix_parking_allocation_vehicles_vehicle_id", "vehicle_id"),
        CheckConstraint(
            "card_action IS NULL OR card_action IN ('keep', 'replace')", name="card_action"
        ),
        Index("ix_parking_allocation_vehicles_source_request_id", "tenant_id", "source_request_id"),
    )

    allocation_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    vehicle_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    valid_from: Mapped[date] = mapped_column(Date)
    valid_to: Mapped[date | None] = mapped_column(Date)
    # Staff user (or "system" for imported and seed rows) who approved this period.
    changed_by: Mapped[str] = mapped_column(Text)
    voided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # DC-88: set by `change_vehicle` only. The request staff approved the change from (NULL
    # from the admin portal) and what it did with the card (`keep` or `replace`).
    source_request_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    card_action: Mapped[str | None] = mapped_column(Text)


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
        # One active card per allocation (migration 0017; was "active or locked" in 0004).
        # A vehicle change with a new card (US-10, DC-51 decision 1) leaves the old card
        # locked on the same allocation, still showing the old plate.
        Index(
            "uq_parking_cards_allocation_id_active",
            "allocation_id",
            unique=True,
            postgresql_where=text("status = 'active'"),
            sqlite_where=text("status = 'active'"),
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


class CardReplacement(TenantRow, Base):
    """One card replaced by another on the same vehicle (US-23), with its fee line.

    The row is also the pending charge the month-end notice (US-20) picks up: a fee of 0
    means the chip warranty covered it and nothing is billed. One row per old card, so
    submitting the replacement twice never makes a second new card or fee line.
    """

    __tablename__ = "parking_card_replacements"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_parking_card_replacements_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "old_card_id", name="uq_parking_card_replacements_tenant_id_old_card_id"
        ),
        UniqueConstraint(
            "tenant_id", "new_card_id", name="uq_parking_card_replacements_tenant_id_new_card_id"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "old_card_id"],
            ["parking_cards.tenant_id", "parking_cards.id"],
            name="fk_parking_card_replacements_old_card_parking_cards",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "new_card_id"],
            ["parking_cards.tenant_id", "parking_cards.id"],
            name="fk_parking_card_replacements_new_card_parking_cards",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "allocation_id"],
            ["parking_allocations.tenant_id", "parking_allocations.id"],
            name="fk_parking_card_replacements_allocation_parking_allocations",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "vehicle_id"],
            ["directory_vehicles.tenant_id", "directory_vehicles.id"],
            name="fk_parking_card_replacements_vehicle_directory_vehicles",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "company_id"],
            ["directory_companies.tenant_id", "directory_companies.id"],
            name="fk_parking_card_replacements_company_directory_companies",
            ondelete="RESTRICT",
        ),
        CheckConstraint(_in("reason", REPLACEMENT_REASONS), name="reason"),
        CheckConstraint("old_card_id <> new_card_id", name="different_cards"),
        CheckConstraint(
            "fee_amount >= 0 AND vat_amount >= 0 AND vat_rate_percent >= 0"
            " AND total_amount = fee_amount + vat_amount",
            name="amounts",
        ),
        CheckConstraint(
            "NOT under_warranty OR (reason = 'chip_fault' AND total_amount = 0)",
            name="warranty_is_free",
        ),
        CheckConstraint("note IS NULL OR trim(note) <> ''", name="note_not_blank"),
        Index("ix_parking_card_replacements_vehicle_id", "vehicle_id", "replaced_on"),
        Index("ix_parking_card_replacements_billing_month", "billing_month"),
    )

    old_card_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    new_card_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    allocation_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    vehicle_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    # The allocation's company: who the fee is billed to.
    company_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    reason: Mapped[str] = mapped_column(Text)
    # Chip fault within the old card's warranty (from its issue date, not from the email).
    under_warranty: Mapped[bool] = mapped_column(Boolean)
    # Whole VND: fee before VAT, VAT and total. All 0 when the warranty covers it.
    fee_amount: Mapped[int] = mapped_column(Integer)
    vat_rate_percent: Mapped[int] = mapped_column(Integer)
    vat_amount: Mapped[int] = mapped_column(Integer)
    total_amount: Mapped[int] = mapped_column(Integer)
    # First day of the month whose payment notice carries the fee.
    billing_month: Mapped[date] = mapped_column(Date)
    replaced_on: Mapped[date] = mapped_column(Date)
    note: Mapped[str | None] = mapped_column(Text)
    source_request_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)


class WaitlistEntry(TenantRow, Base):
    """A member waiting for a space of a given vehicle type (US-08, US-11).

    `kind = 'new'` is a fresh request; `kind = 'swap'` keeps the member's current
    space (via `swap_from_allocation_id`) until the new one is allocated (US-11).

    Position is derived (rank among 'waiting'/'offered' entries of the same type
    ordered by queued_at, id) and never stored, so when someone leaves the others move
    up with no update.

    US-08: a new-space customer is queued once: one active `new` entry per company, type
    and plate; per member, type and `request_vehicle` while the plate is not known; and per
    request, type and `request_vehicle`. The plate is kept as text (normalised like
    Directory's) because a new customer's plate is usually not a Directory vehicle yet.

    DC-81: a request for several vehicles has one entry per vehicle still without a space,
    each in its own type's queue; `request_vehicle` numbers a request's entries of one type
    (1, 2, ...), so two scooters with no plate yet are two entries.
    """

    __tablename__ = "parking_waitlist_entries"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_parking_waitlist_entries_tenant_id_id"),
        ForeignKeyConstraint(
            ["tenant_id", "member_id"],
            ["directory_members.tenant_id", "directory_members.id"],
            name="fk_parking_waitlist_entries_member_directory_members",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "vehicle_id"],
            ["directory_vehicles.tenant_id", "directory_vehicles.id"],
            name="fk_parking_waitlist_entries_vehicle_directory_vehicles",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "company_id"],
            ["directory_companies.tenant_id", "directory_companies.id"],
            name="fk_parking_waitlist_entries_company_directory_companies",
            ondelete="RESTRICT",
        ),
        # swap entries must reference the allocation being swapped out of.
        ForeignKeyConstraint(
            ["tenant_id", "swap_from_allocation_id"],
            ["parking_allocations.tenant_id", "parking_allocations.id"],
            name="fk_parking_waitlist_entries_swap_from_allocation",
            ondelete="RESTRICT",
        ),
        CheckConstraint(_in("vehicle_type", VEHICLE_TYPES), name="vehicle_type"),
        CheckConstraint(_in("kind", WAITLIST_KINDS), name="kind"),
        CheckConstraint(_in("status", WAITLIST_STATUSES), name="status"),
        CheckConstraint(
            "kind <> 'swap' OR swap_from_allocation_id IS NOT NULL",
            name="swap_needs_allocation",
        ),
        CheckConstraint(
            "status NOT IN ('declined', 'withdrawn', 'removed') OR"
            " (status_reason IS NOT NULL AND trim(status_reason) <> '')",
            name="closed_needs_reason",
        ),
        CheckConstraint("plate IS NULL OR (plate = trim(plate) AND plate <> '')", name="plate"),
        CheckConstraint("request_vehicle >= 1", name="request_vehicle"),
        Index("ix_parking_waitlist_entries_member_id", "member_id"),
        Index("ix_parking_waitlist_entries_vehicle_type_queued_at", "vehicle_type", "queued_at"),
        Index(
            "uq_parking_waitlist_entries_company_plate_active",
            "tenant_id",
            "company_id",
            "vehicle_type",
            "plate",
            unique=True,
            postgresql_where=text(f"{_ACTIVE_NEW} AND plate IS NOT NULL"),
            sqlite_where=text(f"{_ACTIVE_NEW} AND plate IS NOT NULL"),
        ),
        Index(
            "uq_parking_waitlist_entries_member_no_plate_active",
            "tenant_id",
            "member_id",
            "vehicle_type",
            "request_vehicle",
            unique=True,
            postgresql_where=text(f"{_ACTIVE_NEW} AND plate IS NULL"),
            sqlite_where=text(f"{_ACTIVE_NEW} AND plate IS NULL"),
        ),
        Index(
            "uq_parking_waitlist_entries_request_vehicle_active",
            "tenant_id",
            "request_id",
            "vehicle_type",
            "request_vehicle",
            unique=True,
            postgresql_where=text(f"{_ACTIVE_NEW} AND request_id IS NOT NULL"),
            sqlite_where=text(f"{_ACTIVE_NEW} AND request_id IS NOT NULL"),
        ),
    )

    # Who is waiting.
    member_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    # The vehicle type they want.
    vehicle_type: Mapped[str] = mapped_column(Text)
    # The vehicle they will park (null when not known yet); US-08 links the member's
    # Directory vehicle with the entry's plate when there is one.
    vehicle_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    # US-08: normalised plate (Directory's `normalize_plate`); null until the customer gives it.
    plate: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Copied from the member at creation.
    company_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    # The request that created this entry (null for admin-added entries).
    request_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    # The entry's number among its request's entries of this type (DC-81); 1 without one.
    request_vehicle: Mapped[int] = mapped_column(SmallInteger, server_default="1", default=1)
    # 'new' for a fresh allocation; 'swap' keeps the old space until the new one arrives.
    kind: Mapped[str] = mapped_column(Text, default="new")
    # Required for kind='swap': the allocation the member holds while waiting.
    swap_from_allocation_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    # Sort key; staff may change it (with a reason and audit entry).
    queued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=func.now())
    # Lifecycle.
    status: Mapped[str] = mapped_column(Text, default="waiting")
    # Required for declined / withdrawn / removed.
    status_reason: Mapped[str | None] = mapped_column(Text, nullable=True)


class SpaceHold(TenantRow, Base):
    """A space held for one customer: the first in its vehicle type's queue (US-09,
    `waitlist_entry_id`), or a service request whose details are complete (US-24,
    `request_id` and `company_id`, plain ids: Channels owns the request).

    `held_from` is the first day the space is free (the day after an allocation ends, or
    the request's start date). While the hold is `offered` or `confirmed` the space is not
    free for anyone else; one active hold per space and per waitlist entry (a request may
    hold one space per vehicle). `converted` links the allocation staff approved;
    `declined`, `expired` and `released` hand the space to the next in line.
    """

    __tablename__ = "parking_space_holds"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_parking_space_holds_tenant_id_id"),
        ForeignKeyConstraint(
            ["tenant_id", "space_id"],
            ["parking_spaces.tenant_id", "parking_spaces.id"],
            name="fk_parking_space_holds_space",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "waitlist_entry_id"],
            ["parking_waitlist_entries.tenant_id", "parking_waitlist_entries.id"],
            name="fk_parking_space_holds_waitlist_entry",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "allocation_id"],
            ["parking_allocations.tenant_id", "parking_allocations.id"],
            name="fk_parking_space_holds_allocation",
            ondelete="RESTRICT",
        ),
        CheckConstraint(_in("status", HOLD_STATUSES), name="status"),
        CheckConstraint(
            "status NOT IN ('declined', 'released') OR"
            " (status_reason IS NOT NULL AND trim(status_reason) <> '')",
            name="ended_needs_reason",
        ),
        CheckConstraint(
            "(status = 'converted') = (allocation_id IS NOT NULL)", name="converted_allocation"
        ),
        CheckConstraint(
            "(waitlist_entry_id IS NULL) <> (request_id IS NULL)", name="entry_or_request"
        ),
        CheckConstraint("request_id IS NULL OR company_id IS NOT NULL", name="request_company"),
        Index("ix_parking_space_holds_expires_at", "expires_at"),
        Index("ix_parking_space_holds_request_id", "tenant_id", "request_id"),
        Index(
            "uq_parking_space_holds_space_active",
            "tenant_id",
            "space_id",
            unique=True,
            postgresql_where=text(_ACTIVE_HOLD),
            sqlite_where=text(_ACTIVE_HOLD),
        ),
        Index(
            "uq_parking_space_holds_entry_active",
            "tenant_id",
            "waitlist_entry_id",
            unique=True,
            postgresql_where=text(_ACTIVE_HOLD),
            sqlite_where=text(_ACTIVE_HOLD),
        ),
    )

    space_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    waitlist_entry_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    # US-24: the service request the space is held for, and its company (lease count).
    request_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    company_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    # First day the space is free for this customer.
    held_from: Mapped[date] = mapped_column(Date)
    # End of the last day to confirm (tenant time zone); the daily pass expires it after.
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(Text, default="offered")
    # Required for declined / released.
    status_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Set when converted: the allocation staff approved on this space.
    allocation_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)


class ParkingSettings(TenantRow, Base):
    """Per-tenant Parking settings; a tenant without a row uses the defaults."""

    __tablename__ = "parking_settings"
    __table_args__ = (
        UniqueConstraint("tenant_id", name="uq_parking_settings_tenant_id"),
        CheckConstraint("offer_hold_days BETWEEN 1 AND 30", name="offer_hold_days"),
    )

    # US-09: days a customer has to confirm a held space (BeBee to decide; 3 by default).
    offer_hold_days: Mapped[int] = mapped_column(Integer, default=DEFAULT_OFFER_HOLD_DAYS)
