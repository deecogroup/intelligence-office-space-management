import uuid
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, EmailStr, StringConstraints, field_validator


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


# Writes. Text is trimmed; empty optional text becomes null.

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Language = Literal["vi", "en"]
Role = Literal["administrator", "member"]
VehicleType = Literal["car", "scooter"]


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


class CompanyUpdate(_Write):
    name: Text | None = None
    tax_code: Text | None = None
    billing_address: Text | None = None
    phone: Text | None = None
    unit: Text | None = None
    language: Language | None = None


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
