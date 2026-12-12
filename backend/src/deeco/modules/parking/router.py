import uuid
from datetime import date
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Response, status

from deeco.core.database import SessionDep
from deeco.core.tenancy import STAFF_ACTOR, TenantIdDep
from deeco.modules.parking import service
from deeco.modules.parking.schemas import (
    AllocationCancel,
    AllocationCreate,
    AllocationEnd,
    AllocationUpdate,
    AllocationVoid,
    Availability,
    CancelPreview,
    CancelRead,
    CardAction,
    CardBulkCreate,
    CardBulkResult,
    CardCreate,
    CardDetail,
    CardRangeCreate,
    CardRead,
    CardReplace,
    CardReplacementRead,
    CardStatus,
    CardStatusChange,
    CardStock,
    CardSummary,
    CompanySpacesHeld,
    CompanyVehicles,
    ConfirmationDraft,
    HoldDecline,
    OfferFreeSpace,
    ParkedVehicle,
    ParkingSettingsRead,
    ParkingSettingsUpdate,
    ReplacementPreview,
    ReplacementReason,
    SpaceBulkActionResult,
    SpaceBulkDisable,
    SpaceBulkResult,
    SpaceCreate,
    SpaceDisable,
    SpaceHoldRead,
    SpaceRangeCreate,
    SpaceRead,
    SpaceSelection,
    SpaceStatus,
    SwapPreview,
    SwapRequest,
    SwapResult,
    SwapWaitlistRequest,
    SwapWaitlistResult,
    UsageDay,
    VehicleChange,
    VehicleChangePreview,
    VehicleChangeRead,
    VehiclePeriod,
    VehicleType,
    WaitlistEntryRead,
    WaitlistRemove,
    WaitlistRow,
    WaitlistWithdraw,
    ZoneCreate,
    ZoneRead,
    ZoneUpdate,
)

router = APIRouter(prefix="/parking", tags=["parking"])
_today = service.tenant_today


def _period(on_date: date | None, to_date: date | None) -> tuple[date, date | None]:
    start = on_date or _today()
    if to_date is not None and to_date < start:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "to_date must be on or after on_date"
        )
    return start, to_date


@router.get("/vehicles")
def list_vehicles(
    tenant_id: TenantIdDep,
    session: SessionDep,
    company_id: uuid.UUID | None = None,
    on_date: date | None = None,
    to_date: date | None = None,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> list[ParkedVehicle]:
    """Vehicles holding a space between `on_date` (default today) and `to_date` (open when
    not given), optionally for one company."""
    start, end = _period(on_date, to_date)
    return service.list_vehicles(
        session,
        tenant_id,
        on_date=start,
        to_date=end,
        company_id=company_id,
        offset=offset,
        limit=limit,
    )


@router.get("/companies")
def list_companies(
    tenant_id: TenantIdDep,
    session: SessionDep,
    on_date: date | None = None,
    to_date: date | None = None,
) -> list[CompanyVehicles]:
    """Companies with vehicles holding a space in the period, with their counts."""
    start, end = _period(on_date, to_date)
    return service.list_companies(session, tenant_id, on_date=start, to_date=end)


@router.get("/availability")
def check_availability(
    tenant_id: TenantIdDep,
    session: SessionDep,
    vehicle_type: VehicleType,
    start_date: date | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 10,
) -> Availability:
    """Spaces free for the vehicle type from `start_date` (default today) onwards."""
    return service.check_availability(
        session, tenant_id, vehicle_type, start_date or _today(), limit=limit
    )


@router.get("/companies/{company_id}/spaces-held")
def company_spaces_held(
    company_id: uuid.UUID, tenant_id: TenantIdDep, session: SessionDep
) -> CompanySpacesHeld:
    """The most car and scooter spaces the company holds on any day from today, counted as
    the lease-limit check counts them (#73, the company form's limit warning)."""
    return service.company_spaces_held(session, tenant_id, company_id)


# Zones, spaces and usage (US-21 #62)


@router.get("/zones")
def list_zones(
    tenant_id: TenantIdDep, session: SessionDep, on_date: date | None = None
) -> list[ZoneRead]:
    """Zones with their spaces counted on `on_date` (default today): held, free, booked
    from a later day, disabled."""
    return service.list_zones(session, tenant_id, on_date=on_date)


@router.post("/zones", status_code=status.HTTP_201_CREATED)
def add_zone(data: ZoneCreate, tenant_id: TenantIdDep, session: SessionDep) -> ZoneRead:
    """Add an empty zone for one vehicle type; 409 when the tenant already has that name."""
    return service.add_zone(session, tenant_id, data, STAFF_ACTOR)


@router.patch("/zones/{zone_id}")
def update_zone(
    zone_id: uuid.UUID, data: ZoneUpdate, tenant_id: TenantIdDep, session: SessionDep
) -> ZoneRead:
    """Rename a zone (409 when the name is taken), or change its vehicle type while it has
    no spaces (422 otherwise)."""
    return service.update_zone(session, tenant_id, zone_id, data, STAFF_ACTOR)


@router.delete("/zones/{zone_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_zone(zone_id: uuid.UUID, tenant_id: TenantIdDep, session: SessionDep) -> Response:
    """Delete a zone whose spaces are all free (422 otherwise). One with history is kept
    as inactive and renamed, hidden from every list."""
    service.delete_zone(session, tenant_id, zone_id, STAFF_ACTOR)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/spaces")
def list_spaces(
    tenant_id: TenantIdDep,
    session: SessionDep,
    zone_id: uuid.UUID | None = None,
    status: SpaceStatus | None = None,
    search: Annotated[str | None, Query(max_length=100)] = None,
    on_date: date | None = None,
    company_id: uuid.UUID | None = None,
) -> list[SpaceRead]:
    """Spaces with who holds each on `on_date` (default today), its plate and card.
    `search` matches the space number, company, member or plate."""
    return service.list_spaces(
        session,
        tenant_id,
        zone_id=zone_id,
        status=status,
        search=search,
        on_date=on_date,
        company_id=company_id,
    )


@router.post("/spaces", status_code=status.HTTP_201_CREATED)
def add_space(data: SpaceCreate, tenant_id: TenantIdDep, session: SessionDep) -> SpaceRead:
    """Add a numbered space to a zone; 409 when the zone already has that number."""
    return service.add_space(session, tenant_id, data, STAFF_ACTOR)


@router.post("/spaces/range")
def add_space_range(
    data: SpaceRangeCreate, tenant_id: TenantIdDep, session: SessionDep
) -> SpaceBulkResult:
    """Add every space from `first` to `last` (e.g. S2-01 to S2-50) to a zone; numbers the
    zone already has are skipped and listed."""
    return service.add_space_range(session, tenant_id, data, STAFF_ACTOR)


@router.post("/spaces/bulk-disable")
def disable_spaces(
    data: SpaceBulkDisable, tenant_id: TenantIdDep, session: SessionDep
) -> SpaceBulkActionResult:
    """Block several spaces with one reason; those that cannot be blocked are listed."""
    return service.disable_spaces(session, tenant_id, data, STAFF_ACTOR)


@router.post("/spaces/bulk-enable")
def enable_spaces(
    data: SpaceSelection, tenant_id: TenantIdDep, session: SessionDep
) -> SpaceBulkActionResult:
    """Put several blocked spaces back in use."""
    return service.enable_spaces(session, tenant_id, data, STAFF_ACTOR)


@router.post("/spaces/bulk-delete")
def delete_spaces(
    data: SpaceSelection, tenant_id: TenantIdDep, session: SessionDep
) -> SpaceBulkActionResult:
    """Remove spaces added by mistake; a space with registrations or holds is refused."""
    return service.delete_spaces(session, tenant_id, data, STAFF_ACTOR)


@router.get("/spaces/{space_id}")
def get_space(space_id: uuid.UUID, tenant_id: TenantIdDep, session: SessionDep) -> SpaceRead:
    return service.get_space(session, tenant_id, space_id)


@router.post("/spaces/{space_id}/disable")
def disable_space(
    space_id: uuid.UUID, data: SpaceDisable, tenant_id: TenantIdDep, session: SessionDep
) -> SpaceRead:
    """Take a space out of use with a reason; refused while a registration runs on it or
    starts later."""
    return service.disable_space(session, tenant_id, space_id, data.reason, STAFF_ACTOR)


@router.post("/spaces/{space_id}/enable")
def enable_space(space_id: uuid.UUID, tenant_id: TenantIdDep, session: SessionDep) -> SpaceRead:
    return service.enable_space(session, tenant_id, space_id, STAFF_ACTOR)


@router.get("/usage")
def get_usage(tenant_id: TenantIdDep, session: SessionDep, on_date: date | None = None) -> UsageDay:
    """Who holds a space on `on_date` (default today), with spaces in use per vehicle type.
    Read only."""
    return service.get_usage_by_day(session, tenant_id, on_date or _today())


@router.get("/cards/stock")
def cards_in_stock(tenant_id: TenantIdDep, session: SessionDep) -> CardStock:
    """Cards in stock and the card an approval suggests."""
    return service.card_stock(session, tenant_id)


@router.get("/cards/summary")
def card_summary(tenant_id: TenantIdDep, session: SessionDep) -> CardSummary:
    return service.card_summary(session, tenant_id)


@router.get("/cards")
def list_cards(
    tenant_id: TenantIdDep,
    session: SessionDep,
    status: CardStatus | None = None,
    search: Annotated[str | None, Query(max_length=100)] = None,
    company_id: uuid.UUID | None = None,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=1000)] = 100,
) -> list[CardRead]:
    """Cards by code; `search` matches the card code, plate, owner or company."""
    return service.list_cards(
        session,
        tenant_id,
        status=status,
        search=search,
        company_id=company_id,
        offset=offset,
        limit=limit,
    )


@router.post("/cards", status_code=status.HTTP_201_CREATED)
def add_card(data: CardCreate, tenant_id: TenantIdDep, session: SessionDep) -> CardRead:
    return service.add_card(session, tenant_id, data.code, STAFF_ACTOR)


@router.post("/cards/bulk")
def add_cards(data: CardBulkCreate, tenant_id: TenantIdDep, session: SessionDep) -> CardBulkResult:
    """Add many codes to stock; duplicates are skipped and listed, nothing is overwritten."""
    return service.add_cards(session, tenant_id, data.codes, STAFF_ACTOR)


@router.post("/cards/range")
def add_card_range(
    data: CardRangeCreate, tenant_id: TenantIdDep, session: SessionDep
) -> CardBulkResult:
    """Add every code from `first` to `last` (e.g. BB-0413 to BB-0450) to stock."""
    return service.add_card_range(session, tenant_id, data.first, data.last, STAFF_ACTOR)


@router.get("/cards/{card_id}")
def get_card(card_id: uuid.UUID, tenant_id: TenantIdDep, session: SessionDep) -> CardDetail:
    return service.get_card(session, tenant_id, card_id)


@router.post("/cards/{card_id}/status")
def change_card_status(
    card_id: uuid.UUID, data: CardStatusChange, tenant_id: TenantIdDep, session: SessionDep
) -> CardDetail:
    """Lock, unlock, mark lost or damaged, retire or return to stock."""
    return service.change_card_status(session, tenant_id, card_id, data, STAFF_ACTOR)


@router.get("/cards/{card_id}/replacement")
def preview_replacement(
    card_id: uuid.UUID, reason: ReplacementReason, tenant_id: TenantIdDep, session: SessionDep
) -> ReplacementPreview:
    """Fee, cards in stock and earlier replacements before staff replace a card (US-23)."""
    return service.preview_replacement(session, tenant_id, card_id, reason)


@router.post("/cards/{card_id}/replace")
def replace_card(
    card_id: uuid.UUID, data: CardReplace, tenant_id: TenantIdDep, session: SessionDep
) -> CardReplacementRead:
    """Replace a lost or damaged card with one from stock, in one transaction: the old card
    is marked lost or damaged, the new one is issued to the same vehicle and the fee line is
    added to this month's notice. Submitting twice returns the first replacement."""
    return service.replace_card(session, tenant_id, card_id, data, STAFF_ACTOR)


@router.post("/allocations", status_code=status.HTTP_201_CREATED)
def create_allocation(
    data: AllocationCreate, tenant_id: TenantIdDep, session: SessionDep
) -> ParkedVehicle:
    """Staff approve a space for a vehicle (US-07). Refused with 409 and the next free space
    when the space was taken meanwhile; a start date earlier than tomorrow needs
    `confirm_short_notice` (422 `confirmation_required`)."""
    return service.create_allocation(session, tenant_id, data, STAFF_ACTOR)


@router.patch("/allocations/{allocation_id}")
def update_allocation(
    allocation_id: uuid.UUID, data: AllocationUpdate, tenant_id: TenantIdDep, session: SessionDep
) -> ParkedVehicle:
    return service.update_allocation(session, tenant_id, allocation_id, data, STAFF_ACTOR)


@router.post("/allocations/{allocation_id}/end")
def end_allocation(
    allocation_id: uuid.UUID, data: AllocationEnd, tenant_id: TenantIdDep, session: SessionDep
) -> ParkedVehicle:
    return service.end_allocation(session, tenant_id, allocation_id, data, STAFF_ACTOR)


@router.get("/allocations/{allocation_id}/cancel")
def preview_cancel(
    allocation_id: uuid.UUID,
    end_date: date,
    tenant_id: TenantIdDep,
    session: SessionDep,
    company_id: uuid.UUID | None = None,
) -> CancelPreview:
    """The cancel review (US-12): final month basis and the day the card is locked."""
    return service.preview_cancel(session, tenant_id, allocation_id, end_date, company_id)


@router.post("/allocations/{allocation_id}/cancel")
def cancel_allocation(
    allocation_id: uuid.UUID, data: AllocationCancel, tenant_id: TenantIdDep, session: SessionDep
) -> CancelRead:
    """Cancel on the customer's last day of use (US-12), with the confirmation drafts."""
    return service.cancel_allocation(session, tenant_id, allocation_id, data, STAFF_ACTOR)


@router.get("/allocations/{allocation_id}/vehicles")
def list_vehicle_history(
    allocation_id: uuid.UUID, tenant_id: TenantIdDep, session: SessionDep
) -> list[VehiclePeriod]:
    """The vehicles that used the allocation's space, oldest first (US-10)."""
    return service.list_vehicle_history(session, tenant_id, allocation_id)


@router.get("/allocations/{allocation_id}/vehicle-change")
def preview_vehicle_change(
    allocation_id: uuid.UUID,
    tenant_id: TenantIdDep,
    session: SessionDep,
    effective_date: date,
    new_vehicle_id: uuid.UUID | None = None,
    card_action: CardAction = "keep",
    new_card_id: uuid.UUID | None = None,
) -> VehicleChangePreview:
    """The review screen before staff approve a vehicle change (US-10): old and new
    vehicle, the card and the cards in stock, why it cannot be approved, and the
    confirmation approving would send (#94). Saves nothing."""
    return service.preview_vehicle_change(
        session, tenant_id, allocation_id, new_vehicle_id, effective_date, card_action, new_card_id
    )


@router.post("/allocations/{allocation_id}/vehicle-change")
def change_vehicle(
    allocation_id: uuid.UUID, data: VehicleChange, tenant_id: TenantIdDep, session: SessionDep
) -> VehicleChangeRead:
    """Staff approve a vehicle change (US-10): the same allocation continues with the new
    vehicle from the effective date, the card is kept (moved) or replaced in the same
    transaction. A past date or an unverified plate needs its `confirm_*` flag (422
    `confirmation_required`). A future date is booked (#84): the daily pass applies it, card
    included, on that date. Submitting twice returns the first result."""
    return service.change_vehicle(session, tenant_id, allocation_id, data, STAFF_ACTOR)


@router.post("/allocations/{allocation_id}/vehicle-change/cancel")
def cancel_booked_vehicle_change(
    allocation_id: uuid.UUID, tenant_id: TenantIdDep, session: SessionDep
) -> list[VehiclePeriod]:
    """Staff cancel the vehicle change booked for a later date (#84); returns the history."""
    return service.cancel_booked_vehicle_change(session, tenant_id, allocation_id, STAFF_ACTOR)


@router.post("/allocations/{allocation_id}/void", status_code=status.HTTP_204_NO_CONTENT)
def void_allocation(
    allocation_id: uuid.UUID, data: AllocationVoid, tenant_id: TenantIdDep, session: SessionDep
) -> Response:
    service.void_allocation(session, tenant_id, allocation_id, data.reason, STAFF_ACTOR)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ---------------------------------------------------------------------------
# Space type swap (US-11)
# ---------------------------------------------------------------------------


@router.get("/allocations/{allocation_id}/swap", response_model=SwapPreview)
def preview_swap(
    allocation_id: uuid.UUID,
    new_vehicle_type: VehicleType,
    tenant_id: TenantIdDep,
    session: SessionDep,
    effective_date: date | None = None,
) -> SwapPreview:
    """What a swap to `new_vehicle_type` from `effective_date` (default tomorrow, the first
    day a card can be ready) would find: free spaces, the lease limit, the card and stock,
    and an open swap waitlist entry. Saves nothing."""
    start = effective_date or service.earliest_start_date(_today())
    return service.preview_swap(session, tenant_id, allocation_id, new_vehicle_type, start)


@router.get("/allocations/{allocation_id}/swap/confirmation")
def preview_swap_confirmation(
    allocation_id: uuid.UUID,
    new_vehicle_type: VehicleType,
    effective_date: date,
    space_id: uuid.UUID,
    tenant_id: TenantIdDep,
    session: SessionDep,
) -> list[ConfirmationDraft]:
    """The confirmation approving the swap onto `space_id` would send (US-11), the
    customer's language first. Saves nothing; approval checks everything again."""
    return service.preview_swap_confirmation(
        session, tenant_id, allocation_id, new_vehicle_type, effective_date, space_id
    )


@router.post("/allocations/{allocation_id}/swap", response_model=SwapResult, status_code=201)
def swap_allocation(
    allocation_id: uuid.UUID,
    data: SwapRequest,
    tenant_id: TenantIdDep,
    session: SessionDep,
) -> SwapResult:
    """Approve a space-type swap (US-11): end the current allocation and start a new one on
    a space of the new type for the holder's vehicle of that type, in one transaction.
    A short-notice or past effective date needs its `confirm_*` flag (422
    `confirmation_required`). Returns both allocations and confirmation drafts."""
    return service.swap_allocation(session, tenant_id, allocation_id, data, STAFF_ACTOR)


@router.post(
    "/allocations/{allocation_id}/swap-waitlist",
    response_model=SwapWaitlistResult,
    status_code=201,
)
def join_swap_waitlist(
    allocation_id: uuid.UUID,
    data: SwapWaitlistRequest,
    tenant_id: TenantIdDep,
    session: SessionDep,
) -> SwapWaitlistResult:
    """Join the swap waitlist when no space of the new type is free (US-11).

    The existing allocation is kept. If the member already has an active swap waitlist
    entry for this allocation and type, the existing entry is returned (idempotent).
    """
    return service.join_swap_waitlist(session, tenant_id, allocation_id, data, STAFF_ACTOR)


@router.post("/waitlist/{entry_id}/withdraw", response_model=WaitlistEntryRead)
def withdraw_waitlist_entry(
    entry_id: uuid.UUID, data: WaitlistWithdraw, tenant_id: TenantIdDep, session: SessionDep
) -> WaitlistEntryRead:
    """The customer withdraws: the entry leaves the queue and the others move up; the space
    they hold stays as it is (US-11 scenario 4)."""
    return service.withdraw_waitlist_entry(session, tenant_id, entry_id, data.reason, STAFF_ACTOR)


@router.get("/waitlist")
def list_waitlist(
    vehicle_type: VehicleType, tenant_id: TenantIdDep, session: SessionDep
) -> list[WaitlistRow]:
    """The queue for one vehicle type, first in line first (US-21 Waitlist page). New-space
    (US-08) and swap (US-11) entries share it; `position` is the place in line."""
    return service.list_waitlist_rows(session, tenant_id, vehicle_type)


@router.post("/waitlist/{entry_id}/remove")
def remove_from_waitlist(
    entry_id: uuid.UUID, data: WaitlistRemove, tenant_id: TenantIdDep, session: SessionDep
) -> WaitlistEntryRead:
    """Staff take an entry off the queue with a reason (US-21); everyone behind it moves up.
    Refused when the entry has already left the queue."""
    return service.leave_waitlist(
        session, tenant_id, entry_id, status="removed", reason=data.reason, actor=STAFF_ACTOR
    )


# Offer a freed space to the queue (US-09 #50)


@router.post("/waitlist/offer", status_code=status.HTTP_201_CREATED)
def offer_free_space(
    data: OfferFreeSpace, tenant_id: TenantIdDep, session: SessionDep
) -> SpaceHoldRead:
    """Offer a space that is free now to the first customer waiting for that type. Freed
    spaces are offered automatically; this is for spaces that were free already."""
    return service.offer_free_space(session, tenant_id, data.vehicle_type, STAFF_ACTOR)


@router.get("/holds")
def list_holds(
    tenant_id: TenantIdDep, session: SessionDep, active_only: bool = True
) -> list[SpaceHoldRead]:
    """Spaces held for the waitlist; only `offered` and `confirmed` ones by default."""
    return service.list_holds(session, tenant_id, active_only=active_only)


@router.get("/holds/{hold_id}")
def get_hold(hold_id: uuid.UUID, tenant_id: TenantIdDep, session: SessionDep) -> SpaceHoldRead:
    return service.get_hold(session, tenant_id, hold_id)


@router.post("/holds/{hold_id}/confirm")
def confirm_hold(hold_id: uuid.UUID, tenant_id: TenantIdDep, session: SessionDep) -> SpaceHoldRead:
    """The customer said yes: the hold stops expiring until staff approve the allocation."""
    return service.confirm_hold(session, tenant_id, hold_id, STAFF_ACTOR)


@router.post("/holds/{hold_id}/decline")
def decline_hold(
    hold_id: uuid.UUID, data: HoldDecline, tenant_id: TenantIdDep, session: SessionDep
) -> SpaceHoldRead:
    """The customer said no, or staff pass the space on: it goes to the next in line."""
    return service.decline_hold(session, tenant_id, hold_id, data.reason, STAFF_ACTOR)


@router.get("/settings")
def get_settings(tenant_id: TenantIdDep, session: SessionDep) -> ParkingSettingsRead:
    return service.get_settings(session, tenant_id)


@router.put("/settings")
def update_settings(
    data: ParkingSettingsUpdate, tenant_id: TenantIdDep, session: SessionDep
) -> ParkingSettingsRead:
    """Days a customer has to confirm a held space (1 to 30; 3 until BeBee decides)."""
    return service.update_settings(session, tenant_id, data, STAFF_ACTOR)
