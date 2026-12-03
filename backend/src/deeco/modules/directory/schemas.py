import uuid
from datetime import date, datetime
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    EmailStr,
    Field,
    StringConstraints,
    field_validator,
)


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
    # DC-77: the limits are the sum of the company's running room leases (Office spaces),
    # not typed by staff.
    space_limit_from_leases: bool = False


class MemberRead(_Read):
    company_id: uuid.UUID
    full_name: str
    email: str | None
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
    # Optional (#26); a member without one cannot be matched as a sender until staff add it.
    email: EmailStr | None = None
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


# Detail panels (US-19): a company with its notice addresses, a member with their identities.
# Their members and vehicles come from the list endpoints, filtered by company or member.


class CompanyEmailRead(_Read):
    company_id: uuid.UUID
    email: str
    label: str | None
    status: Literal["active", "removed"]
    created_at: datetime
    created_by: str


class MemberIdentityRead(_Read):
    member_id: uuid.UUID
    channel: str
    external_id: str
    display_name: str | None
    status: Literal["active", "removed"]
    verified_at: datetime | None
    verified_by: str | None


class CompanyProfile(CompanyListItem):
    # Active first, then removed ones, so staff see what was there before.
    emails: list[CompanyEmailRead]


class MemberProfile(MemberListItem):
    identities: list[MemberIdentityRead]


# email, zalo, slack...: lower-case letters, digits and underscores, trimmed first.
Channel = Annotated[
    str,
    BeforeValidator(lambda v: v.strip().lower() if isinstance(v, str) else v),
    StringConstraints(pattern=r"^[a-z][a-z0-9_]{1,29}$"),
]


class CompanyEmailCreate(_Write):
    email: EmailStr
    label: Text | None = None


class MemberIdentityCreate(_Write):
    channel: Channel
    external_id: Text
    display_name: Text | None = None


class Remove(_Write):
    reason: Text


# Monthly parking list import (#26)

ImportAction = Literal["new", "existing"]


class ImportRow(BaseModel):
    """One data row of the sheet, as read and checked. `row` is the Excel row number."""

    row: int
    stt: str | None
    company: str | None
    card_code: str | None
    owner: str | None
    plate: str | None
    brand_model: str | None
    vehicle_type: Literal["car", "scooter"] | None
    start_date: date | None
    end_date: date | None
    # From the dates, by Billing's rule; the sheet's 1 Tháng / 1/2 Tháng ticks are not read.
    fee_basis: Literal["full", "half"] | None
    note: str | None
    # From the rate card, as Billing will charge them; None while the rate is not set. The
    # sheet's Thành tiền, Thuế and Tổng cộng are not read, and these are never saved.
    amount: int | None = None
    vat: int | None = None
    total: int | None = None
    # What loading would do: None when the row has errors.
    member_action: ImportAction | None = None
    vehicle_action: ImportAction | None = None
    # Errors stop the row's company from loading; warnings do not.
    errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class ImportCompany(BaseModel):
    name: str
    action: ImportAction
    rows: list[ImportRow]
    # A company loads only when none of its rows has an error.
    loaded: bool = False
    # Why loading failed, when the database refused it.
    errors: list[str] = Field(default_factory=list)


class ImportReport(BaseModel):
    sheet: str | None
    month: date | None
    dry_run: bool
    # Problems with the file itself (no header, no month): nothing loads.
    errors: list[str] = Field(default_factory=list)
    companies: list[ImportCompany] = Field(default_factory=list)
    # Rows with no company name, which belong to no company.
    unassigned_rows: list[ImportRow] = Field(default_factory=list)


# Member list import (#60): the first load of members with their emails.

MemberImportAction = Literal["new", "fill_email", "existing"]


class MemberImportRow(BaseModel):
    """One data row of the member list, as read and checked. `row` is the Excel row number."""

    row: int
    company: str | None
    full_name: str | None
    email: str | None
    phone: str | None
    role: Literal["administrator", "member"] | None
    # What loading does: None when the row has errors.
    company_action: ImportAction | None = None
    member_action: MemberImportAction | None = None
    loaded: bool = False
    # Errors keep the row out; the other rows still load. Warnings do not stop it.
    errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class MemberImportReport(BaseModel):
    sheet: str | None
    dry_run: bool
    # Problems with the file itself (no header, missing columns): nothing loads.
    errors: list[str] = Field(default_factory=list)
    rows: list[MemberImportRow] = Field(default_factory=list)
