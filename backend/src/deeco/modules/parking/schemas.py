import re
import uuid
from datetime import date, datetime
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)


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


# How much of a month is billed (BeBee rule, confirmed 26 Nov 2026, same as billing):
# start before the 15th -> full month, from the 15th -> half; end on or before the 15th ->
# half, after the 15th -> full (DC-53 decision 3).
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
    # The plates that held this space during the queried period, oldest first, so a US-10
    # vehicle change inside the period reads as "old -> new". Filled only when list_vehicles is
    # asked for it (with_period_plates); a single plate when the vehicle did not change.
    period_plates: list[str] | None = None
    # When it was approved (UTC); set only by `list_request_allocations`.
    approved_at: datetime | None = None


class CompanyVehicles(BaseModel):
    company_id: uuid.UUID
    company_name: str
    vehicle_count: int


HoldStatus = Literal["offered", "confirmed", "converted", "expired", "declined", "released"]


class SpaceHoldRead(BaseModel):
    """US-09: a freed space held for one waitlist entry; US-24: a space held for a service
    request until the customer confirms (`request_id`)."""

    id: uuid.UUID
    space_id: uuid.UUID
    space_number: str
    zone_name: str
    vehicle_type: VehicleType
    waitlist_entry_id: uuid.UUID | None
    request_id: uuid.UUID | None = None
    # First day the space is free for this customer.
    held_from: date
    # End of the last day to confirm, in the tenant's time zone.
    expires_at: datetime
    status: HoldStatus
    status_reason: str | None
    allocation_id: uuid.UUID | None
    # When the hold was made (UTC).
    created_at: datetime | None = None


# Zones, spaces and usage (US-21 #62). Counts are worked out for one day, never stored.

SpaceStatus = Literal["active", "disabled"]


class ZoneRead(BaseModel):
    """A zone with its spaces counted on `on_date`. Capacity is the number of active spaces."""

    id: uuid.UUID
    name: str
    vehicle_type: VehicleType
    status: Literal["active", "inactive"]
    space_count: int
    # Spaces with a registration on the day.
    held_count: int
    # Spaces free from the day on (same rule as `check_availability`).
    free_count: int
    # Active spaces with no registration on the day but one starting later.
    booked_count: int
    # US-09: free spaces held for the first customer in the queue.
    offered_count: int = 0
    disabled_count: int
    # DC-70: managed by its number of places; `space_count - disabled_count` is that number.
    capacity_only: bool = False


class SpaceHolder(BaseModel):
    """The registration holding a space on the day, with its current vehicle and card."""

    allocation_id: uuid.UUID
    member_id: uuid.UUID
    member_name: str
    company_id: uuid.UUID
    company_name: str
    vehicle_id: uuid.UUID
    # As entered in Directory, e.g. "51A-123.45".
    plate: str
    start_date: date
    end_date: date | None
    card_code: str | None
    card_status: str | None


class SpaceRead(BaseModel):
    id: uuid.UUID
    zone_id: uuid.UUID
    zone_name: str
    vehicle_type: VehicleType
    number: str
    status: SpaceStatus
    disabled_reason: str | None
    # Who holds it on the day; None when nobody does.
    holder: SpaceHolder | None = None
    # With no holder: the first day of the next registration, when one starts later.
    booked_from: date | None = None
    # That next registration, with its card (issued on approval, before the first day).
    booked: SpaceHolder | None = None
    # US-09: held for the first customer in the queue.
    hold: SpaceHoldRead | None = None


class TypeUsage(BaseModel):
    vehicle_type: VehicleType
    # Spaces with a registration on the day.
    in_use: int
    # Active spaces in active zones of this type.
    capacity: int
    # Entries in that type's waitlist now (US-08, US-11).
    waiting: int


class UsageDay(BaseModel):
    """US-21: who holds a space on one day. Read only."""

    on_date: date
    types: list[TypeUsage]
    # The registrations running on the day, by company, zone and space.
    vehicles: list[ParkedVehicle]


# Writes (staff actions)

EndReason = Literal["cancelled", "ended_by_staff", "swapped"]
Reason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]


# A space number as signs and staff write it: letters without accents, digits, "-" and ".",
# with at least one digit ("C1-06", "B2.14"). BeBee's real numbering is not known yet, so
# the zone name is not required as a prefix.
SPACE_NUMBER = re.compile(r"[A-Z0-9.-]*[0-9][A-Z0-9.-]*")
SPACE_NUMBER_MAX = 20


ZONE_NAME_MAX = 50


MAX_BULK_SPACES = 500


class ZoneCreate(BaseModel):
    """DC-70: a new zone with its vehicle type; every space added to it takes that type.
    The name is trimmed, inner spaces collapsed, and unique per tenant (case-insensitive)."""

    model_config = ConfigDict(extra="forbid")

    name: str
    vehicle_type: VehicleType
    # Capacity-only zone: give its number of places; the spaces are made for it.
    capacity_only: bool = False
    capacity: Annotated[int, Field(ge=1, le=MAX_BULK_SPACES)] | None = None

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        return _zone_name(value)

    @model_validator(mode="after")
    def _capacity(self) -> "ZoneCreate":
        if self.capacity_only and self.capacity is None:
            raise ValueError("Nhập số chỗ cho khu chỉ quản lý theo sức chứa.")
        if not self.capacity_only and self.capacity is not None:
            raise ValueError("Chỉ khu quản lý theo sức chứa mới nhập số chỗ.")
        return self


def _zone_name(value: str) -> str:
    name = " ".join(value.split())
    if not name:
        raise ValueError("Cần nhập tên khu.")
    if len(name) > ZONE_NAME_MAX:
        raise ValueError(f"Tên khu tối đa {ZONE_NAME_MAX} ký tự.")
    return name


class ZoneUpdate(BaseModel):
    """DC-70: fix a zone made by mistake. Only the fields sent change. The vehicle type can
    change only while the zone has no spaces."""

    model_config = ConfigDict(extra="forbid")

    name: str | None = None
    vehicle_type: VehicleType | None = None
    # DC-70: switch the zone to (or from) capacity-only, and set its number of places.
    capacity_only: bool | None = None
    capacity: Annotated[int, Field(ge=0, le=MAX_BULK_SPACES)] | None = None

    @field_validator("name")
    @classmethod
    def _name(cls, value: str | None) -> str | None:
        return None if value is None else _zone_name(value)


class SpaceCreate(BaseModel):
    """US-21: a new space in a zone; the zone gives the vehicle type. The number is saved
    in capitals."""

    model_config = ConfigDict(extra="forbid")

    zone_id: uuid.UUID
    number: str

    @field_validator("number")
    @classmethod
    def _number(cls, value: str) -> str:
        number = value.strip().upper()
        if not number:
            raise ValueError("Cần nhập số chỗ.")
        if len(number) > SPACE_NUMBER_MAX or not SPACE_NUMBER.fullmatch(number):
            raise ValueError(
                "Số chỗ chỉ gồm chữ không dấu, chữ số, dấu gạch ngang hoặc dấu chấm, có ít nhất "
                f"một chữ số và tối đa {SPACE_NUMBER_MAX} ký tự (ví dụ C1-06)."
            )
        return number


class SpaceRangeCreate(BaseModel):
    """DC-70: add a run of spaces to a zone at once, such as "S2-01" to "S2-50". Both
    numbers end in digits and share what comes before them; every number in between is
    added, keeping the first number's width (leading zeros)."""

    model_config = ConfigDict(extra="forbid")

    zone_id: uuid.UUID
    first: str = Field(max_length=SPACE_NUMBER_MAX)
    last: str = Field(max_length=SPACE_NUMBER_MAX)


class SpaceBulkResult(BaseModel):
    added: list[str]
    # Numbers the zone already has: skipped, nothing changed.
    duplicates: list[str]


class SpaceSelection(BaseModel):
    """DC-70: several spaces for one action (block, unblock, delete)."""

    model_config = ConfigDict(extra="forbid")

    space_ids: Annotated[list[uuid.UUID], Field(min_length=1, max_length=MAX_BULK_SPACES)]


class SpaceBulkDisable(SpaceSelection):
    reason: Reason


class SpaceRefused(BaseModel):
    number: str
    reason: str


class SpaceBulkActionResult(BaseModel):
    """The spaces changed, and the ones left as they were with the reason."""

    done: list[str]
    refused: list[SpaceRefused]


class SpaceDisable(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: Reason


class AllocationCreate(BaseModel):
    """Staff approve a space for a vehicle (US-07). Member and company come from the
    vehicle's owner in Directory."""

    model_config = ConfigDict(extra="forbid")

    vehicle_id: uuid.UUID
    # DC-70: leave it out to take the first free space of the vehicle's type (lowest
    # number), within `zone_id` when given.
    space_id: uuid.UUID | None = None
    zone_id: uuid.UUID | None = None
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
        if self.space_id is not None and self.zone_id is not None:
            raise ValueError("Chọn một chỗ hoặc một khu, không cả hai.")
        return self


class CardStock(BaseModel):
    in_stock: int
    # The card the approval suggests: the lowest code in stock.
    next_code: str | None


class AllocationUpdate(BaseModel):
    """Correct a wrong entry (Admin > Registration, Edit); a normal ending goes through `end`.

    Only the fields sent change. `vehicle_id` corrects which vehicle the registration is for:
    its owner and company follow the vehicle in Directory. `space_id` moves it to another
    space of the same vehicle type. `card_code` corrects the card the building issued: the
    wrong card goes back to stock and this code is issued; an empty code takes the card back.
    """

    model_config = ConfigDict(extra="forbid")

    start_date: date | None = None
    end_date: date | None = None
    vehicle_id: uuid.UUID | None = None
    space_id: uuid.UUID | None = None
    # DC-70: or move to the first free space of this zone (a capacity-only zone).
    zone_id: uuid.UUID | None = None
    card_code: str | None = Field(default=None, max_length=50)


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
    # Plates of the vehicles that used the card's allocation before the card's vehicle
    # (US-10): a search by an old plate still finds the card.
    earlier_plates: list[str] = Field(default_factory=list)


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


class CardRangeCreate(BaseModel):
    """First and last code of a run of cards, such as "BB-0413" to "BB-0450".

    Both end in a number and share what comes before it; every code in between is added."""

    model_config = ConfigDict(extra="forbid")

    first: CardCode
    last: CardCode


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


# Cancel a space (US-12, #53)


class AllocationCancel(BaseModel):
    """The customer's last day of use, confirmed by staff."""

    model_config = ConfigDict(extra="forbid")

    end_date: date
    # The company of the request; an allocation of another company is refused.
    company_id: uuid.UUID | None = None
    # Required when the last day of use has already passed.
    reason: Reason | None = None


class CancelPreview(BaseModel):
    """What approving the cancel would do, for the review screen."""

    allocation: ParkedVehicle
    end_date: date
    # How the final month is billed.
    last_month: MonthBasis
    # The card works through the last day of use and is locked from the next day.
    card_locked_from: date
    reason_required: bool
    # The confirmation approving would send, the customer's language first (built by the
    # same code as the cancel's, so it matches what is sent).
    drafts: list[ConfirmationDraft]


class CancelRead(BaseModel):
    allocation: ParkedVehicle
    card_locked_from: date
    # The confirmation for staff to send, the customer's language first.
    drafts: list[ConfirmationDraft]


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


# Change vehicle (US-10)

# What happens to the parking card: keep it (it moves to the new vehicle; default) or
# replace it (old card locked with the old plate, new card from stock).
# CONFIRM(#51, BeBee): which one is the rule; both are built until BeBee answers.
CardAction = Literal["keep", "replace"]


class VehicleChange(BaseModel):
    """Staff approve a vehicle change on an allocation, from a request or the admin portal."""

    model_config = ConfigDict(extra="forbid")

    new_vehicle_id: uuid.UUID
    # First day the new vehicle uses the space: today or earlier (DC-51 decision 2).
    effective_date: date
    card_action: CardAction = "keep"
    # With `replace`: a card in stock picked by staff; otherwise the lowest-numbered one.
    new_card_id: uuid.UUID | None = None
    # An effective date before today needs this (staff saw the warning).
    confirm_past_date: bool = False
    # A new vehicle whose plate failed the format check needs this.
    confirm_unverified_plate: bool = False
    source_request_id: uuid.UUID | None = None

    @model_validator(mode="after")
    def _card(self) -> "VehicleChange":
        if self.new_card_id is not None and self.card_action != "replace":
            raise ValueError("Chỉ chọn thẻ mới khi thay thẻ.")
        return self


class VehicleSummary(BaseModel):
    """A vehicle as the review screen shows it; names and plate come from Directory."""

    vehicle_id: uuid.UUID
    vehicle_type: VehicleType
    plate: str
    # False when the plate failed the format check: staff must confirm it.
    plate_verified: bool
    brand_model: str | None
    member_id: uuid.UUID
    member_name: str
    active: bool


class VehiclePeriod(BaseModel):
    """One row of an allocation's vehicle history; dates inclusive, `valid_to` None = open."""

    id: uuid.UUID
    vehicle_id: uuid.UUID
    plate: str
    brand_model: str | None
    valid_from: date
    valid_to: date | None
    changed_by: str
    changed_at: datetime
    # #84: a change booked for a later date that the daily pass has not applied yet; staff
    # can cancel it.
    booked: bool = False


class ChangeWarning(BaseModel):
    """Something staff confirm before approving; each has a `confirm_*` flag."""

    code: Literal["past_date", "unverified_plate"]
    message: str


class VehicleChangePreview(BaseModel):
    """What approving the change would do. Nothing is saved."""

    allocation: ParkedVehicle
    current_vehicle: VehicleSummary
    new_vehicle: VehicleSummary | None
    effective_date: date
    card_action: CardAction
    # The allocation's card (active or locked) that keep moves or replace locks.
    current_card: StockCard | None
    in_stock: int
    # Replace takes this card unless staff pick another.
    suggested_card: StockCard | None
    stock_cards: list[StockCard]
    # Set when the change cannot be approved, with the reason staff see.
    blocked_reason: str | None
    # Why, for code (#95): "other_owner", "other_type", "before_current", "vehicle_busy"...
    blocked_code: str | None = None
    warnings: list[ChangeWarning]
    # The confirmation approving would send, the holder's language first (#94). Empty
    # without a new vehicle or when the change is blocked.
    drafts: list[ConfirmationDraft] = []


class VehicleChangeRead(BaseModel):
    allocation: ParkedVehicle
    old_vehicle: VehicleSummary
    new_vehicle: VehicleSummary
    effective_date: date
    card_action: CardAction
    # #84: booked for a later date; the space keeps its vehicle and card until then.
    booked: bool = False
    # keep: the same card, now on the new vehicle. replace: the old card (locked, old
    # plate) and the new card from stock. All None when the allocation had no card.
    kept_card: CardRead | None
    locked_card: CardRead | None
    new_card: CardRead | None
    history: list[VehiclePeriod]
    # True when the same change was already saved (the form was submitted twice).
    already_saved: bool
    # Confirmation email for staff to check and send: the customer's language first.
    drafts: list[ConfirmationDraft]


class RequestVehicleChange(BaseModel):
    """A vehicle change saved from a service request (DC-88), from the allocation's vehicle
    history: the change staff approved with the request's `source_request_id`."""

    allocation_id: uuid.UUID
    zone_name: str
    space_number: str
    old_vehicle: VehicleSummary
    new_vehicle: VehicleSummary
    card_action: CardAction
    effective_date: date
    # Staff user who approved it, and when it was saved.
    changed_by: str
    changed_at: datetime
    # #84: booked for a later date and not applied yet.
    booked: bool = False


# ---------------------------------------------------------------------------
# Space type swap (US-11)
# ---------------------------------------------------------------------------


WaitlistStatus = Literal[
    "waiting", "offered", "allocated", "declined", "expired", "withdrawn", "removed"
]
# How `join_waitlist` (US-08) ended: a new entry, the customer's existing entry (already
# waiting for that type and plate, from another request), or this request's own entry again.
JoinOutcome = Literal["joined", "already_waiting", "same_request"]


class WaitlistEntryRead(BaseModel):
    """A member's place in the waitlist for a vehicle type."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    member_id: uuid.UUID
    vehicle_type: VehicleType
    vehicle_id: uuid.UUID | None
    # US-08: normalised, e.g. "59A11111"; None until the customer gives it.
    plate: str | None = None
    company_id: uuid.UUID
    request_id: uuid.UUID | None
    # DC-81: the entry's number among its request's entries of this type (1, 2, ...).
    request_vehicle: int = 1
    kind: Literal["new", "swap"]
    swap_from_allocation_id: uuid.UUID | None
    queued_at: datetime
    status: WaitlistStatus
    status_reason: str | None
    # Rank among 'waiting' and 'offered' entries of the same type; None for other statuses.
    position: int | None = None


class HoldDecline(BaseModel):
    """US-09: the customer said no, or staff pass the space to the next in line."""

    model_config = ConfigDict(extra="forbid")

    reason: Reason


class OfferFreeSpace(BaseModel):
    """US-09: offer a space that is free now to the first in that type's queue."""

    model_config = ConfigDict(extra="forbid")

    vehicle_type: VehicleType


class ParkingSettingsRead(BaseModel):
    # US-09: days a customer has to confirm a held space.
    offer_hold_days: int


class ParkingSettingsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    offer_hold_days: int = Field(ge=1, le=30)


class WaitlistRow(WaitlistEntryRead):
    """US-21: a row of the staff Waitlist page, with the names from Directory."""

    company_name: str
    member_name: str
    # Swap entries (US-11): the space the member keeps while waiting.
    swap_from_zone_name: str | None = None
    swap_from_space_number: str | None = None
    # US-09: the space held for this entry while its status is `offered`.
    hold: SpaceHoldRead | None = None


class WaitlistRemove(BaseModel):
    """US-21: staff take an entry off the queue; the reason is kept on the entry."""

    model_config = ConfigDict(extra="forbid")

    reason: Reason


class WaitlistJoin(BaseModel):
    """US-08: the entry a new-space request is queued on, and how `join_waitlist` ended."""

    entry: WaitlistEntryRead
    outcome: JoinOutcome


class SwapRequest(BaseModel):
    """Staff approve a space-type swap: end old allocation, start new on a different type."""

    model_config = ConfigDict(extra="forbid")

    new_vehicle_type: VehicleType
    # The vehicle that parks on the new space: one of the space holder's own vehicles, of
    # the new type (DC-52 decision 1); a car does not move onto a scooter space.
    new_vehicle_id: uuid.UUID
    # The specific space to allocate (must be free from effective_date onwards).
    space_id: uuid.UUID
    # First day on the new space; last day on the old space is effective_date - 1 day.
    effective_date: date
    # A new zone usually needs another card, so replace is the default (DC-52 decision 2).
    # Staff may keep the card instead (Ti, 28 Nov 2026; DC-52 question 1).
    card_action: CardAction = "replace"
    # With `replace`: a card from stock picked by staff; otherwise lowest-numbered.
    new_card_id: uuid.UUID | None = None
    # A start earlier than tomorrow leaves no day to register the card (as US-07).
    confirm_short_notice: bool = False
    # An effective date before today (staff saw the warning).
    confirm_past_date: bool = False
    source_request_id: uuid.UUID | None = None

    @model_validator(mode="after")
    def _card(self) -> "SwapRequest":
        if self.new_card_id is not None and self.card_action != "replace":
            raise ValueError("Chỉ chọn thẻ mới khi thay thẻ.")
        return self


class SwapResult(BaseModel):
    """Outcome of an approved space-type swap."""

    # The allocation that was ended (end_reason='swapped').
    old_allocation: ParkedVehicle
    # The new allocation on the new vehicle type.
    new_allocation: ParkedVehicle
    # Confirmation drafts (Vietnamese + English) for staff to review and send.
    drafts: list[ConfirmationDraft]


class SwapWaitlistRequest(BaseModel):
    """Join the waitlist for a space-type swap when no space is immediately available."""

    model_config = ConfigDict(extra="forbid")

    new_vehicle_type: VehicleType
    # The vehicle of the new type, when the customer already has it in Directory.
    new_vehicle_id: uuid.UUID | None = None
    source_request_id: uuid.UUID | None = None


class SwapPreview(BaseModel):
    """What a swap to `new_vehicle_type` from `effective_date` would find (US-11). Nothing is
    saved: approval checks everything again."""

    allocation: ParkedVehicle
    new_vehicle_type: VehicleType
    effective_date: date
    # Free spaces of the new type from the effective date (US-05's check).
    availability: Availability
    # Set when the company's lease limit for the new type is reached.
    limit_reason: str | None
    # The allocation's card, and how many cards are in stock for a replacement.
    current_card: str | None
    in_stock: int
    # The holder's open swap waitlist entry for this allocation, if any.
    waiting: WaitlistEntryRead | None


class WaitlistWithdraw(BaseModel):
    """The customer withdraws: the entry leaves the queue, the space they hold is kept."""

    model_config = ConfigDict(extra="forbid")

    reason: Reason


class SwapWaitlistResult(BaseModel):
    """Outcome of joining the swap waitlist."""

    # The waitlist entry just created (kind='swap').
    waitlist_entry: WaitlistEntryRead
    # The existing allocation the member keeps while waiting.
    kept_allocation: ParkedVehicle
    # Drafts informing the customer of their position (Vietnamese + English).
    drafts: list[ConfirmationDraft]


class CompanySpacesHeld(BaseModel):
    """#73: the most spaces of each type a company holds on any one day from `start`,
    counted as the lease-limit check counts them, whatever its limit."""

    start: date
    car: int
    scooter: int


class SpaceUse(BaseModel):
    """A company's lease limit for one vehicle type and the most spaces it holds on one day
    (`day`) from the date asked about. `used >= limit`: no space can be added."""

    limit: int
    used: int
    day: date

    @property
    def room(self) -> int:
        return max(self.limit - self.used, 0)
