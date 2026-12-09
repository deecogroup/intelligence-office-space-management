"""Office spaces API schemas (DC-75). Other modules read office data only through these."""

import uuid
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

NAME_MAX = 60
NOTES_MAX = 2000
OUTLINE_MIN_POINTS = 3
OUTLINE_MAX_POINTS = 50
# Upper bounds that catch a typo (an extra zero), not business limits.
SEATS_MAX = 1000
PARKING_MAX = 1000
AREA_MAX = Decimal("100000")
FEE_MAX = 10_000_000_000

Status = Literal["active", "inactive"]


class RoomKind(StrEnum):
    private_office = "private_office"
    cowork = "cowork"


class RoomFeature(StrEnum):
    """Fixed codes, so the page can show each one in English and Vietnamese."""

    window = "window"
    furnished = "furnished"
    air_conditioning = "air_conditioning"
    meeting_table = "meeting_table"
    private_toilet = "private_toilet"
    lockable = "lockable"


def clean_name(value: str, what: str) -> str:
    """Trim and collapse inner spaces; refuse an empty or long name."""
    name = " ".join(value.split())
    if not name:
        raise ValueError(f"Enter the {what} name.")
    if len(name) > NAME_MAX:
        raise ValueError(f"The {what} name can be at most {NAME_MAX} characters.")
    return name


Point = Annotated[list[Annotated[float, Field(ge=0, le=1)]], Field(min_length=2, max_length=2)]
Outline = Annotated[
    list[Point], Field(min_length=OUTLINE_MIN_POINTS, max_length=OUTLINE_MAX_POINTS)
]
"""A polygon on the plan: `[x, y]` points, each a fraction (0 to 1) of the image's size."""


def _round_outline(outline: list[list[float]] | None) -> list[list[float]] | None:
    # Four decimals is a tenth of a pixel on a 10,000 pixel plan; keeps the JSON small.
    return None if outline is None else [[round(x, 4), round(y, 4)] for x, y in outline]


# Floors


class FloorCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    sort_order: int = Field(default=0, ge=-1000, le=1000)

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        return clean_name(value, "floor")


class FloorUpdate(BaseModel):
    """Only the fields sent change."""

    model_config = ConfigDict(extra="forbid")

    name: str | None = None
    sort_order: int | None = Field(default=None, ge=-1000, le=1000)
    status: Status | None = None

    @field_validator("name")
    @classmethod
    def _name(cls, value: str | None) -> str | None:
        return None if value is None else clean_name(value, "floor")


class PlanInfo(BaseModel):
    """The floor's plan image, without its bytes (`GET .../plan` serves those)."""

    content_type: str
    size_bytes: int
    width: int
    height: int
    uploaded_at: datetime


class FloorRead(BaseModel):
    id: uuid.UUID
    name: str
    sort_order: int
    status: Status
    room_count: int
    # Active rooms whose outline should be checked against a new plan.
    rooms_to_check: int
    plan: PlanInfo | None


# Rooms


class _RoomFields(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_seats: int | None = Field(default=None, ge=1, le=SEATS_MAX)
    car_parking: int | None = Field(default=None, ge=0, le=PARKING_MAX)
    scooter_parking: int | None = Field(default=None, ge=0, le=PARKING_MAX)
    area_m2: Decimal | None = Field(default=None, gt=0, le=AREA_MAX, decimal_places=2)
    # Whole VND before VAT: per room for a private office, per seat for cowork.
    monthly_fee: int | None = Field(default=None, ge=0, le=FEE_MAX)
    service_fee_per_m2: int | None = Field(default=None, ge=0, le=FEE_MAX)
    deposit_months: int | None = Field(default=None, ge=0, le=12)
    features: list[RoomFeature] | None = None
    notes: str | None = Field(default=None, max_length=NOTES_MAX)
    outline: Outline | None = None

    @field_validator("features")
    @classmethod
    def _features(cls, value: list[RoomFeature] | None) -> list[RoomFeature] | None:
        # Keep the order of the fixed list, once each.
        return None if value is None else [f for f in RoomFeature if f in value]

    @field_validator("notes")
    @classmethod
    def _notes(cls, value: str | None) -> str | None:
        return (value or "").strip() or None

    @field_validator("outline")
    @classmethod
    def _outline(cls, value: list[list[float]] | None) -> list[list[float]] | None:
        return _round_outline(value)


class RoomCreate(_RoomFields):
    """A room drawn on a floor's plan (or listed without an outline)."""

    name: str
    kind: RoomKind
    max_seats: int = Field(ge=1, le=SEATS_MAX)
    area_m2: Decimal = Field(gt=0, le=AREA_MAX, decimal_places=2)
    monthly_fee: int = Field(ge=0, le=FEE_MAX)
    # Where the outline came from: drawn by staff, or an AI suggestion staff kept (DC-76).
    outline_source: Literal["ai", "staff"] | None = None

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        return clean_name(value, "room")

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.kind == RoomKind.cowork and self.service_fee_per_m2 is not None:
            raise ValueError("A cowork seat fee includes the service charge; leave it empty.")
        if self.outline is not None and self.outline_source is None:
            self.outline_source = "staff"
        return self


class RoomUpdate(_RoomFields):
    """Only the fields sent change. `outline: null` removes the outline. Sending an outline
    also clears "to check"."""

    name: str | None = None
    kind: RoomKind | None = None
    status: Status | None = None
    outline_source: Literal["ai", "staff"] | None = None

    @field_validator("name")
    @classmethod
    def _name(cls, value: str | None) -> str | None:
        return None if value is None else clean_name(value, "room")


class RoomOccupancy(BaseModel):
    """Who uses the room today (DC-77): running leases only."""

    companies: list[str]
    # Cowork: seats leased today; a private office counts as all its seats.
    seats_used: int
    car_parking_used: int
    scooter_parking_used: int


class RoomRead(BaseModel):
    id: uuid.UUID
    floor_id: uuid.UUID
    name: str
    kind: RoomKind
    max_seats: int
    car_parking: int
    scooter_parking: int
    area_m2: Decimal
    monthly_fee: int
    service_fee_per_m2: int | None
    # Worked out in code: service_fee_per_m2 × area, whole VND rounded half up.
    monthly_service_fee: int | None
    deposit_months: int
    features: list[RoomFeature]
    notes: str | None
    outline: list[list[float]] | None
    outline_source: Literal["ai", "staff"] | None
    outline_to_check: bool
    status: Status
    # DC-77: today's running leases; None when nobody leases the room today.
    occupancy: RoomOccupancy | None = None


# Room detection (DC-76): suggestions only, never saved by the AI.


class RoomSuggestion(BaseModel):
    """A room the AI found on the plan, checked by code. Staff keep, change or discard it."""

    label: str
    # Private office or cowork when the AI could tell; None for a meeting room or unknown.
    kind: RoomKind | None
    kind_hint: Literal["private_office", "cowork", "meeting_room", "unknown"]
    # The area printed on the plan, if any; the AI never estimates one.
    area_m2: Decimal | None
    # Desks the AI counted inside the room on the plan; None when none are drawn.
    desks: int | None = None
    # The suggested max seats: the desks counted, else area ÷ m² per seat (worked out in
    # code), else None. Staff confirm it.
    seats: int | None = None
    seats_source: Literal["desks", "area"] | None = None
    outline: list[list[float]]
    # A room already on this floor with the same name: keeping the suggestion sets its outline.
    existing_room_id: uuid.UUID | None = None


class SeatRule(BaseModel):
    """How the page suggests max seats from an area (`OFFICES_M2_PER_SEAT`)."""

    m2_per_seat: Decimal


class DetectRoomsResult(BaseModel):
    rooms: list[RoomSuggestion]
    # Rooms in the answer whose outline could not be a room on this plan.
    dropped: int
    model: str


# Room leases (DC-77). Money is whole VND a month before VAT, worked out in code.

LeaseStatus = Literal["upcoming", "running", "ended", "voided"]


class LeaseCreate(BaseModel):
    """Lease a room to a company: a private office whole (no seats), or seats in a cowork room.
    Parking defaults to the room's for a private office and to none for cowork. The deposit
    defaults to the room's deposit months × the monthly fees."""

    model_config = ConfigDict(extra="forbid")

    company_id: uuid.UUID
    start_date: date
    end_date: date | None = None
    seats: int | None = Field(default=None, ge=1, le=SEATS_MAX)
    car_parking: int | None = Field(default=None, ge=0, le=PARKING_MAX)
    scooter_parking: int | None = Field(default=None, ge=0, le=PARKING_MAX)
    deposit: int | None = Field(default=None, ge=0, le=FEE_MAX)
    deposit_received_on: date | None = None
    notes: str | None = Field(default=None, max_length=NOTES_MAX)

    @field_validator("notes")
    @classmethod
    def _notes(cls, value: str | None) -> str | None:
        return (value or "").strip() or None

    @model_validator(mode="after")
    def _dates(self) -> Self:
        if self.end_date is not None and self.end_date < self.start_date:
            raise ValueError("The last day is before the first day.")
        return self


class LeaseUpdate(BaseModel):
    """Only the fields sent change. `end_date: null` leaves the lease without an end."""

    model_config = ConfigDict(extra="forbid")

    end_date: date | None = None
    deposit: int | None = Field(default=None, ge=0, le=FEE_MAX)
    deposit_received_on: date | None = None
    deposit_returned_on: date | None = None
    notes: str | None = Field(default=None, max_length=NOTES_MAX)

    @field_validator("notes")
    @classmethod
    def _notes(cls, value: str | None) -> str | None:
        return (value or "").strip() or None


class LeaseVoid(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(max_length=500)

    @field_validator("reason")
    @classmethod
    def _reason(cls, value: str) -> str:
        value = " ".join(value.split())
        if not value:
            raise ValueError("Say why the lease is voided.")
        return value


class LeaseQuote(BaseModel):
    """What a lease of this room would cost a month, and the deposit proposed."""

    kind: RoomKind
    seats: int | None
    seat_fee: int | None
    monthly_fee: int
    service_fee: int | None
    deposit_months: int
    deposit: int
    # Free today and in the future, for the form's hints (the server checks on save).
    free_seats: int | None
    free_car_parking: int
    free_scooter_parking: int


class LeaseRead(BaseModel):
    id: uuid.UUID
    room_id: uuid.UUID
    room_name: str
    floor_id: uuid.UUID
    floor_name: str
    company_id: uuid.UUID
    company_name: str
    kind: RoomKind
    seats: int | None
    car_parking: int
    scooter_parking: int
    monthly_fee: int
    seat_fee: int | None
    service_fee: int | None
    deposit: int
    deposit_received_on: date | None
    deposit_returned_on: date | None
    start_date: date
    end_date: date | None
    status: LeaseStatus
    voided_reason: str | None
    notes: str | None


class RentLine(BaseModel):
    """DC-78, for Billing: what one lease charges in a month. Fees are the lease's own (copied
    when it was made); `rent` and `service` are worked out by day (`rules.prorate`)."""

    lease_id: uuid.UUID
    company_id: uuid.UUID
    room_name: str
    kind: RoomKind
    seats: int | None
    area_m2: Decimal
    # The lease's days in the month, inclusive.
    first_day: date
    last_day: date
    days: int
    days_in_month: int
    monthly_fee: int
    service_fee: int | None
    rent: int
    service: int | None
