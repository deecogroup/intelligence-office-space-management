import uuid
from datetime import date, datetime
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator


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


# How much of a month is billed (BeBee rule, 23 Nov 2026; day 15 counts as "after"):
# start before the 15th -> full month, from the 15th -> half; end before the 15th -> half,
# from the 15th -> full.
MonthBasis = Literal["full", "half"]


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
    space_id: uuid.UUID
    zone_name: str
    space_number: str
    start_date: date
    end_date: date | None
    card_code: str | None
    card_status: str | None
    end_reason: str | None = None
    # Fee basis of the first and (when an end date is set) the last month.
    first_month: MonthBasis | None = None
    last_month: MonthBasis | None = None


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
    # Take a card from stock and issue it to the vehicle: `card_id` when staff picked one,
    # otherwise the lowest-numbered card in stock.
    issue_card: bool = True
    card_id: uuid.UUID | None = None
    # Or the code of the card the building issued: taken from stock when it is there,
    # otherwise added as a new card and issued (US-07).
    card_code: str | None = Field(default=None, max_length=50)
    # A card is registered 1 day before the start date; an earlier start needs this.
    confirm_short_notice: bool = False
    # The service request this approval answers (US-07, from Service requests).
    source_request_id: uuid.UUID | None = None

    @model_validator(mode="after")
    def _dates(self) -> "AllocationCreate":
        if self.end_date is not None and self.end_date < self.start_date:
            raise ValueError("Ngày kết thúc phải từ ngày bắt đầu trở đi.")
        if (self.card_id is not None or self.card_code) and not self.issue_card:
            raise ValueError("Bỏ chọn thẻ khi không cấp thẻ.")
        if self.card_id is not None and self.card_code:
            raise ValueError("Chọn thẻ trong kho hoặc nhập mã thẻ, không cả hai.")
        return self


class CardStock(BaseModel):
    in_stock: int
    # The card the approval suggests: the lowest code in stock.
    next_code: str | None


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


# Cards (US-22)

CardStatus = Literal["in_stock", "active", "locked", "lost", "damaged", "retired"]
CardCode = Annotated[
    str, StringConstraints(strip_whitespace=True, to_upper=True, min_length=1, max_length=40)
]
MAX_BULK_CARDS = 1000


class CardRead(BaseModel):
    """A card with its current holder; holder fields come from Directory and are empty
    for a card that was never issued."""

    id: uuid.UUID
    code: str
    status: CardStatus
    allocation_id: uuid.UUID | None
    vehicle_id: uuid.UUID | None
    vehicle_type: VehicleType | None
    plate: str | None
    member_name: str | None
    company_id: uuid.UUID | None
    company_name: str | None
    issued_on: date | None
    warranty_ends_on: date | None
    updated_at: datetime


class CardEventRead(BaseModel):
    id: uuid.UUID
    action: str
    from_status: CardStatus | None
    to_status: CardStatus
    reason: str | None
    actor: str
    occurred_at: datetime
    allocation_id: uuid.UUID | None
    plate: str | None
    company_name: str | None


class CardDetail(CardRead):
    # Oldest first.
    history: list[CardEventRead]


class CardSummary(BaseModel):
    """Number of cards per status; every status is present."""

    counts: dict[CardStatus, int]


class CardCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: CardCode


class CardBulkCreate(BaseModel):
    """Codes as staff pasted them; blank entries are ignored."""

    model_config = ConfigDict(extra="forbid")

    codes: Annotated[list[str], Field(min_length=1, max_length=MAX_BULK_CARDS)]


class CardBulkResult(BaseModel):
    added: list[str]
    # Already in stock or listed twice: skipped, nothing overwritten.
    duplicates: list[str]
    # Too long to be a card code.
    invalid: list[str]


class CardStatusChange(BaseModel):
    """A staff status change. Lock and unlock need a reason; the others take one optionally."""

    model_config = ConfigDict(extra="forbid")

    status: CardStatus
    reason: Reason | None = None


# Card replacement (US-23)

ReplacementReason = Literal["lost", "damaged", "chip_fault"]
Language = Literal["vi", "en"]


class FeeLine(BaseModel):
    """The replacement fee, calculated in code. Whole VND; all 0 under warranty."""

    under_warranty: bool
    fee_amount: int
    vat_rate_percent: int
    vat_amount: int
    total_amount: int
    # First day of the month whose payment notice carries the fee.
    billing_month: date


class StockCard(BaseModel):
    id: uuid.UUID
    code: str


class PastReplacement(BaseModel):
    id: uuid.UUID
    old_card_code: str
    new_card_code: str
    reason: ReplacementReason
    replaced_on: date


class ReplacementPreview(BaseModel):
    """What replacing a card would do, before staff confirm. Nothing is saved."""

    card: CardRead
    reason: ReplacementReason
    fee: FeeLine
    in_stock: int
    # The lowest code in stock, and the first in-stock cards for staff to choose from.
    suggested_card: StockCard | None
    stock_cards: list[StockCard]
    # Earlier replacements for the same vehicle in the repeat window, newest first.
    recent_replacements: list[PastReplacement]
    repeat_window_days: int
    # Set when the card cannot be replaced now, e.g. no card in stock.
    blocked_reason: str | None


class CardReplace(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: ReplacementReason
    # A card in stock picked by staff; otherwise the lowest-numbered one.
    new_card_id: uuid.UUID | None = None
    note: Reason | None = None
    source_request_id: uuid.UUID | None = None


class ConfirmationDraft(BaseModel):
    """A reply for staff to check and send; built from the saved replacement, not by the AI."""

    language: Language
    subject: str
    body: str


class CardReplacementRead(BaseModel):
    id: uuid.UUID
    reason: ReplacementReason
    note: str | None
    old_card: CardRead
    new_card: CardRead
    fee: FeeLine
    replaced_on: date
    replaced_by: str
    source_request_id: uuid.UUID | None
    # True when this replacement was already saved (the form was submitted twice).
    already_saved: bool
    # Other replacements for the same vehicle in the repeat window, newest first.
    recent_replacements: list[PastReplacement]
    # The customer's language first, then the other one.
    drafts: list[ConfirmationDraft]


class CardFeeLine(BaseModel):
    """A pending card fee for the month-end payment notice (US-20)."""

    replacement_id: uuid.UUID
    company_id: uuid.UUID
    vehicle_id: uuid.UUID
    old_card_code: str
    new_card_code: str
    reason: ReplacementReason
    replaced_on: date
    billing_month: date
    fee_amount: int
    vat_rate_percent: int
    vat_amount: int
    total_amount: int
