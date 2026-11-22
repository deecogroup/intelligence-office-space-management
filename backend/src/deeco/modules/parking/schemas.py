import uuid
from datetime import date, datetime
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, StringConstraints, model_validator


class VehicleType(StrEnum):
    """Same values as Directory `vehicles.vehicle_type`."""

    CAR = "car"
    SCOOTER = "scooter"


class SpaceCandidate(BaseModel):
    space_id: uuid.UUID
    zone_id: uuid.UUID
    zone_name: str
    number: str


class Availability(BaseModel):
    """A snapshot: approval (US-07) checks the space again before allocating it."""

    vehicle_type: VehicleType
    start_date: date
    free_count: int
    candidates: list[SpaceCandidate]
    checked_at: datetime


class ParkedVehicle(BaseModel):
    """A vehicle holding a space in the period, with its current card.

    Company, owner, plate and brand come from Directory.
    """

    vehicle_id: uuid.UUID
    vehicle_type: VehicleType
    # As entered, e.g. "51A-123.45" (template "Số xe").
    plate: str
    brand_model: str | None
    member_id: uuid.UUID
    # Template "Chủ xe".
    member_name: str
    company_id: uuid.UUID
    company_name: str
    allocation_id: uuid.UUID
    zone_name: str
    space_number: str
    start_date: date
    end_date: date | None
    card_code: str | None
    card_status: str | None
    end_reason: str | None = None


class CompanyVehicles(BaseModel):
    company_id: uuid.UUID
    company_name: str
    vehicle_count: int


# Writes (staff actions)

EndReason = Literal["cancelled", "ended_by_staff", "swapped"]
Reason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]


class AllocationCreate(BaseModel):
    """Staff approve a space for a vehicle (US-07). Member and company come from the
    vehicle's owner in Directory."""

    model_config = ConfigDict(extra="forbid")

    vehicle_id: uuid.UUID
    space_id: uuid.UUID
    start_date: date
    end_date: date | None = None
    # Take the next card from stock and issue it to the vehicle.
    issue_card: bool = True
    source_request_id: uuid.UUID | None = None

    @model_validator(mode="after")
    def _dates(self) -> "AllocationCreate":
        if self.end_date is not None and self.end_date < self.start_date:
            raise ValueError("Ngày kết thúc phải từ ngày bắt đầu trở đi.")
        return self


class AllocationUpdate(BaseModel):
    """Correct the dates of a wrong entry; a normal ending goes through `end`."""

    model_config = ConfigDict(extra="forbid")

    start_date: date | None = None
    end_date: date | None = None


class AllocationEnd(BaseModel):
    model_config = ConfigDict(extra="forbid")

    end_date: date
    end_reason: EndReason = "ended_by_staff"


class AllocationVoid(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: Reason
