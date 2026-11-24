import uuid
from datetime import datetime
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, StringConstraints, field_validator


class _Read(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    deactivated_at: datetime | None
    deactivated_reason: str | None = None


class CompanyRead(_Read):
    name: str
    tax_code: str | None
    billing_address: str | None
    phone: str | None
    unit: str | None
    language: str | None
    # None means no limit set.
    car_space_limit: int | None
    scooter_space_limit: int | None


class MemberRead(_Read):
    company_id: uuid.UUID
    full_name: str
    email: str
    phone: str | None
    role: str
    job_title: str | None
    is_company_contact: bool
    language: str | None


class VehicleRead(_Read):
    member_id: uuid.UUID
    plate: str
    plate_raw: str
    plate_verified: bool
    vehicle_type: str
    brand_model: str | None


class MemberDetail(MemberRead):
    company: CompanyRead


class VehicleDetail(VehicleRead):
    member: MemberRead
    company: CompanyRead


class RequestType(StrEnum):
    """The labels of US-03. CONFIRM(#44, Bao): that Channels stores these values."""

    NEW_SPACE = "new_space"
    CHANGE_VEHICLE = "change_vehicle"
    ADJUST_SPACE = "adjust_space"
    CANCEL_SPACE = "cancel_space"
    FEE_DISPUTE = "fee_dispute"
    CARD_REPLACEMENT = "card_replacement"
    OTHER = "other"


PermissionCode = Literal[
    "allowed",
    "member_not_active",
    "role_not_allowed",
    # Not a refusal of the person: ask which vehicle, then check again.
    "vehicle_required",
    # Also used for unknown vehicles, so a reply never reveals another company's plate.
    "vehicle_not_in_company",
    "not_vehicle_owner",
]


class PermissionResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    allowed: bool
    code: PermissionCode
    reason: str | None = None


# Writes. Text is trimmed; empty optional text becomes null.

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Language = Literal["vi", "en"]
Role = Literal["administrator", "member"]
VehicleType = Literal["car", "scooter"]
# Whole spaces; the upper bound only catches typing mistakes.
SpaceLimit = Annotated[int, Field(ge=0, le=10_000, strict=True)]


def _blank_to_none(value: object) -> object:
    return None if isinstance(value, str) and not value.strip() else value


class _Write(BaseModel):
    model_config = ConfigDict(extra="forbid")

    @field_validator("*", mode="before")
    @classmethod
    def _optional_blank(cls, value: object, info) -> object:
        field = cls.model_fields[info.field_name]
        return value if field.is_required() else _blank_to_none(value)


class CompanyCreate(_Write):
    name: Text
    tax_code: Text | None = None
    billing_address: Text | None = None
    phone: Text | None = None
    unit: Text | None = None
    language: Language | None = None
    car_space_limit: SpaceLimit | None = None
    scooter_space_limit: SpaceLimit | None = None


class CompanyUpdate(_Write):
    name: Text | None = None
    tax_code: Text | None = None
    billing_address: Text | None = None
    phone: Text | None = None
    unit: Text | None = None
    language: Language | None = None
    # Sending null removes the limit.
    car_space_limit: SpaceLimit | None = None
    scooter_space_limit: SpaceLimit | None = None


class MemberCreate(_Write):
    company_id: uuid.UUID
    full_name: Text
    email: EmailStr
    phone: Text | None = None
    role: Role = "member"
    job_title: Text | None = None
    is_company_contact: bool = False
    language: Language | None = None


class MemberUpdate(_Write):
    company_id: uuid.UUID | None = None
    full_name: Text | None = None
    email: EmailStr | None = None
    phone: Text | None = None
    role: Role | None = None
    job_title: Text | None = None
    is_company_contact: bool | None = None
    language: Language | None = None
    # Staff accept that the company is left without an administrator.
    confirm_no_administrator: bool = False


class VehicleCreate(_Write):
    member_id: uuid.UUID
    plate: Text
    vehicle_type: VehicleType
    brand_model: Text | None = None
    # Staff confirm a plate that does not match the Vietnamese format.
    plate_confirmed: bool = False


class VehicleUpdate(_Write):
    member_id: uuid.UUID | None = None
    plate: Text | None = None
    vehicle_type: VehicleType | None = None
    brand_model: Text | None = None
    plate_confirmed: bool = False


class Deactivate(_Write):
    reason: Text


class MemberDeactivate(Deactivate):
    confirm_no_administrator: bool = False


# Lists for staff screens.


class CompanyListItem(CompanyRead):
    is_active: bool
    member_count: int
    vehicle_count: int


class MemberListItem(MemberRead):
    is_active: bool
    company_name: str
    vehicle_count: int


class VehicleListItem(VehicleRead):
    is_active: bool
    member_name: str
    company_id: uuid.UUID
    company_name: str
