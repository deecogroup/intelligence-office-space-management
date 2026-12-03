"""Office spaces tables (DC-75): floors, their plan images and the rooms marked on them.

Every table carries `tenant_id` with row-level security (migrations 0032 to 0034), a unique
`(tenant_id, id)` and composite foreign keys that include `tenant_id`, so a row can never
point at another tenant's row. A lease refers to a Directory company the same way.
"""

import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    LargeBinary,
    Numeric,
    Text,
    UniqueConstraint,
    Uuid,
    false,
)
from sqlalchemy.orm import Mapped, mapped_column

from deeco.core.database import Base
from deeco.core.tenancy import TenantRow

FLOOR_STATUSES = ("active", "inactive")
ROOM_STATUSES = ("active", "inactive")
ROOM_KINDS = ("private_office", "cowork")
OUTLINE_SOURCES = ("ai", "staff")
PLAN_CONTENT_TYPES = ("image/png", "image/jpeg", "image/webp")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


class Floor(TenantRow, Base):
    """A floor of the building, for example "Floor 3". Its rooms are marked on its plan."""

    __tablename__ = "offices_floors"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_offices_floors_tenant_id_id"),
        # The service also refuses the same name in another case; this catches a race.
        UniqueConstraint("tenant_id", "name", name="uq_offices_floors_tenant_id_name"),
        CheckConstraint(_in("status", FLOOR_STATUSES), name="status"),
    )

    name: Mapped[str] = mapped_column(Text)
    # Floors are listed by this number, then by name.
    sort_order: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    status: Mapped[str] = mapped_column(Text, default="active", server_default="active")


class FloorPlan(TenantRow, Base):
    """The current plan image of a floor. A new upload replaces it (same row)."""

    __tablename__ = "offices_floor_plans"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_offices_floor_plans_tenant_id_id"),
        # One plan per floor.
        UniqueConstraint("tenant_id", "floor_id", name="uq_offices_floor_plans_tenant_id_floor_id"),
        ForeignKeyConstraint(
            ["tenant_id", "floor_id"],
            ["offices_floors.tenant_id", "offices_floors.id"],
            ondelete="CASCADE",
        ),
        CheckConstraint(_in("content_type", PLAN_CONTENT_TYPES), name="content_type"),
        CheckConstraint("width > 0 AND height > 0", name="size_positive"),
    )

    floor_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    # Checked from the file's own bytes when it was uploaded, never from its name.
    content_type: Mapped[str] = mapped_column(Text)
    size_bytes: Mapped[int] = mapped_column(Integer)
    # In pixels, so the page can keep the plan's shape while it loads.
    width: Mapped[int] = mapped_column(Integer)
    height: Mapped[int] = mapped_column(Integer)
    data: Mapped[bytes] = mapped_column(LargeBinary)
    uploaded_by: Mapped[str] = mapped_column(Text)
    uploaded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Room(TenantRow, Base):
    """A room on a floor: a private office for one company, or a cowork room leased by seat.

    `outline` is a polygon of `[x, y]` points, each a fraction (0 to 1) of the plan's width and
    height, so it fits the plan at any size. Money is whole VND.
    """

    __tablename__ = "offices_rooms"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_offices_rooms_tenant_id_id"),
        # Unique per floor; the service also refuses the same name in another case.
        UniqueConstraint(
            "tenant_id", "floor_id", "name", name="uq_offices_rooms_tenant_id_floor_id_name"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "floor_id"],
            ["offices_floors.tenant_id", "offices_floors.id"],
            ondelete="RESTRICT",
        ),
        CheckConstraint(_in("kind", ROOM_KINDS), name="kind"),
        CheckConstraint(_in("status", ROOM_STATUSES), name="status"),
        CheckConstraint(
            f"outline_source IS NULL OR {_in('outline_source', OUTLINE_SOURCES)}",
            name="outline_source",
        ),
        CheckConstraint("max_seats > 0", name="max_seats_positive"),
        CheckConstraint("car_parking >= 0 AND scooter_parking >= 0", name="parking"),
        CheckConstraint("area_m2 > 0", name="area_positive"),
        CheckConstraint("monthly_fee >= 0", name="monthly_fee"),
        # The service charge per m² is for private offices; a cowork seat fee includes it.
        CheckConstraint(
            "service_fee_per_m2 IS NULL OR (service_fee_per_m2 >= 0 AND kind = 'private_office')",
            name="service_fee",
        ),
        CheckConstraint("deposit_months BETWEEN 0 AND 12", name="deposit_months"),
    )

    floor_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    name: Mapped[str] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(Text)
    max_seats: Mapped[int] = mapped_column(Integer)
    car_parking: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    scooter_parking: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    area_m2: Mapped[Decimal] = mapped_column(Numeric(8, 2))
    # Private office: for the room. Cowork: for one seat. Before VAT.
    monthly_fee: Mapped[int] = mapped_column(BigInteger)
    service_fee_per_m2: Mapped[int | None] = mapped_column(BigInteger)
    # The deposit a lease proposes, in months of fees (DC-77).
    deposit_months: Mapped[int] = mapped_column(Integer, default=2, server_default="2")
    # Codes from `schemas.RoomFeature`, shown in English and Vietnamese by the page.
    features: Mapped[list[str]] = mapped_column(JSON, default=list)
    # For staff only; never sent to the AI or to customers.
    notes: Mapped[str | None] = mapped_column(Text)
    # SQL NULL when there is no outline (not a JSON null), so "has an outline" can be queried.
    outline: Mapped[list[list[float]] | None] = mapped_column(JSON(none_as_null=True))
    outline_source: Mapped[str | None] = mapped_column(Text)
    # Set when a new plan image is uploaded: the outline may no longer fit.
    outline_to_check: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    status: Mapped[str] = mapped_column(Text, default="active", server_default="active")


LLM_CALL_STATUSES = ("ok", "error", "invalid", "refused")


class OfficeLlmCall(TenantRow, Base):
    """One "Detect rooms" call to Claude (DC-76): ids, counts and error codes only, never the
    image or the labels it read. Kept when the floor is deleted (no foreign key)."""

    __tablename__ = "offices_llm_calls"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_offices_llm_calls_tenant_id_id"),
        CheckConstraint(_in("status", LLM_CALL_STATUSES), name="status"),
    )

    floor_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    task: Mapped[str] = mapped_column(Text)
    model: Mapped[str] = mapped_column(Text)
    prompt_version: Mapped[str] = mapped_column(Text)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    output_tokens: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    latency_ms: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(Text)
    error_type: Mapped[str | None] = mapped_column(Text)
    # Rooms the answer suggested, and how many were dropped as invalid.
    rooms_found: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    rooms_dropped: Mapped[int] = mapped_column(Integer, default=0, server_default="0")


LEASE_STATUSES = ("active", "voided")


class RoomLease(TenantRow, Base):
    """A room leased to a customer company (DC-77): a whole private office, or seats in a
    cowork room. Fees, parking and the deposit are copied when the lease is made, so a later
    change to the room does not change the lease. A lease is ended with its last day, or voided
    before it starts; it is never deleted.
    """

    __tablename__ = "offices_room_leases"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_offices_room_leases_tenant_id_id"),
        ForeignKeyConstraint(
            ["tenant_id", "room_id"],
            ["offices_rooms.tenant_id", "offices_rooms.id"],
            name="fk_offices_room_leases_room",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "company_id"],
            ["directory_companies.tenant_id", "directory_companies.id"],
            name="fk_offices_room_leases_company",
            ondelete="RESTRICT",
        ),
        CheckConstraint(_in("kind", ROOM_KINDS), name="kind"),
        CheckConstraint(_in("status", LEASE_STATUSES), name="status"),
        # A private office is leased whole; a cowork lease is a number of seats.
        CheckConstraint(
            "(kind = 'private_office' AND seats IS NULL) OR (kind = 'cowork' AND seats >= 1)",
            name="seats",
        ),
        CheckConstraint("car_parking >= 0 AND scooter_parking >= 0", name="parking"),
        CheckConstraint(
            "monthly_fee >= 0 AND (service_fee IS NULL OR service_fee >= 0) AND deposit >= 0",
            name="money",
        ),
        CheckConstraint("end_date IS NULL OR end_date >= start_date", name="dates"),
        CheckConstraint(
            "deposit_returned_on IS NULL OR (deposit_received_on IS NOT NULL "
            "AND deposit_returned_on >= deposit_received_on)",
            name="deposit_dates",
        ),
        Index("ix_offices_room_leases_room", "tenant_id", "room_id"),
        Index("ix_offices_room_leases_company", "tenant_id", "company_id"),
    )

    room_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    # Refers to Directory's company (composite key with tenant_id), read through its service.
    company_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    kind: Mapped[str] = mapped_column(Text)
    seats: Mapped[int | None] = mapped_column(Integer)
    car_parking: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    scooter_parking: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # Whole VND a month before VAT: the room's fee, or the seat fee × seats for cowork.
    monthly_fee: Mapped[int] = mapped_column(BigInteger)
    # Cowork: the fee for one seat when the lease was made; None for a private office.
    seat_fee: Mapped[int | None] = mapped_column(BigInteger)
    # Private office: service charge per m² × area, a month; None when there is none.
    service_fee: Mapped[int | None] = mapped_column(BigInteger)
    deposit: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    deposit_received_on: Mapped[date | None] = mapped_column(Date)
    deposit_returned_on: Mapped[date | None] = mapped_column(Date)
    start_date: Mapped[date] = mapped_column(Date)
    # The last day of the lease (inclusive); None while it runs with no end set.
    end_date: Mapped[date | None] = mapped_column(Date)
    status: Mapped[str] = mapped_column(Text, default="active", server_default="active")
    voided_reason: Mapped[str | None] = mapped_column(Text)
    # For staff only; never sent to the AI or to customers.
    notes: Mapped[str | None] = mapped_column(Text)
