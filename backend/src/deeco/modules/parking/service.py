"""Public Parking functions. Other modules call these; they never query Parking tables."""

import logging
import re
import uuid
from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime, time, timedelta
from typing import NamedTuple
from zoneinfo import ZoneInfo

from sqlalchemy import and_, event, exists, func, or_, select
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from deeco.core import audit
from deeco.core.exceptions import (
    BusinessRuleError,
    ConfirmationRequiredError,
    ConflictError,
    NotFoundError,
)
from deeco.modules.directory import service as directory
from deeco.modules.directory.schemas import CompanyRead, VehicleDetail
from deeco.modules.parking.models import (
    CARD_STATUSES,
    DEFAULT_OFFER_HOLD_DAYS,
    HOLD_ACTIVE,
    WAITLIST_ACTIVE,
    Allocation,
    AllocationVehicle,
    Card,
    CardEvent,
    CardReplacement,
    ParkingSettings,
    Space,
    SpaceHold,
    WaitlistEntry,
    Zone,
)
from deeco.modules.parking.schemas import (
    MAX_BULK_CARDS,
    MAX_BULK_SPACES,
    AllocationCancel,
    AllocationCreate,
    AllocationEnd,
    AllocationUpdate,
    Availability,
    CancelPreview,
    CancelRead,
    CardAction,
    CardBulkResult,
    CardDetail,
    CardEventRead,
    CardFeeLine,
    CardRead,
    CardReplace,
    CardReplacementRead,
    CardStatusChange,
    CardStock,
    CardSummary,
    ChangeWarning,
    CompanySpacesHeld,
    CompanyVehicles,
    ConfirmationDraft,
    FeeLine,
    Language,
    MonthBasis,
    ParkedVehicle,
    ParkingSettingsRead,
    ParkingSettingsUpdate,
    PastReplacement,
    ReplacementPreview,
    ReplacementReason,
    RequestVehicleChange,
    SpaceBulkActionResult,
    SpaceBulkDisable,
    SpaceBulkResult,
    SpaceCandidate,
    SpaceCreate,
    SpaceHolder,
    SpaceHoldRead,
    SpaceRangeCreate,
    SpaceRead,
    SpaceRefused,
    SpaceSelection,
    SpaceUse,
    StockCard,
    SwapPreview,
    SwapRequest,
    SwapResult,
    SwapWaitlistRequest,
    SwapWaitlistResult,
    TypeUsage,
    UsageDay,
    VehicleChange,
    VehicleChangePreview,
    VehicleChangeRead,
    VehiclePeriod,
    VehicleSummary,
    VehicleType,
    WaitlistEntryRead,
    WaitlistJoin,
    WaitlistRow,
    ZoneCreate,
    ZoneRead,
    ZoneUpdate,
)

MAX_CANDIDATES = 10
CARD_WARRANTY_MONTHS = 6
# "Today" is the tenant's local date; until tenants have a time zone setting, use BeBee's.
TENANT_TIME_ZONE = ZoneInfo("Asia/Ho_Chi_Minh")

logger = logging.getLogger("deeco.parking")


# BeBee: a card is registered 1 day before the start date.
CARD_NOTICE_DAYS = 1
# BeBee fee rule: the 15th and later count as the second half of the month.
HALF_MONTH_FROM_DAY = 15


def tenant_today() -> date:
    return datetime.now(TENANT_TIME_ZONE).date()


def earliest_start_date(requested_on: date) -> date:
    """The first start date that leaves the building a day to register the card."""
    return requested_on + timedelta(days=CARD_NOTICE_DAYS)


def first_month_basis(start_date: date) -> MonthBasis:
    """Starting before the 15th bills a full month; from the 15th, half a month."""
    return "full" if start_date.day < HALF_MONTH_FROM_DAY else "half"


def last_month_basis(end_date: date) -> MonthBasis:
    """Ending on or before the 15th bills half a month; after the 15th, a full month (BeBee,
    26 Nov 2026, the same rule as billing: the template's example ends on the 15th, half)."""
    return "half" if end_date.day <= HALF_MONTH_FROM_DAY else "full"


def check_availability(
    session: Session,
    tenant_id: uuid.UUID,
    vehicle_type: VehicleType,
    start_date: date,
    *,
    limit: int = MAX_CANDIDATES,
    for_entry_id: uuid.UUID | None = None,
    for_request_id: uuid.UUID | None = None,
) -> Availability:
    """Count the spaces free for `vehicle_type` from `start_date` onwards.

    A space is free when it is active, sits in an active zone of that vehicle type and
    has no non-voided allocation on or after `start_date` (an allocation that starts
    later also blocks it, decision 3). A space held for the waitlist (US-09) is not free
    either, except for the entry it is held for (`for_entry_id`), so staff approving that
    customer see it; nor is a space held for a service request (US-24), except for that
    request (`for_request_id`).
    """
    vehicle_type = VehicleType(vehicle_type)
    taken = exists().where(
        Allocation.tenant_id == Space.tenant_id,
        Allocation.space_id == Space.id,
        Allocation.voided_at.is_(None),
        or_(Allocation.end_date.is_(None), Allocation.end_date >= start_date),
    )
    held = exists().where(
        SpaceHold.tenant_id == Space.tenant_id,
        SpaceHold.space_id == Space.id,
        SpaceHold.status.in_(HOLD_ACTIVE),
        *([SpaceHold.waitlist_entry_id != for_entry_id] if for_entry_id else []),
        *(
            [or_(SpaceHold.request_id.is_(None), SpaceHold.request_id != for_request_id)]
            if for_request_id
            else []
        ),
    )
    rows = session.execute(
        select(Space.id, Space.zone_id, Zone.name, Space.number)
        .join(Zone, and_(Zone.tenant_id == Space.tenant_id, Zone.id == Space.zone_id))
        .where(
            Space.tenant_id == tenant_id,
            Space.status == "active",
            Zone.status == "active",
            Zone.vehicle_type == vehicle_type.value,
            ~taken,
            ~held,
        )
        .order_by(func.lower(Zone.name), func.length(Space.number), func.lower(Space.number))
    ).all()
    return Availability(
        vehicle_type=vehicle_type,
        start_date=start_date,
        free_count=len(rows),
        candidates=[
            SpaceCandidate(space_id=r[0], zone_id=r[1], zone_name=r[2], number=r[3])
            for r in rows[:limit]
        ],
        checked_at=datetime.now(UTC),
    )


def _held_on_or_after(tenant_id: uuid.UUID, on_date: date, to_date: date | None = None):
    """Non-voided allocations of the tenant that run on or after `on_date` and, when
    `to_date` is given, start on or before it (both inclusive)."""
    conditions = [
        Allocation.tenant_id == tenant_id,
        Allocation.voided_at.is_(None),
        or_(Allocation.end_date.is_(None), Allocation.end_date >= on_date),
    ]
    if to_date is not None:
        conditions.append(Allocation.start_date <= to_date)
    return conditions


def list_vehicles(
    session: Session,
    tenant_id: uuid.UUID,
    *,
    on_date: date,
    to_date: date | None = None,
    company_id: uuid.UUID | None = None,
    allocation_id: uuid.UUID | None = None,
    offset: int = 0,
    limit: int = 100,
    with_period_plates: bool = False,
) -> list[ParkedVehicle]:
    """Vehicles holding a space on or after `on_date` (future starts included), and up to
    `to_date` when given, sorted by company name, zone and space.

    Each row carries the allocation's current card (active or locked, on the allocation's
    current vehicle), if any, and the company, owner and plate from Directory. A card locked
    by a vehicle change with a new card keeps the old vehicle, so it is not the current one.
    Sorting by company name needs Directory, so the matching rows are sorted and paged here
    rather than in SQL; a tenant has hundreds of allocations, not millions.
    """
    query = (
        select(Allocation, Zone.vehicle_type, Zone.name, Space.number, Card.code, Card.status)
        .join(Space, and_(Space.tenant_id == Allocation.tenant_id, Space.id == Allocation.space_id))
        .join(Zone, and_(Zone.tenant_id == Space.tenant_id, Zone.id == Space.zone_id))
        .outerjoin(
            Card,
            and_(
                Card.tenant_id == Allocation.tenant_id,
                Card.allocation_id == Allocation.id,
                Card.vehicle_id == Allocation.vehicle_id,
                Card.status.in_(("active", "locked")),
            ),
        )
        .where(*_held_on_or_after(tenant_id, on_date, to_date))
    )
    if company_id is not None:
        query = query.where(Allocation.company_id == company_id)
    if allocation_id is not None:
        query = query.where(Allocation.id == allocation_id)
    rows = session.execute(query).all()

    companies = directory.get_companies(session, tenant_id, (r[0].company_id for r in rows))
    members = directory.get_members(session, tenant_id, (r[0].member_id for r in rows))
    vehicles = directory.get_vehicles(session, tenant_id, (r[0].vehicle_id for r in rows))
    result = [
        ParkedVehicle(
            vehicle_id=allocation.vehicle_id,
            vehicle_type=vehicle_type,
            plate=vehicles[allocation.vehicle_id].plate_raw,
            brand_model=vehicles[allocation.vehicle_id].brand_model,
            member_id=allocation.member_id,
            member_name=members[allocation.member_id].full_name,
            company_id=allocation.company_id,
            company_name=companies[allocation.company_id].name,
            allocation_id=allocation.id,
            space_id=allocation.space_id,
            zone_name=zone_name,
            space_number=space_number,
            start_date=allocation.start_date,
            end_date=allocation.end_date,
            card_code=card_code,
            card_status=card_status,
            end_reason=allocation.end_reason,
            first_month=first_month_basis(allocation.start_date),
            last_month=last_month_basis(allocation.end_date) if allocation.end_date else None,
        )
        for allocation, vehicle_type, zone_name, space_number, card_code, card_status in rows
    ]
    result.sort(
        key=lambda v: (
            v.company_name.lower(),
            v.zone_name.lower(),
            len(v.space_number),
            v.space_number.lower(),
            v.start_date,
        )
    )
    page = result[offset : offset + limit]
    if with_period_plates:
        _attach_period_plates(session, tenant_id, page, on_date, to_date or on_date)
    return page


def _attach_period_plates(
    session: Session,
    tenant_id: uuid.UUID,
    rows: list[ParkedVehicle],
    start: date,
    end: date,
) -> None:
    """Fill each row's `period_plates`: the plates that held its space at any time in
    [start, end], oldest first, so a US-10 vehicle change inside the period reads as
    "old -> new". A row whose vehicle did not change in the period keeps a single plate.

    One batched history query plus one Directory lookup for every allocation on the page.
    """
    if not rows:
        return
    history = session.execute(
        select(AllocationVehicle.allocation_id, AllocationVehicle.vehicle_id)
        .where(
            AllocationVehicle.tenant_id == tenant_id,
            AllocationVehicle.allocation_id.in_([r.allocation_id for r in rows]),
            AllocationVehicle.voided_at.is_(None),
            AllocationVehicle.valid_from <= end,
            or_(AllocationVehicle.valid_to.is_(None), AllocationVehicle.valid_to >= start),
        )
        .order_by(AllocationVehicle.allocation_id, AllocationVehicle.valid_from)
    ).all()
    plates = directory.get_vehicles(session, tenant_id, (vehicle_id for _, vehicle_id in history))
    by_allocation: dict[uuid.UUID, list[str]] = {}
    for allocation_id, vehicle_id in history:
        plate = plates[vehicle_id].plate_raw
        seen = by_allocation.setdefault(allocation_id, [])
        if not seen or seen[-1] != plate:  # drop a repeat of the same plate
            seen.append(plate)
    for row in rows:
        row.period_plates = by_allocation.get(row.allocation_id) or [row.plate]


def list_companies(
    session: Session, tenant_id: uuid.UUID, *, on_date: date, to_date: date | None = None
) -> list[CompanyVehicles]:
    """Companies with vehicles holding a space in the period, with their counts, by name."""
    rows = session.execute(
        select(Allocation.company_id, func.count(func.distinct(Allocation.vehicle_id)))
        .where(*_held_on_or_after(tenant_id, on_date, to_date))
        .group_by(Allocation.company_id)
    ).all()
    names = directory.get_companies(session, tenant_id, (r[0] for r in rows))
    result = [
        CompanyVehicles(company_id=r[0], company_name=names[r[0]].name, vehicle_count=r[1])
        for r in rows
    ]
    return sorted(result, key=lambda c: c.company_name.lower())


# ---------------------------------------------------------------------------
# Zones, spaces and usage (US-21 #62)
# ---------------------------------------------------------------------------

# A tenant has hundreds of registrations; the usage and space pages show them all.
_ALL = 100_000
_SPACE_STATES = ("space", "held", "offered", "free", "booked", "disabled")


def list_zones(
    session: Session, tenant_id: uuid.UUID, *, on_date: date | None = None
) -> list[ZoneRead]:
    """Zones by vehicle type and name, with their spaces counted on `on_date` (default
    today): held, free (the `check_availability` rule), booked from a later day, disabled."""
    day = on_date or tenant_today()
    # A deleted zone (inactive, kept for its history) is not listed.
    zones = session.scalars(
        select(Zone)
        .where(Zone.tenant_id == tenant_id, Zone.status == "active")
        .order_by(Zone.vehicle_type, func.lower(Zone.name))
    ).all()
    counts = {zone.id: dict.fromkeys(_SPACE_STATES, 0) for zone in zones}
    offered = set(_active_holds_by_space(session, tenant_id))
    for space, zone, held, booked_from in _space_rows(
        session, tenant_id, day, Zone.status == "active"
    ):
        count = counts[zone.id]
        count["space"] += 1
        state = _space_state(space, zone, held, booked_from, space.id in offered)
        if state:
            count[state] += 1
    return [
        ZoneRead(
            id=zone.id,
            name=zone.name,
            vehicle_type=zone.vehicle_type,
            status=zone.status,
            space_count=counts[zone.id]["space"],
            held_count=counts[zone.id]["held"],
            free_count=counts[zone.id]["free"],
            booked_count=counts[zone.id]["booked"],
            offered_count=counts[zone.id]["offered"],
            disabled_count=counts[zone.id]["disabled"],
            capacity_only=zone.capacity_only,
        )
        for zone in zones
    ]


def add_zone(session: Session, tenant_id: uuid.UUID, data: ZoneCreate, actor: str) -> ZoneRead:
    """DC-70: add an empty, active zone; refused when the tenant already has a zone of that
    name (case-insensitive)."""
    zone = _add_zone(session, tenant_id, data, actor)
    if data.capacity_only:
        zone.capacity_only = True
        _set_capacity(session, tenant_id, zone, data.capacity or 0, actor)
    session.commit()
    return _zone_read(session, tenant_id, zone.id)


def _add_zone(session: Session, tenant_id: uuid.UUID, data: ZoneCreate, actor: str) -> Zone:
    """`add_zone` without the commit (the #79 import commits once per zone)."""
    existing = session.scalar(
        select(Zone.name).where(
            Zone.tenant_id == tenant_id, func.lower(Zone.name) == data.name.lower()
        )
    )
    if existing is not None:
        raise ConflictError(f"Đã có khu {existing}.")
    taken = ConflictError(f"Đã có khu {data.name}.")
    zone = Zone(
        tenant_id=tenant_id,
        name=data.name,
        vehicle_type=data.vehicle_type.value,
        created_by=actor,
    )
    try:
        with session.begin_nested():
            session.add(zone)
            session.flush()
    except IntegrityError:
        # Added by someone else at the same moment.
        raise taken from None
    audit.record(
        tenant_id=tenant_id,
        actor=actor,
        action="create",
        entity="zone",
        entity_id=zone.id,
        changes={"name": zone.name, "vehicle_type": zone.vehicle_type},
    )
    return zone


def _zone_read(session: Session, tenant_id: uuid.UUID, zone_id: uuid.UUID) -> ZoneRead:
    return next(z for z in list_zones(session, tenant_id) if z.id == zone_id)


def _get_zone(session: Session, tenant_id: uuid.UUID, zone_id: uuid.UUID, *, lock=False) -> Zone:
    """An active zone; a deleted one (kept as inactive for its history) is not found."""
    query = select(Zone).where(
        Zone.tenant_id == tenant_id, Zone.id == zone_id, Zone.status == "active"
    )
    zone = session.scalar(query.with_for_update() if lock else query)
    if zone is None:
        raise NotFoundError("Không tìm thấy khu vực.")
    return zone


def _zone_space_count(session: Session, tenant_id: uuid.UUID, zone_id: uuid.UUID) -> int:
    return session.scalar(
        select(func.count()).where(Space.tenant_id == tenant_id, Space.zone_id == zone_id)
    )


def update_zone(
    session: Session, tenant_id: uuid.UUID, zone_id: uuid.UUID, data: ZoneUpdate, actor: str
) -> ZoneRead:
    """DC-70: rename a zone, or change its vehicle type while it has no spaces (its spaces,
    registrations and queue all follow the zone's type)."""
    zone = _get_zone(session, tenant_id, zone_id, lock=True)
    changes: dict[str, object] = {}
    if data.name is not None and data.name != zone.name:
        existing = session.scalar(
            select(Zone.name).where(
                Zone.tenant_id == tenant_id,
                Zone.id != zone.id,
                func.lower(Zone.name) == data.name.lower(),
            )
        )
        if existing is not None:
            raise ConflictError(f"Đã có khu {existing}.")
        changes["name"] = {"from": zone.name, "to": data.name}
        zone.name = data.name
    if data.vehicle_type is not None and data.vehicle_type.value != zone.vehicle_type:
        if _zone_space_count(session, tenant_id, zone.id):
            raise BusinessRuleError(
                f"Khu {zone.name} đã có chỗ đậu nên không đổi được loại xe. "
                "Hãy tạo khu mới cho loại xe kia."
            )
        changes["vehicle_type"] = {"from": zone.vehicle_type, "to": data.vehicle_type.value}
        zone.vehicle_type = data.vehicle_type.value
    if data.capacity_only is not None and data.capacity_only != zone.capacity_only:
        changes["capacity_only"] = {"from": zone.capacity_only, "to": data.capacity_only}
        zone.capacity_only = data.capacity_only
    if data.capacity is not None:
        if not zone.capacity_only:
            raise BusinessRuleError("Chỉ khu quản lý theo sức chứa mới đặt được số chỗ.")
        _set_capacity(session, tenant_id, zone, data.capacity, actor)
    if changes:
        try:
            with session.begin_nested():
                session.flush()
        except IntegrityError:
            # Renamed to the same name by someone else at the same moment.
            raise ConflictError(f"Đã có khu {data.name}.") from None
        audit.record(
            tenant_id=tenant_id,
            actor=actor,
            action="update",
            entity="zone",
            entity_id=zone.id,
            changes=changes,
        )
    session.commit()
    return _zone_read(session, tenant_id, zone.id)


CAPACITY_REASON = "Giảm sức chứa khu"


def _set_capacity(
    session: Session, tenant_id: uuid.UUID, zone: Zone, capacity: int, actor: str
) -> None:
    """DC-70: give a capacity-only zone exactly `capacity` spaces in use. Flushes, never
    commits; the zone row is locked by the caller.

    Growing first puts back spaces taken away by an earlier reduction, then adds spaces
    numbered 001, 002... after the zone's highest number. Shrinking takes free spaces away
    from the highest number down: one that never had a registration or hold is deleted,
    one with history is blocked (`CAPACITY_REASON`). Refused when fewer spaces are free
    than must go, so no registration, booking or hold is ever moved or lost."""
    spaces = session.scalars(
        select(Space)
        .where(Space.tenant_id == tenant_id, Space.zone_id == zone.id)
        .with_for_update()
    ).all()
    order = lambda s: (len(s.number), s.number.lower())  # noqa: E731
    active = sorted((s for s in spaces if s.status == "active"), key=order)
    if capacity > len(active):
        missing = capacity - len(active)
        for space in sorted(
            (s for s in spaces if s.status == "disabled" and s.disabled_reason == CAPACITY_REASON),
            key=order,
        )[:missing]:
            _enable(session, tenant_id, space, actor)
            missing -= 1
        taken = {s.number.lower() for s in spaces}
        digits = [int(s.number) for s in spaces if s.number.isdigit()]
        n = max(digits, default=0)
        new: list[Space] = []
        while len(new) < missing:
            n += 1
            number = f"{n:03d}"
            if number.lower() not in taken:
                new.append(
                    Space(tenant_id=tenant_id, zone_id=zone.id, number=number, created_by=actor)
                )
        session.add_all(new)
        session.flush()
        for space in new:
            audit.record(
                tenant_id=tenant_id,
                actor=actor,
                action="create",
                entity="space",
                entity_id=space.id,
                changes={"zone_id": zone.id, "number": space.number},
            )
            offer_space_to_queue(session, tenant_id, space.id, tenant_today(), actor)
    elif capacity < len(active):
        extra = len(active) - capacity
        for space in reversed(active):
            if extra == 0:
                break
            try:
                _delete_space(session, tenant_id, space, actor)
            except BusinessRuleError:
                try:
                    _disable(session, tenant_id, space, CAPACITY_REASON, actor)
                except BusinessRuleError:
                    continue  # in use, booked or held: it stays
            extra -= 1
        if extra:
            # Nothing is saved: the request fails and the transaction rolls back.
            raise BusinessRuleError(
                f"Khu {zone.name} đang có chỗ được dùng, đặt trước hoặc giữ cho khách, nên "
                f"sức chứa tối thiểu là {capacity + extra}."
            )
    audit.record(
        tenant_id=tenant_id,
        actor=actor,
        action="set_capacity",
        entity="zone",
        entity_id=zone.id,
        changes={"capacity": capacity},
    )


def delete_zone(session: Session, tenant_id: uuid.UUID, zone_id: uuid.UUID, actor: str) -> None:
    """DC-70: delete a zone whose spaces are all free: no registration runs on them or
    starts later, and none is held for the waitlist.

    A zone whose spaces never had a registration (voided ones included) nor a hold goes
    for good, with its spaces. One with history is kept for parking and billing: its spaces
    are blocked, the zone becomes inactive (no list or picker shows it) and is renamed
    "<name> (deleted dd/mm/yyyy)", so the name is free for a new zone."""
    # The row lock makes a space added at the same moment wait for this delete (its foreign
    # key takes a key-share lock on the zone), then fail as "zone not found".
    zone = _get_zone(session, tenant_id, zone_id, lock=True)
    spaces = session.scalars(
        select(Space)
        .where(Space.tenant_id == tenant_id, Space.zone_id == zone.id)
        .order_by(Space.id)
        .with_for_update()
    ).all()
    in_use = [r for space in spaces if (r := _in_use_reason(session, tenant_id, space))]
    if in_use:
        more = f" (và {len(in_use) - 3} chỗ khác)" if len(in_use) > 3 else ""
        raise BusinessRuleError(
            f"Khu {zone.name} còn chỗ đang dùng nên chưa xoá được: " + " ".join(in_use[:3]) + more
        )
    space_ids = [space.id for space in spaces]
    has_history = bool(space_ids) and bool(
        session.scalar(
            select(
                exists().where(
                    Allocation.tenant_id == tenant_id, Allocation.space_id.in_(space_ids)
                )
            )
        )
        or session.scalar(
            select(
                exists().where(SpaceHold.tenant_id == tenant_id, SpaceHold.space_id.in_(space_ids))
            )
        )
    )
    changes: dict = {"name": zone.name, "vehicle_type": zone.vehicle_type, "spaces": len(spaces)}
    if has_history:
        for space in spaces:
            if space.status == "active":
                space.status = "disabled"
                space.disabled_reason = ZONE_DELETED_REASON
        zone.status = "inactive"
        zone.name = _deleted_zone_name(session, tenant_id, zone)
        changes |= {"kept_for_history": True, "renamed_to": zone.name}
    else:
        for space in spaces:
            session.delete(space)
        session.flush()
        session.delete(zone)
    session.flush()
    audit.record(
        tenant_id=tenant_id,
        actor=actor,
        action="delete",
        entity="zone",
        entity_id=zone_id,
        changes=changes,
    )
    session.commit()


ZONE_DELETED_REASON = "Khu đã xoá"


def _deleted_zone_name(session: Session, tenant_id: uuid.UUID, zone: Zone) -> str:
    """ "C1 (deleted 07/12/2026)", with " #2", " #3"... when that name is taken."""
    base = f"{zone.name} (deleted {tenant_today():%d/%m/%Y})"
    taken = set(
        session.scalars(
            select(func.lower(Zone.name)).where(
                Zone.tenant_id == tenant_id, Zone.name.ilike(f"{base}%"), Zone.id != zone.id
            )
        )
    )
    name, n = base, 1
    while name.lower() in taken:
        n += 1
        name = f"{base} #{n}"
    return name


def list_spaces(
    session: Session,
    tenant_id: uuid.UUID,
    *,
    zone_id: uuid.UUID | None = None,
    status: str | None = None,
    search: str | None = None,
    on_date: date | None = None,
    company_id: uuid.UUID | None = None,
) -> list[SpaceRead]:
    """Spaces by zone and number, each with who holds it on `on_date` (default today):
    member, company, plate and card. `search` matches the space number, company, member or
    plate; `company_id` keeps the spaces that company holds on the day (Ops Hub's company
    picker). Spaces of a deleted zone are not listed."""
    conditions = [Zone.status == "active"]
    if zone_id is not None:
        conditions.append(Space.zone_id == zone_id)
    if status is not None:
        conditions.append(Space.status == status)
    spaces = _spaces(session, tenant_id, on_date or tenant_today(), *conditions)
    if company_id is not None:
        spaces = [s for s in spaces if s.holder is not None and s.holder.company_id == company_id]
    if search and search.strip():
        spaces = [s for s in spaces if _space_matches(s, search.strip())]
    return spaces


def get_space(
    session: Session, tenant_id: uuid.UUID, space_id: uuid.UUID, *, on_date: date | None = None
) -> SpaceRead:
    found = _spaces(session, tenant_id, on_date or tenant_today(), Space.id == space_id)
    if not found:
        raise NotFoundError("Không tìm thấy chỗ đậu.")
    return found[0]


def add_space(session: Session, tenant_id: uuid.UUID, data: SpaceCreate, actor: str) -> SpaceRead:
    """Add a numbered space to a zone; refused when the zone already has that number
    (case-insensitive)."""
    space = _add_space(session, tenant_id, data, actor)
    # US-09: a new space goes to the first in the queue before anyone else.
    offer_space_to_queue(session, tenant_id, space.id, tenant_today(), actor)
    session.commit()
    return get_space(session, tenant_id, space.id)


def _add_space(session: Session, tenant_id: uuid.UUID, data: SpaceCreate, actor: str) -> Space:
    """`add_space` without the offer and the commit. The #79 import places a space's holder
    first and offers the spaces still free after its commit."""
    zone = session.scalar(
        select(Zone).where(
            Zone.tenant_id == tenant_id, Zone.id == data.zone_id, Zone.status == "active"
        )
    )
    if zone is None:
        raise NotFoundError("Không tìm thấy khu vực.")
    taken = ConflictError(f"Khu {zone.name} đã có chỗ {data.number}.")
    if session.scalar(
        select(
            exists().where(
                Space.tenant_id == tenant_id,
                Space.zone_id == zone.id,
                func.lower(Space.number) == data.number.lower(),
            )
        )
    ):
        raise taken
    space = Space(tenant_id=tenant_id, zone_id=zone.id, number=data.number, created_by=actor)
    try:
        with session.begin_nested():
            session.add(space)
            session.flush()
    except IntegrityError:
        # Added by someone else at the same moment.
        raise taken from None
    audit.record(
        tenant_id=tenant_id,
        actor=actor,
        action="create",
        entity="space",
        entity_id=space.id,
        changes={"zone_id": zone.id, "number": space.number},
    )
    return space


def space_range_numbers(first: str, last: str) -> list[str]:
    """Every space number from `first` to `last`, such as "S2-01" to "S2-50" (DC-70).

    Same rule as card ranges (`card_range_codes`): both end in digits, share what comes
    before them, and the numbers keep the first one's width. Each number must be a valid
    space number (`SpaceCreate`)."""
    first, last = first.strip().upper(), last.strip().upper()
    start, end = _RANGE_CODE.match(first), _RANGE_CODE.match(last)
    if not start or not end:
        raise BusinessRuleError("Số chỗ đầu và cuối phải kết thúc bằng chữ số.")
    if start.group(1) != end.group(1):
        raise BusinessRuleError("Số chỗ đầu và cuối phải có cùng phần chữ phía trước số.")
    prefix, width = start.group(1), len(start.group(2))
    low, high = int(start.group(2)), int(end.group(2))
    if low > high:
        raise BusinessRuleError("Số chỗ đầu phải nhỏ hơn hoặc bằng số chỗ cuối.")
    if high - low + 1 > MAX_BULK_SPACES:
        raise BusinessRuleError(f"Mỗi lần chỉ thêm được tối đa {MAX_BULK_SPACES} chỗ.")
    numbers = [f"{prefix}{n:0{width}d}" for n in range(low, high + 1)]
    for number in (numbers[0], numbers[-1]):
        try:
            SpaceCreate(zone_id=uuid.UUID(int=0), number=number)
        except ValueError as exc:
            raise BusinessRuleError(f"Số chỗ {number} không hợp lệ.") from exc
    return numbers


def add_space_range(
    session: Session, tenant_id: uuid.UUID, data: SpaceRangeCreate, actor: str
) -> SpaceBulkResult:
    """Add every space from `first` to `last` to a zone in one transaction (DC-70). A number
    the zone already has (case-insensitive) is skipped and reported; nothing is changed.
    Each new space is offered to the waitlist, as `add_space` does."""
    numbers = space_range_numbers(data.first, data.last)
    zone = session.scalar(
        select(Zone)
        .where(Zone.tenant_id == tenant_id, Zone.id == data.zone_id, Zone.status == "active")
        .with_for_update()
    )
    if zone is None:
        raise NotFoundError("Không tìm thấy khu vực.")
    existing = {
        n.lower()
        for n in session.scalars(
            select(Space.number).where(Space.tenant_id == tenant_id, Space.zone_id == zone.id)
        )
    }
    added = [n for n in numbers if n.lower() not in existing]
    duplicates = [n for n in numbers if n.lower() in existing]
    spaces = [
        Space(tenant_id=tenant_id, zone_id=zone.id, number=n, created_by=actor) for n in added
    ]
    session.add_all(spaces)
    try:
        session.flush()
    except IntegrityError as exc:
        session.rollback()
        raise ConflictError("Một số chỗ vừa được người khác thêm. Thử lại.") from exc
    for space in spaces:
        audit.record(
            tenant_id=tenant_id,
            actor=actor,
            action="create",
            entity="space",
            entity_id=space.id,
            changes={"zone_id": zone.id, "number": space.number},
        )
    # US-09: new spaces go to the queue before anyone else.
    for space in spaces:
        offer_space_to_queue(session, tenant_id, space.id, tenant_today(), actor)
    session.commit()
    return SpaceBulkResult(added=added, duplicates=duplicates)


def disable_space(
    session: Session, tenant_id: uuid.UUID, space_id: uuid.UUID, reason: str, actor: str
) -> SpaceRead:
    """Take a space out of use with a reason. Refused while a registration runs on it or
    starts later, until that one is ended or moved; a disabled space is never free (US-05).
    The space row is locked, as `create_allocation` locks it, so the two cannot race."""
    _disable(session, tenant_id, _locked_space(session, tenant_id, space_id), reason, actor)
    session.commit()
    return get_space(session, tenant_id, space_id)


def _disable(session: Session, tenant_id: uuid.UUID, space: Space, reason: str, actor: str) -> None:
    """`disable_space` on a locked space, without the commit; refused with a reason."""
    if space.status == "disabled":
        raise BusinessRuleError(f"Chỗ {space.number} đã tạm ngưng sử dụng.")
    reason_in_use = _in_use_reason(session, tenant_id, space)
    if reason_in_use:
        raise BusinessRuleError(reason_in_use)
    space.status = "disabled"
    space.disabled_reason = reason
    session.flush()
    audit.record(
        tenant_id=tenant_id,
        actor=actor,
        action="disable",
        entity="space",
        entity_id=space.id,
        changes={"status": "disabled", "reason": reason},
    )


def _in_use_reason(session: Session, tenant_id: uuid.UUID, space: Space) -> str | None:
    """Why a space is not free to take out of use: a registration runs on it or starts
    later, or it is held for the waitlist. None when it is free."""
    blocking = session.scalar(
        select(Allocation.id)
        .where(
            Allocation.tenant_id == tenant_id,
            Allocation.space_id == space.id,
            Allocation.voided_at.is_(None),
            or_(Allocation.end_date.is_(None), Allocation.end_date >= tenant_today()),
        )
        .order_by(Allocation.start_date)
        .limit(1)
    )
    if blocking is not None:
        return _held_reason(session, tenant_id, space.number, blocking)
    if _active_hold(session, tenant_id, SpaceHold.space_id == space.id) is not None:
        return (
            f"Chỗ {space.number} đang được giữ cho khách trong danh sách chờ. Duyệt hoặc chuyển "
            "lời mời cho người tiếp theo trước khi tạm ngưng chỗ."
        )
    return None


def enable_space(
    session: Session, tenant_id: uuid.UUID, space_id: uuid.UUID, actor: str
) -> SpaceRead:
    """Put a disabled space back in use; the reason it was disabled is cleared."""
    _enable(session, tenant_id, _locked_space(session, tenant_id, space_id), actor)
    session.commit()
    return get_space(session, tenant_id, space_id)


def _enable(session: Session, tenant_id: uuid.UUID, space: Space, actor: str) -> None:
    """`enable_space` on a locked space, without the commit."""
    if space.status == "active":
        raise BusinessRuleError(f"Chỗ {space.number} đang được sử dụng bình thường.")
    space.status = "active"
    space.disabled_reason = None
    session.flush()
    audit.record(
        tenant_id=tenant_id,
        actor=actor,
        action="enable",
        entity="space",
        entity_id=space.id,
        changes={"status": "active"},
    )
    offer_space_to_queue(session, tenant_id, space.id, tenant_today(), actor)


def _delete_space(session: Session, tenant_id: uuid.UUID, space: Space, actor: str) -> None:
    """Remove a space added by mistake (DC-70). Only a space that never had a registration
    (voided ones included) nor a hold: one with history is blocked instead, so the history
    keeps its space."""
    used = session.scalar(
        select(exists().where(Allocation.tenant_id == tenant_id, Allocation.space_id == space.id))
    ) or session.scalar(
        select(exists().where(SpaceHold.tenant_id == tenant_id, SpaceHold.space_id == space.id))
    )
    if used:
        raise BusinessRuleError(
            f"Chỗ {space.number} đã có đăng ký hoặc lời mời, nên không xoá được. "
            "Tạm ngưng chỗ thay vì xoá."
        )
    audit.record(
        tenant_id=tenant_id,
        actor=actor,
        action="delete",
        entity="space",
        entity_id=space.id,
        changes={"zone_id": space.zone_id, "number": space.number},
    )
    session.delete(space)
    session.flush()


def _bulk_spaces(
    session: Session,
    tenant_id: uuid.UUID,
    space_ids: list[uuid.UUID],
    action: Callable[[Space], None],
) -> SpaceBulkActionResult:
    """Apply `action` to each space in one transaction (DC-70). A space it refuses stays as
    it was and is listed with the reason; the others change. The rows are locked in id
    order, so two bulk actions never wait on each other in a circle."""
    spaces = session.scalars(
        select(Space)
        .where(Space.tenant_id == tenant_id, Space.id.in_(set(space_ids)))
        .order_by(Space.id)
        .with_for_update()
    ).all()
    if len(spaces) != len(set(space_ids)):
        raise NotFoundError("Không tìm thấy một số chỗ đậu.")
    done: list[str] = []
    refused: list[SpaceRefused] = []
    for space in sorted(spaces, key=lambda s: (len(s.number), s.number.lower())):
        try:
            # Checks come before any change, so a refused space is left untouched.
            action(space)
        except BusinessRuleError as exc:
            refused.append(SpaceRefused(number=space.number, reason=str(exc)))
        else:
            done.append(space.number)
    session.commit()
    return SpaceBulkActionResult(done=done, refused=refused)


def disable_spaces(
    session: Session, tenant_id: uuid.UUID, data: SpaceBulkDisable, actor: str
) -> SpaceBulkActionResult:
    """Block several spaces with one reason; each is checked as `disable_space` checks it."""
    return _bulk_spaces(
        session,
        tenant_id,
        data.space_ids,
        lambda space: _disable(session, tenant_id, space, data.reason, actor),
    )


def enable_spaces(
    session: Session, tenant_id: uuid.UUID, data: SpaceSelection, actor: str
) -> SpaceBulkActionResult:
    """Put several blocked spaces back in use; each is offered to the waitlist."""
    return _bulk_spaces(
        session, tenant_id, data.space_ids, lambda space: _enable(session, tenant_id, space, actor)
    )


def delete_spaces(
    session: Session, tenant_id: uuid.UUID, data: SpaceSelection, actor: str
) -> SpaceBulkActionResult:
    """Remove several spaces added by mistake; a space with history is refused."""
    return _bulk_spaces(
        session,
        tenant_id,
        data.space_ids,
        lambda space: _delete_space(session, tenant_id, space, actor),
    )


def get_usage_by_day(session: Session, tenant_id: uuid.UUID, on_date: date) -> UsageDay:
    """Who holds a space on one day, with spaces in use against capacity per vehicle type
    and the waitlist count now. Reads registrations only; never changes data."""
    vehicles = list_vehicles(session, tenant_id, on_date=on_date, to_date=on_date, limit=_ALL)
    capacity = dict(
        session.execute(
            select(Zone.vehicle_type, func.count(Space.id))
            .join(Space, and_(Space.tenant_id == Zone.tenant_id, Space.zone_id == Zone.id))
            .where(Zone.tenant_id == tenant_id, Zone.status == "active", Space.status == "active")
            .group_by(Zone.vehicle_type)
        ).all()
    )
    waiting = dict(
        session.execute(
            select(WaitlistEntry.vehicle_type, func.count())
            .where(
                WaitlistEntry.tenant_id == tenant_id,
                WaitlistEntry.status.in_(WAITLIST_ACTIVE),
            )
            .group_by(WaitlistEntry.vehicle_type)
        ).all()
    )
    return UsageDay(
        on_date=on_date,
        types=[
            TypeUsage(
                vehicle_type=vehicle_type,
                in_use=len({v.space_id for v in vehicles if v.vehicle_type == vehicle_type}),
                capacity=capacity.get(vehicle_type.value, 0),
                waiting=waiting.get(vehicle_type.value, 0),
            )
            for vehicle_type in VehicleType
        ],
        vehicles=vehicles,
    )


def _space_rows(session: Session, tenant_id: uuid.UUID, day: date, *conditions):
    """(space, zone, held on `day`, first day of a registration starting after `day`)."""
    held = (
        exists()
        .where(
            Allocation.tenant_id == Space.tenant_id,
            Allocation.space_id == Space.id,
            Allocation.voided_at.is_(None),
            Allocation.start_date <= day,
            or_(Allocation.end_date.is_(None), Allocation.end_date >= day),
        )
        .correlate(Space)
    )
    booked_from = (
        select(func.min(Allocation.start_date))
        .where(
            Allocation.tenant_id == Space.tenant_id,
            Allocation.space_id == Space.id,
            Allocation.voided_at.is_(None),
            Allocation.start_date > day,
        )
        .correlate(Space)
        .scalar_subquery()
    )
    return session.execute(
        select(Space, Zone, held.label("held"), booked_from.label("booked_from"))
        .join(Zone, and_(Zone.tenant_id == Space.tenant_id, Zone.id == Space.zone_id))
        .where(Space.tenant_id == tenant_id, *conditions)
        .order_by(func.lower(Zone.name), func.length(Space.number), func.lower(Space.number))
    ).all()


def _space_state(
    space: Space, zone: Zone, held: bool, booked_from: date | None, offered: bool = False
) -> str | None:
    """How a space counts on the day; None for an active space in an inactive zone."""
    if held:
        return "held"
    if space.status == "disabled":
        return "disabled"
    if booked_from is not None:
        return "booked"
    if offered:
        return "offered"
    return "free" if zone.status == "active" else None


def _spaces(session: Session, tenant_id: uuid.UUID, day: date, *conditions) -> list[SpaceRead]:
    rows = _space_rows(session, tenant_id, day, *conditions)
    offers = _active_holds_by_space(session, tenant_id)
    holders: dict[uuid.UUID, ParkedVehicle] = {}
    if any(held for _, _, held, _ in rows):
        holders = {
            v.space_id: v
            for v in list_vehicles(session, tenant_id, on_date=day, to_date=day, limit=_ALL)
        }
    # The registration a booked space starts with, so its card shows before the first day.
    upcoming: dict[uuid.UUID, ParkedVehicle] = {}
    if any(not held and booked_from for _, _, held, booked_from in rows):
        for v in list_vehicles(session, tenant_id, on_date=day + timedelta(days=1), limit=_ALL):
            if v.start_date > day and (
                v.space_id not in upcoming or v.start_date < upcoming[v.space_id].start_date
            ):
                upcoming[v.space_id] = v
    return [
        SpaceRead(
            id=space.id,
            zone_id=zone.id,
            zone_name=zone.name,
            vehicle_type=zone.vehicle_type,
            number=space.number,
            status=space.status,
            disabled_reason=space.disabled_reason,
            holder=_holder(holders.get(space.id)),
            booked_from=None if space.id in holders else booked_from,
            booked=None if space.id in holders else _holder(upcoming.get(space.id)),
            hold=offers.get(space.id),
        )
        for space, zone, _held, booked_from in rows
    ]


def _holder(vehicle: ParkedVehicle | None) -> SpaceHolder | None:
    if vehicle is None:
        return None
    return SpaceHolder(
        allocation_id=vehicle.allocation_id,
        member_id=vehicle.member_id,
        member_name=vehicle.member_name,
        company_id=vehicle.company_id,
        company_name=vehicle.company_name,
        vehicle_id=vehicle.vehicle_id,
        plate=vehicle.plate,
        start_date=vehicle.start_date,
        end_date=vehicle.end_date,
        card_code=vehicle.card_code,
        card_status=vehicle.card_status,
    )


def _space_matches(space: SpaceRead, search: str) -> bool:
    needle = search.lower()
    if needle in space.number.lower():
        return True
    holder = space.holder
    if holder is None:
        return False
    if needle in holder.company_name.lower() or needle in holder.member_name.lower():
        return True
    plate = directory.normalize_plate(search)
    return bool(plate) and plate in directory.normalize_plate(holder.plate)


def _locked_space(session: Session, tenant_id: uuid.UUID, space_id: uuid.UUID) -> Space:
    space = session.scalar(
        select(Space).where(Space.tenant_id == tenant_id, Space.id == space_id).with_for_update()
    )
    if space is None:
        raise NotFoundError("Không tìm thấy chỗ đậu.")
    return space


def _held_reason(
    session: Session, tenant_id: uuid.UUID, number: str, allocation_id: uuid.UUID
) -> str:
    """Why a space cannot be disabled: whose registration, from and to when."""
    held = list_vehicles(session, tenant_id, on_date=date.min, allocation_id=allocation_id)[0]
    until = f" đến {held.end_date:%d/%m/%Y}" if held.end_date else ""
    return (
        f"Chỗ {number} đang có đăng ký của {held.company_name} (xe {held.plate}) từ "
        f"{held.start_date:%d/%m/%Y}{until}. Kết thúc hoặc chuyển đăng ký này trước khi "
        "tạm ngưng chỗ."
    )


def has_active_allocation(
    session: Session, tenant_id: uuid.UUID, vehicle_id: uuid.UUID, today: date | None = None
) -> bool:
    """True while the vehicle holds a space today or from a later start; false once its
    allocations have ended or were voided."""
    return session.scalar(
        select(
            exists().where(
                Allocation.tenant_id == tenant_id,
                Allocation.vehicle_id == vehicle_id,
                Allocation.voided_at.is_(None),
                or_(
                    Allocation.end_date.is_(None), Allocation.end_date >= (today or tenant_today())
                ),
            )
        )
    )


def create_allocation(
    session: Session,
    tenant_id: uuid.UUID,
    data: AllocationCreate,
    actor: str,
    *,
    commit: bool = True,
    card_issued_on: date | None = None,
) -> ParkedVehicle:
    """Allocate a space to a vehicle (staff approval, US-07), optionally issuing a card.

    Refused with a clear reason when the vehicle, its owner or company is inactive, the
    vehicle type does not match the zone, the space or zone is not active, or the space or
    vehicle already has an allocation in the date range. The database constraints refuse
    the same overlap if two approvals race. `commit=False` leaves the transaction to the
    caller (approval from a service request, which records its own audit entry).
    `card_issued_on` dates a card given with `card_code` (default today): the #79 import
    loads cards the building issued before, and the chip warranty counts from that day.
    """
    vehicle = directory.get_vehicles(session, tenant_id, [data.vehicle_id]).get(data.vehicle_id)
    if vehicle is None:
        raise NotFoundError("Không tìm thấy xe.")
    member = directory.get_members(session, tenant_id, [vehicle.member_id])[vehicle.member_id]
    company = directory.get_companies(session, tenant_id, [member.company_id])[member.company_id]
    if vehicle.deactivated_at or member.deactivated_at or company.deactivated_at:
        raise BusinessRuleError("Xe, chủ xe hoặc công ty đã ngưng dùng.")
    space_id = data.space_id or _first_free_space(
        session,
        tenant_id,
        vehicle.vehicle_type,
        data.start_date,
        data.zone_id,
        data.source_request_id,
    )

    row = session.execute(
        select(Space, Zone)
        .join(Zone, and_(Zone.tenant_id == Space.tenant_id, Zone.id == Space.zone_id))
        .where(Space.tenant_id == tenant_id, Space.id == space_id)
        .with_for_update(of=Space)
    ).first()
    if row is None:
        raise NotFoundError("Không tìm thấy chỗ đậu.")
    space, zone = row
    if zone.vehicle_type != vehicle.vehicle_type:
        raise BusinessRuleError(
            f"Chỗ {space.number} dành cho {_TYPE_NAMES[zone.vehicle_type]}, "
            f"nhưng xe là {_TYPE_NAMES[vehicle.vehicle_type]}."
        )
    if space.status != "active" or zone.status != "active":
        raise BusinessRuleError(f"Chỗ {space.number} đang tạm ngưng sử dụng.")
    hold = _active_hold(session, tenant_id, SpaceHold.space_id == space.id, lock=True)
    if hold is not None and not _hold_for_request(session, tenant_id, hold, data.source_request_id):
        raise BusinessRuleError(_held_for_queue(space.number, hold))
    if _overlaps(
        session, tenant_id, Allocation.space_id == space.id, data.start_date, data.end_date
    ):
        raise ConflictError(
            f"Chỗ {space.number} không còn trống trong khoảng ngày này."
            + _next_free_hint(session, tenant_id, zone.vehicle_type, data.start_date, space.id)
        )
    if _overlaps(
        session, tenant_id, Allocation.vehicle_id == vehicle.id, data.start_date, data.end_date
    ) or _vehicle_busy(session, tenant_id, vehicle.id, data.start_date, data.end_date):
        # The history also covers vehicles changed out of an allocation (US-10).
        raise ConflictError("Xe này đã có chỗ đậu trong khoảng ngày này.")
    _check_space_limit(
        session,
        tenant_id,
        company,
        zone.vehicle_type,
        data.start_date,
        data.end_date,
        ignore_request_id=data.source_request_id,
    )
    earliest = earliest_start_date(tenant_today())
    if data.start_date < earliest and not data.confirm_short_notice:
        raise ConfirmationRequiredError(
            "Thẻ xe cần đăng ký trước 1 ngày, nên ngày bắt đầu sớm nhất là "
            f"{earliest:%d/%m/%Y}. Xác nhận nếu vẫn muốn duyệt với ngày "
            f"{data.start_date:%d/%m/%Y}."
        )

    zone_type = zone.vehicle_type
    now = datetime.now(UTC)
    allocation = Allocation(
        tenant_id=tenant_id,
        space_id=space.id,
        member_id=member.id,
        vehicle_id=vehicle.id,
        company_id=member.company_id,
        start_date=data.start_date,
        end_date=data.end_date,
        source_request_id=data.source_request_id,
        approved_by=actor,
        approved_at=now,
        created_by=actor,
    )
    session.add(allocation)
    try:
        _flush_or_conflict(session)
        # The first row of the vehicle history (#28: written at creation).
        session.add(_period(allocation, vehicle.id, data.start_date, data.end_date, actor))
        _flush_or_conflict(session)
    except ConflictError as exc:
        # Another approval took the space between the check above and this insert.
        hint = _next_free_hint(session, tenant_id, zone_type, data.start_date)
        raise ConflictError(f"{exc}{hint}") from exc
    if data.issue_card and data.card_code:
        issue_card_code(
            session, tenant_id, allocation, data.card_code, actor, issued_on=card_issued_on
        )
    elif data.issue_card:
        take_card_from_stock(session, tenant_id, allocation, actor, card_id=data.card_id)
    if hold is not None:
        _convert_hold(session, tenant_id, hold, allocation.id, actor)
    audit.record(
        tenant_id=tenant_id,
        actor=actor,
        action="create",
        entity="allocation",
        entity_id=allocation.id,
        changes={
            "space_id": space.id,
            "vehicle_id": vehicle.id,
            "start_date": data.start_date,
            "end_date": data.end_date,
            **({"source_request_id": data.source_request_id} if data.source_request_id else {}),
        },
    )
    if commit:
        session.commit()
    else:
        session.flush()
    return _view(session, tenant_id, allocation.id)


def _first_free_space(
    session: Session,
    tenant_id: uuid.UUID,
    vehicle_type: str,
    start_date: date,
    zone_id: uuid.UUID | None,
    request_id: uuid.UUID | None,
) -> uuid.UUID:
    """DC-70: the space an allocation takes when staff do not pick one: the first free space
    of the vehicle's type by `check_availability` (zone name, then number), within `zone_id`
    when given. The caller locks it and checks it again, as for a space staff picked."""
    if zone_id is not None:
        zone = session.scalar(
            select(Zone).where(
                Zone.tenant_id == tenant_id, Zone.id == zone_id, Zone.status == "active"
            )
        )
        if zone is None:
            raise NotFoundError("Không tìm thấy khu vực.")
        if zone.vehicle_type != vehicle_type:
            raise BusinessRuleError(
                f"Khu {zone.name} dành cho {_TYPE_NAMES[zone.vehicle_type]}, "
                f"nhưng xe là {_TYPE_NAMES[vehicle_type]}."
            )
    found = check_availability(
        session,
        tenant_id,
        VehicleType(vehicle_type),
        start_date,
        limit=10_000,
        for_request_id=request_id,
    )
    for candidate in found.candidates:
        if zone_id is None or candidate.zone_id == zone_id:
            return candidate.space_id
    where = f" trong khu {zone.name}" if zone_id is not None else ""
    raise ConflictError(
        f"Không còn chỗ trống cho {_TYPE_NAMES[vehicle_type]}{where} từ ngày {start_date:%d/%m/%Y}."
    )


def list_request_allocations(
    session: Session, tenant_id: uuid.UUID, request_id: uuid.UUID
) -> list[ParkedVehicle]:
    """Allocations approved from one service request (US-07), voided ones left out, each
    with the time it was approved."""
    rows = session.execute(
        select(Allocation.id, Allocation.created_at)
        .where(
            Allocation.tenant_id == tenant_id,
            Allocation.source_request_id == request_id,
            Allocation.voided_at.is_(None),
        )
        .order_by(Allocation.created_at)
    ).all()
    return [
        _view(session, tenant_id, allocation_id).model_copy(update={"approved_at": created_at})
        for allocation_id, created_at in rows
    ]


def update_allocation(
    session: Session,
    tenant_id: uuid.UUID,
    allocation_id: uuid.UUID,
    data: AllocationUpdate,
    actor: str,
) -> ParkedVehicle:
    """Correct a wrong allocation: its dates, vehicle (owner and company follow it), space or
    card code. Ending it normally goes through `end_allocation`.

    Every change is checked as approval checks it (`create_allocation`): the space must fit
    the vehicle type, be active and free for the dates, the vehicle must be active and not
    parked elsewhere, and the company must stay within its lease limit.
    """
    allocation = _open_allocation(session, tenant_id, allocation_id)
    fields = data.model_dump(exclude_unset=True)
    card_code = fields.pop("card_code", None) if "card_code" in fields else ...
    zone_id = fields.pop("zone_id", None)
    if zone_id is not None:
        if "space_id" in fields:
            raise BusinessRuleError("Chọn một chỗ hoặc một khu, không cả hai.")
        current_zone_id, zone_type = session.execute(
            select(Space.zone_id, Zone.vehicle_type)
            .join(Zone, and_(Zone.tenant_id == Space.tenant_id, Zone.id == Space.zone_id))
            .where(Space.tenant_id == tenant_id, Space.id == allocation.space_id)
        ).one()
        if zone_id != current_zone_id:
            fields["space_id"] = _first_free_space(
                session,
                tenant_id,
                zone_type,
                fields.get("start_date") or allocation.start_date,
                zone_id,
                None,
            )
    if fields.get("start_date", allocation.start_date) is None:
        raise BusinessRuleError("Ngày bắt đầu không được để trống.")
    for name in ("vehicle_id", "space_id"):
        if name in fields and fields[name] is None:
            raise BusinessRuleError("Chọn xe và chỗ đậu cho đăng ký.")
    changes = {k: v for k, v in fields.items() if getattr(allocation, k) != v}
    start = changes.get("start_date", allocation.start_date)
    end = changes["end_date"] if "end_date" in changes else allocation.end_date
    if end is not None and end < start:
        raise BusinessRuleError("Ngày kết thúc phải từ ngày bắt đầu trở đi.")
    vehicle_id = changes.get("vehicle_id", allocation.vehicle_id)
    space_id = changes.get("space_id", allocation.space_id)

    periods = _periods(session, tenant_id, allocation.id, lock=True)
    company_id = allocation.company_id
    member_id = allocation.member_id
    if "vehicle_id" in changes:
        if len(periods) > 1:
            raise BusinessRuleError(
                "Đăng ký này đã đổi xe từ một ngày (lịch sử xe), nên không sửa xe trực tiếp "
                "được. Dùng Đổi xe."
            )
        vehicle = directory.get_vehicles(session, tenant_id, [vehicle_id]).get(vehicle_id)
        if vehicle is None:
            raise NotFoundError("Không tìm thấy xe.")
        member = directory.get_members(session, tenant_id, [vehicle.member_id])[vehicle.member_id]
        owner_company = directory.get_companies(session, tenant_id, [member.company_id])[
            member.company_id
        ]
        if vehicle.deactivated_at or member.deactivated_at or owner_company.deactivated_at:
            raise BusinessRuleError("Xe, chủ xe hoặc công ty đã ngưng dùng.")
        member_id, company_id = member.id, member.company_id
        vehicle_type = vehicle.vehicle_type
    else:
        vehicle_type = None

    # The space is locked as `create_allocation` locks it, so disabling it (US-21) waits.
    space, zone = session.execute(
        select(Space, Zone)
        .join(Zone, and_(Zone.tenant_id == Space.tenant_id, Zone.id == Space.zone_id))
        .where(Space.tenant_id == tenant_id, Space.id == space_id)
        .with_for_update(of=Space)
    ).first() or (None, None)
    if space is None:
        raise NotFoundError("Không tìm thấy chỗ đậu.")
    if vehicle_type is not None and zone.vehicle_type != vehicle_type:
        raise BusinessRuleError(
            f"Chỗ {space.number} dành cho {_TYPE_NAMES[zone.vehicle_type]}, "
            f"nhưng xe là {_TYPE_NAMES[vehicle_type]}."
        )
    moved = "space_id" in changes
    if moved and zone.vehicle_type != _zone_type_of(session, tenant_id, allocation.space_id):
        raise BusinessRuleError(
            f"Chỗ {space.number} dành cho {_TYPE_NAMES[zone.vehicle_type]}; chỉ chuyển sang "
            "chỗ cùng loại xe."
        )
    new_company = company_id != allocation.company_id

    # Check before changing the row, so the reason is clear (the constraints also refuse it).
    others = Allocation.id != allocation.id
    if _overlaps(session, tenant_id, and_(others, Allocation.space_id == space_id), start, end):
        raise ConflictError(
            f"Chỗ {space.number} đã có đăng ký khác trong khoảng ngày này."
            if moved
            else "Chỗ này đã có đăng ký khác trong khoảng ngày mới."
        )
    if _overlaps(
        session, tenant_id, and_(others, Allocation.vehicle_id == vehicle_id), start, end
    ) or (
        "vehicle_id" in changes
        and _vehicle_busy(session, tenant_id, vehicle_id, start, end, ignore=allocation.id)
    ):
        raise ConflictError("Xe này đã có chỗ khác trong khoảng ngày này.")
    if moved or _widens(allocation, start, end):
        if space.status != "active" or zone.status != "active":
            raise BusinessRuleError(f"Chỗ {space.number} đang tạm ngưng sử dụng.")
        hold = _active_hold(session, tenant_id, SpaceHold.space_id == space_id)
        if hold is not None and (end is None or end >= hold.held_from):
            raise BusinessRuleError(
                f"Chỗ {space.number} đang được giữ cho khách trong danh sách chờ từ "
                f"{hold.held_from:%d/%m/%Y}."
            )
    if new_company or _widens(allocation, start, end):
        company = directory.get_companies(session, tenant_id, [company_id])[company_id]
        _check_space_limit(
            session, tenant_id, company, zone.vehicle_type, start, end, ignore=allocation.id
        )

    _fit_periods(session, tenant_id, allocation, periods, start, end)
    if "vehicle_id" in changes:
        # One history row (checked above): it now names the corrected vehicle.
        periods[0].vehicle_id = vehicle_id
        if member_id != allocation.member_id:
            changes["member_id"] = member_id
        if new_company:
            changes["company_id"] = company_id
    for name, value in changes.items():
        setattr(allocation, name, value)
    _flush_or_conflict(session)
    if "vehicle_id" in changes:
        # The registration's cards follow it to the corrected vehicle.
        for card in session.scalars(
            select(Card)
            .where(
                Card.tenant_id == tenant_id,
                Card.allocation_id == allocation.id,
                Card.status.in_(("active", "locked")),
            )
            .with_for_update()
        ):
            card.vehicle_id = vehicle_id
            _record_card_event(
                session, card, card.status, "move_vehicle", "Sửa đăng ký (xe nhập nhầm)", actor
            )
        _flush_or_conflict(session)
    if card_code is not ...:
        new_code = _correct_card(session, tenant_id, allocation, card_code or "", actor)
        if new_code is not ...:
            changes["card_code"] = new_code
    if changes:
        audit.record(
            tenant_id=tenant_id,
            actor=actor,
            action="update",
            entity="allocation",
            entity_id=allocation.id,
            changes=changes,
        )
    session.commit()
    return _view(session, tenant_id, allocation.id)


def _zone_type_of(session: Session, tenant_id: uuid.UUID, space_id: uuid.UUID) -> str:
    return session.scalar(
        select(Zone.vehicle_type)
        .join(Space, and_(Space.tenant_id == Zone.tenant_id, Space.zone_id == Zone.id))
        .where(Space.tenant_id == tenant_id, Space.id == space_id)
    )


def _correct_card(
    session: Session, tenant_id: uuid.UUID, allocation: Allocation, code: str, actor: str
):
    """Correct the card code of an allocation (a code typed wrongly, not a lost card: that
    is `replace_card`, with its fee). The wrong active card goes back to stock and `code` is
    issued (from stock, or added). An empty code only takes the card back. Returns the new
    code (None when taken back), or `...` when nothing changed. Flushes, never commits."""
    code = code.strip().upper()
    current = _current_card(session, tenant_id, allocation)
    if current is not None and current.code == code:
        return ...
    if current is None and not code:
        return ...
    if current is not None:
        if current.status != "active":
            raise BusinessRuleError(
                f"Thẻ {current.code} đang {_STATUS_NAMES[current.status]}, nên không sửa mã "
                "ở đây. Xử lý thẻ trên trang Thẻ xe."
            )
        card = session.scalar(
            select(Card).where(Card.tenant_id == tenant_id, Card.id == current.id).with_for_update()
        )
        # A correction, not a status change staff make on the Cards page.
        _change_card(
            session,
            card,
            "in_stock",
            actor,
            "Sửa đăng ký (mã thẻ nhập nhầm)",
            "return_to_stock",
            check=False,
        )
        session.flush()
    if not code:
        return None
    if allocation.ended_processed_at is not None:
        raise BusinessRuleError("Đăng ký này đã kết thúc, nên không cấp thẻ mới.")
    return issue_card_code(session, tenant_id, allocation, code, actor).code


def end_allocation(
    session: Session,
    tenant_id: uuid.UUID,
    allocation_id: uuid.UUID,
    data: AllocationEnd,
    actor: str,
) -> ParkedVehicle:
    """End a tenancy on `end_date` (inclusive).

    When the end date has already passed, the "allocation ended" handling runs now and
    only once: the card is locked and keeps its last vehicle. Otherwise the daily job
    (US-12) will run it the day after the end date.
    """
    allocation = _open_allocation(session, tenant_id, allocation_id)
    _end_on(session, tenant_id, allocation, data.end_date, data.end_reason, actor)
    audit.record(
        tenant_id=tenant_id,
        actor=actor,
        action="end",
        entity="allocation",
        entity_id=allocation.id,
        changes={"end_date": data.end_date, "end_reason": data.end_reason},
    )
    session.commit()
    return _view(session, tenant_id, allocation.id)


def _end_on(
    session: Session,
    tenant_id: uuid.UUID,
    allocation: Allocation,
    end_date: date,
    end_reason: str,
    actor: str,
) -> None:
    """Set the last day of use; shared by a plain end and a cancel (US-12). The caller
    writes the audit row and commits."""
    if allocation.ended_processed_at is not None:
        raise BusinessRuleError("Đăng ký này đã kết thúc.")
    if end_date < allocation.start_date:
        raise BusinessRuleError("Ngày kết thúc phải từ ngày bắt đầu trở đi.")
    periods = _periods(session, tenant_id, allocation.id, lock=True)
    _fit_periods(session, tenant_id, allocation, periods, allocation.start_date, end_date)
    allocation.end_date = end_date
    allocation.end_reason = end_reason
    if end_date < tenant_today():
        _process_ended(session, tenant_id, allocation, actor)
    _flush_or_conflict(session)


# ---------------------------------------------------------------------------
# Cancel a space (US-12, #53)
# ---------------------------------------------------------------------------
# Workflow:
# 1. Staff open the cancel request and pick the allocation and the last day of use; the
#    preview shows the final month's basis, the day the card is locked and the confirmation.
# 2. `cancel_allocation` checks the allocation belongs to the request's company and that a
#    past last day has a staff reason, then ends it (`end_reason='cancelled'`). The card
#    keeps working through the last day of use.
# 3. The daily pass (`process_ended_allocations`, `daily.py`, US-09) locks the card the day
#    after the last day and offers the space to the queue. A past last day is handled at
#    once by `_end_on`.
# 4. The confirmation reply is built here in both languages; staff check and send it.
# Decisions: docs/decisions/DC-53-us-12-cancel-space.md.


def _check_cancel(
    session: Session,
    tenant_id: uuid.UUID,
    allocation_id: uuid.UUID,
    end_date: date,
    company_id: uuid.UUID | None,
) -> Allocation:
    allocation = _open_allocation(session, tenant_id, allocation_id)
    if company_id is not None and allocation.company_id != company_id:
        raise BusinessRuleError(
            "This allocation belongs to another company. Check the request before cancelling."
        )
    if allocation.ended_processed_at is not None:
        raise BusinessRuleError("This allocation has already ended.")
    if end_date < allocation.start_date:
        raise BusinessRuleError("The last day of use cannot be before the start date.")
    return allocation


def preview_cancel(
    session: Session,
    tenant_id: uuid.UUID,
    allocation_id: uuid.UUID,
    end_date: date,
    company_id: uuid.UUID | None = None,
) -> CancelPreview:
    """What approving the cancel would do; nothing is saved."""
    allocation = _check_cancel(session, tenant_id, allocation_id, end_date, company_id)
    view = _view(session, tenant_id, allocation.id)
    # The confirmation as approving would write it: the same allocation with the new last day.
    ended = view.model_copy(update={"end_date": end_date, "last_month": last_month_basis(end_date)})
    drafts = _cancel_drafts(session, tenant_id, allocation, ended)
    session.rollback()  # Release the row lock taken by the check.
    return CancelPreview(
        allocation=view,
        end_date=end_date,
        last_month=last_month_basis(end_date),
        card_locked_from=end_date + timedelta(days=1),
        reason_required=end_date < tenant_today(),
        drafts=drafts,
    )


def cancel_allocation(
    session: Session,
    tenant_id: uuid.UUID,
    allocation_id: uuid.UUID,
    data: AllocationCancel,
    actor: str,
) -> CancelRead:
    """End the allocation on the customer's last day of use and draft the confirmation."""
    allocation = _check_cancel(session, tenant_id, allocation_id, data.end_date, data.company_id)
    if data.end_date < tenant_today() and not data.reason:
        raise BusinessRuleError("The last day of use has passed. Give a reason to cancel.")
    _end_on(session, tenant_id, allocation, data.end_date, "cancelled", actor)
    audit.record(
        tenant_id=tenant_id,
        actor=actor,
        action="cancel",
        entity="allocation",
        entity_id=allocation.id,
        changes={"end_date": data.end_date, "reason": data.reason},
    )
    session.commit()
    view = _view(session, tenant_id, allocation.id)
    return CancelRead(
        allocation=view,
        card_locked_from=data.end_date + timedelta(days=1),
        drafts=_cancel_drafts(session, tenant_id, allocation, view),
    )


def _cancel_drafts(
    session: Session, tenant_id: uuid.UUID, allocation: Allocation, view: ParkedVehicle
) -> list[ConfirmationDraft]:
    """The cancel confirmation in both languages, the owner's (else the company's) first."""
    member = directory.get_members(session, tenant_id, [allocation.member_id])[allocation.member_id]
    company = directory.get_companies(session, tenant_id, [allocation.company_id])[
        allocation.company_id
    ]
    language: Language = next(
        (lang for lang in (member.language, company.language) if lang in ("vi", "en")), "vi"
    )
    other: Language = "en" if language == "vi" else "vi"
    return [cancel_draft(view, member.full_name, lang) for lang in (language, other)]


def cancel_draft(view: ParkedVehicle, member_name: str, language: Language) -> ConfirmationDraft:
    """The cancel confirmation, built from the saved allocation; the AI sets no date or fee.
    `member_name` is the vehicle's owner, named in the text; the greeting is the generic one,
    which Channels makes the sender's name when it sends (the sender may not be the owner)."""
    last = view.end_date
    assert last is not None  # A cancelled allocation always has its last day.
    locked = last + timedelta(days=1)
    card_en = f"card {view.card_code}" if view.card_code else "your parking card"
    card_vi = f"thẻ {view.card_code}" if view.card_code else "thẻ xe"
    if language == "vi":
        month = "nửa tháng" if view.last_month == "half" else "trọn tháng"
        body = (
            f"{GENERIC_GREETING['vi']}\n\n"
            f"Ban quản lý đã hủy chỗ đậu {view.space_number} ({view.zone_name}) của xe "
            f"{view.plate} (chủ xe: {member_name}). Ngày sử dụng cuối cùng là "
            f"{last:%d/%m/%Y}; {card_vi} dùng được đến "
            f"hết ngày này và bị khóa từ ngày {locked:%d/%m/%Y}.\n\n"
            f"Phí tháng cuối được tính {month}. Vui lòng trả thẻ tại quầy quản lý.\n\n"
            "Trân trọng,\nBan quản lý BeBee"
        )
        return ConfirmationDraft(
            language="vi", subject=f"Xác nhận hủy chỗ {view.space_number}", body=body
        )
    month = "half a month" if view.last_month == "half" else "a full month"
    body = (
        f"{GENERIC_GREETING['en']}\n\n"
        f"We have cancelled parking space {view.space_number} ({view.zone_name}) for vehicle "
        f"{view.plate} (owner: {member_name}). The last day of use is {last.day} "
        f"{_MONTHS_EN[last.month - 1]} {last.year}; {card_en} works until the end of that "
        "day and is locked from "
        f"{locked.day} {_MONTHS_EN[locked.month - 1]} {locked.year}.\n\n"
        f"The final month is charged as {month}. Please return the card to the management "
        "desk.\n\nBest regards,\nBeBee Building Management"
    )
    return ConfirmationDraft(
        language="en", subject=f"Cancellation confirmed for space {view.space_number}", body=body
    )


def void_allocation(
    session: Session, tenant_id: uuid.UUID, allocation_id: uuid.UUID, reason: str, actor: str
) -> None:
    """Undo a wrong approval without deleting it. A voided allocation counts nowhere; its
    active or locked card goes back to stock."""
    allocation = _open_allocation(session, tenant_id, allocation_id)
    allocation.voided_at = datetime.now(UTC)
    allocation.voided_reason = reason
    # Its vehicle history counts nowhere either, so the plates are free again.
    for period in _periods(session, tenant_id, allocation.id, lock=True):
        period.voided_at = allocation.voided_at
    for card in session.scalars(
        select(Card)
        .where(
            Card.tenant_id == tenant_id,
            Card.allocation_id == allocation.id,
            Card.status.in_(("active", "locked")),
        )
        .with_for_update()
    ):
        # A correction, so the fixed transition table (active cannot go to stock) is skipped.
        _change_card(
            session, card, "in_stock", actor, "Registration voided", "return_to_stock", check=False
        )
    session.flush()
    audit.record(
        tenant_id=tenant_id,
        actor=actor,
        action="void",
        entity="allocation",
        entity_id=allocation.id,
        changes={"voided_reason": reason},
    )
    offer_space_to_queue(session, tenant_id, allocation.space_id, tenant_today(), actor)
    session.commit()


def count_cards_in_stock(session: Session, tenant_id: uuid.UUID) -> int:
    return session.scalar(
        select(func.count()).where(Card.tenant_id == tenant_id, Card.status == "in_stock")
    )


def card_stock(session: Session, tenant_id: uuid.UUID) -> CardStock:
    """Cards in stock and the one an approval takes when staff pick none (lowest number)."""
    next_code = session.scalar(
        select(Card.code)
        .where(Card.tenant_id == tenant_id, Card.status == "in_stock")
        .order_by(func.length(Card.code), Card.code)
        .limit(1)
    )
    return CardStock(in_stock=count_cards_in_stock(session, tenant_id), next_code=next_code)


def next_card_codes(session: Session, tenant_id: uuid.UUID, count: int) -> list[str]:
    """The `count` lowest codes in stock, in the order `card_stock` suggests them: one per
    vehicle when a request approves several at once. Reads only."""
    return list(
        session.scalars(
            select(Card.code)
            .where(Card.tenant_id == tenant_id, Card.status == "in_stock")
            .order_by(func.length(Card.code), Card.code)
            .limit(count)
        )
    )


def _next_free_hint(
    session: Session,
    tenant_id: uuid.UUID,
    vehicle_type: str,
    start_date: date,
    skip_space_id: uuid.UUID | None = None,
) -> str:
    """ " Chỗ trống tiếp theo: ..." for a refused approval, so staff can pick another."""
    found = check_availability(session, tenant_id, VehicleType(vehicle_type), start_date, limit=2)
    other = next((c for c in found.candidates if c.space_id != skip_space_id), None)
    if other is None:
        return f" Không còn chỗ trống cho {_TYPE_NAMES[vehicle_type]} từ ngày này."
    return f" Chỗ trống tiếp theo: {other.number} ({other.zone_name})."


_TYPE_NAMES = {"car": "ô tô", "scooter": "xe máy"}


def company_space_use(
    session: Session,
    tenant_id: uuid.UUID,
    company_id: uuid.UUID,
    vehicle_type: VehicleType | str,
    start: date,
    end: date | None = None,
    *,
    ignore_request_id: uuid.UUID | None = None,
) -> SpaceUse | None:
    """How many spaces of this type the company's lease allows and the most it holds on any
    day from `start` (to `end`), counted as approval counts them. None: no limit set. Reads
    only, for the free-space check and the approval screen; approval checks again. Spaces
    held for the company's requests (US-24) count too, except those of `ignore_request_id`
    (the request being approved: its hold becomes the allocation)."""
    return _space_use(
        session,
        tenant_id,
        company_id,
        str(vehicle_type),
        start,
        end,
        ignore_request_id=ignore_request_id,
    )


def _space_use(
    session: Session,
    tenant_id: uuid.UUID,
    company_id: uuid.UUID,
    vehicle_type: str,
    start: date,
    end: date | None,
    *,
    ignore: uuid.UUID | None = None,
    ignore_request_id: uuid.UUID | None = None,
    lock: bool = False,
) -> SpaceUse | None:
    """What counts is the most spaces of this type the company holds on any one day of the
    new period, from its allocations that are not voided. A space that ends before another
    starts therefore never counts together with it. That number only rises on a day an
    allocation starts, so it is enough to count on the new start date and on each later
    start date. Each allocation counts against the company stored on it, the one it is
    billed to, even if its member has moved since. A space held for one of the company's
    requests (US-24) counts from its first day, open-ended, until the hold ends."""
    limit = directory.get_space_limit(
        session, tenant_id, company_id, VehicleType(vehicle_type), lock=lock
    )
    if limit is None:
        return None
    used, busiest = _most_held(
        session,
        tenant_id,
        company_id,
        vehicle_type,
        start,
        end,
        ignore=ignore,
        ignore_request_id=ignore_request_id,
    )
    return SpaceUse(limit=limit, used=used, day=busiest)


def company_spaces_held(
    session: Session, tenant_id: uuid.UUID, company_id: uuid.UUID, start: date | None = None
) -> CompanySpacesHeld:
    """The most spaces of each type the company holds on any day from `start` (default
    today), counted as the lease-limit check counts them, whether or not it has a limit
    (#73: the company form warns when a new limit is below this). Reads only."""
    if directory.get_company(session, tenant_id, company_id) is None:
        raise NotFoundError("Không tìm thấy công ty.")
    start = start or tenant_today()
    car, _ = _most_held(session, tenant_id, company_id, VehicleType.CAR.value, start, None)
    scooter, _ = _most_held(session, tenant_id, company_id, VehicleType.SCOOTER.value, start, None)
    return CompanySpacesHeld(start=start, car=car, scooter=scooter)


def _most_held(
    session: Session,
    tenant_id: uuid.UUID,
    company_id: uuid.UUID,
    vehicle_type: str,
    start: date,
    end: date | None,
    *,
    ignore: uuid.UUID | None = None,
    ignore_request_id: uuid.UUID | None = None,
) -> tuple[int, date]:
    """The most spaces of this type the company holds on one day from `start` (to `end`),
    and that day; see `_space_use` for how they are counted."""
    held = (
        select(Allocation.start_date, Allocation.end_date)
        .select_from(Allocation)
        .join(Space, and_(Space.tenant_id == Allocation.tenant_id, Space.id == Allocation.space_id))
        .join(Zone, and_(Zone.tenant_id == Space.tenant_id, Zone.id == Space.zone_id))
        .where(
            Allocation.tenant_id == tenant_id,
            Allocation.company_id == company_id,
            Allocation.voided_at.is_(None),
            Zone.vehicle_type == vehicle_type,
            or_(Allocation.end_date.is_(None), Allocation.end_date >= start),
            *([Allocation.start_date <= end] if end is not None else []),
            *([Allocation.id != ignore] if ignore is not None else []),
        )
    )
    periods = session.execute(held).all()
    held_for_requests = (
        select(SpaceHold.held_from)
        .select_from(SpaceHold)
        .join(Space, and_(Space.tenant_id == SpaceHold.tenant_id, Space.id == SpaceHold.space_id))
        .join(Zone, and_(Zone.tenant_id == Space.tenant_id, Zone.id == Space.zone_id))
        .where(
            SpaceHold.tenant_id == tenant_id,
            SpaceHold.company_id == company_id,
            SpaceHold.request_id.is_not(None),
            SpaceHold.status.in_(HOLD_ACTIVE),
            Zone.vehicle_type == vehicle_type,
            *([SpaceHold.held_from <= end] if end is not None else []),
            *([SpaceHold.request_id != ignore_request_id] if ignore_request_id is not None else []),
        )
    )
    periods = [
        *periods,
        *((max(held_from, start), None) for held_from in session.scalars(held_for_requests)),
    ]
    used, busiest = 0, start
    for day in sorted({start, *(s for s, _ in periods if s > start)}):
        count = sum(1 for s, e in periods if s <= day and (e is None or e >= day))
        if count > used:
            used, busiest = count, day
    return used, busiest


def _check_space_limit(
    session: Session,
    tenant_id: uuid.UUID,
    company: CompanyRead,
    vehicle_type: str,
    start: date,
    end: date | None,
    *,
    ignore: uuid.UUID | None = None,
    ignore_request_id: uuid.UUID | None = None,
) -> None:
    """Refuse a space that would take the company past its lease limit for this vehicle type.

    BeBee (24 Nov 2026): the limit blocks, with no override, and spaces starting later count
    (`_space_use`). Directory locks the company row, so two approvals for one company are
    counted one after the other.
    """
    use = _space_use(
        session,
        tenant_id,
        company.id,
        vehicle_type,
        start,
        end,
        ignore=ignore,
        ignore_request_id=ignore_request_id,
        lock=True,
    )
    if use is not None and use.used >= use.limit:
        raise BusinessRuleError(
            f"{company.name} đã dùng {use.used}/{use.limit} chỗ {_TYPE_NAMES[vehicle_type]} "
            f"theo hợp đồng vào ngày {use.day:%d/%m/%Y}, nên không thể duyệt thêm."
        )


def _widens(allocation: Allocation, start: date, end: date | None) -> bool:
    """Whether new dates cover a day the allocation did not cover before."""
    if start < allocation.start_date:
        return True
    if allocation.end_date is None:
        return False
    return end is None or end > allocation.end_date


def _overlaps(session, tenant_id, condition, start: date, end: date | None) -> bool:
    return session.scalar(
        select(
            exists().where(
                Allocation.tenant_id == tenant_id,
                condition,
                Allocation.voided_at.is_(None),
                or_(Allocation.end_date.is_(None), Allocation.end_date >= start),
                *([Allocation.start_date <= end] if end is not None else []),
            )
        )
    )


def _period(
    allocation: Allocation, vehicle_id: uuid.UUID, valid_from: date, valid_to: date | None, actor
) -> AllocationVehicle:
    return AllocationVehicle(
        tenant_id=allocation.tenant_id,
        allocation_id=allocation.id,
        vehicle_id=vehicle_id,
        valid_from=valid_from,
        valid_to=valid_to,
        changed_by=actor,
        created_by=actor,
    )


def _periods(
    session: Session, tenant_id: uuid.UUID, allocation_id: uuid.UUID, *, lock: bool = False
) -> list[AllocationVehicle]:
    """The allocation's vehicle history, oldest first; voided rows are left out."""
    query = (
        select(AllocationVehicle)
        .where(
            AllocationVehicle.tenant_id == tenant_id,
            AllocationVehicle.allocation_id == allocation_id,
            AllocationVehicle.voided_at.is_(None),
        )
        .order_by(AllocationVehicle.valid_from)
    )
    if lock:
        query = query.with_for_update()
    return list(session.scalars(query))


def _vehicle_busy(
    session: Session,
    tenant_id: uuid.UUID,
    vehicle_id: uuid.UUID,
    start: date,
    end: date | None,
    *,
    ignore: uuid.UUID | None = None,
) -> bool:
    """Whether the vehicle used another space on a day from `start` to `end` (inclusive),
    by the vehicle history. `ignore` leaves one allocation out."""
    conditions = [
        AllocationVehicle.tenant_id == tenant_id,
        AllocationVehicle.vehicle_id == vehicle_id,
        AllocationVehicle.voided_at.is_(None),
        or_(AllocationVehicle.valid_to.is_(None), AllocationVehicle.valid_to >= start),
    ]
    if end is not None:
        conditions.append(AllocationVehicle.valid_from <= end)
    if ignore is not None:
        conditions.append(AllocationVehicle.allocation_id != ignore)
    return session.scalar(select(exists().where(*conditions)))


def _fit_periods(
    session: Session,
    tenant_id: uuid.UUID,
    allocation: Allocation,
    periods: list[AllocationVehicle],
    start: date,
    end: date | None,
) -> None:
    """Keep the vehicle history on the allocation's new dates: the first row starts on the
    start date and the last row ends on the end date. Refused when the new dates would cut
    a vehicle change out, or would give an earlier vehicle days it had on another space."""
    if not periods:
        # Allocations from before migration 0017 always have a row; be safe anyway.
        session.add(_period(allocation, allocation.vehicle_id, start, end, allocation.created_by))
        return
    first, last = periods[0], periods[-1]
    if len(periods) > 1:
        if first.valid_to is not None and start > first.valid_to:
            raise BusinessRuleError(
                f"Xe đã được đổi từ ngày {periods[1].valid_from:%d/%m/%Y}, nên ngày bắt đầu "
                f"phải trước ngày đó."
            )
        if end is not None and end < last.valid_from:
            raise BusinessRuleError(
                f"Xe đã được đổi từ ngày {last.valid_from:%d/%m/%Y}, nên ngày kết thúc phải "
                f"từ ngày đó trở đi."
            )
    if start < first.valid_from and _vehicle_busy(
        session,
        tenant_id,
        first.vehicle_id,
        start,
        first.valid_from - timedelta(days=1),
        ignore=allocation.id,
    ):
        raise ConflictError("Xe này đã có chỗ khác trong khoảng ngày mới.")
    first.valid_from = start
    last.valid_to = end


def _open_allocation(session: Session, tenant_id: uuid.UUID, allocation_id: uuid.UUID):
    allocation = session.scalar(
        select(Allocation)
        .where(Allocation.tenant_id == tenant_id, Allocation.id == allocation_id)
        .with_for_update()
    )
    if allocation is None:
        raise NotFoundError("Không tìm thấy đăng ký.")
    if allocation.voided_at is not None:
        raise BusinessRuleError("Đăng ký này đã bị hủy.")
    return allocation


def take_card_from_stock(
    session: Session,
    tenant_id: uuid.UUID,
    allocation: Allocation,
    actor: str,
    *,
    card_id: uuid.UUID | None = None,
    reason: str | None = None,
) -> Card:
    """Issue a card in stock to the allocation's vehicle (US-07). Flushes, never commits."""
    card = _pick_stock_card(session, tenant_id, card_id)
    if card is None:
        raise BusinessRuleError("Hết thẻ trong kho. Bỏ chọn cấp thẻ hoặc nhập thêm thẻ.")
    _issue_card(session, card, allocation, actor, reason)
    return card


def issue_card_code(
    session: Session,
    tenant_id: uuid.UUID,
    allocation: Allocation,
    code: str,
    actor: str,
    *,
    issued_on: date | None = None,
) -> Card:
    """Issue the card the building gave for this vehicle (US-07). The code is taken from
    stock when it is there; a code BeBee does not have yet is added and issued at once. A
    code already issued to a vehicle is refused. `issued_on` defaults to today. Flushes,
    never commits."""
    code = code.strip().upper()
    if not code:
        raise BusinessRuleError("Nhập mã thẻ.")
    if len(code) > MAX_CARD_CODE:
        raise BusinessRuleError(f"Mã thẻ dài quá {MAX_CARD_CODE} ký tự.")
    card = session.scalar(
        select(Card).where(Card.tenant_id == tenant_id, Card.code == code).with_for_update()
    )
    if card is None:
        card = Card(tenant_id=tenant_id, code=code, status="in_stock", created_by=actor)
        session.add(card)
        try:
            _flush(session)
        except IntegrityError as exc:
            raise ConflictError(f"Mã thẻ {code} vừa được người khác thêm. Thử lại.") from exc
        _record_card_event(session, card, None, "add", None, actor)
    elif card.status != "in_stock":
        raise ConflictError(
            f"Thẻ {code} không còn trong kho ({_STATUS_NAMES[card.status]}). Nhập mã khác."
        )
    _issue_card(session, card, allocation, actor, None, issued_on=issued_on)
    return card


def _pick_stock_card(
    session: Session, tenant_id: uuid.UUID, card_id: uuid.UUID | None
) -> Card | None:
    """Lock a card in stock for issuing; None when the stock is empty.

    With `card_id`, that card, which must still be in stock. Otherwise the lowest-numbered
    card in stock; `skip locked` lets two approvals at the same moment take different cards
    instead of waiting for each other. A picked card is locked first, so a second approval
    picking the same card waits and then finds it gone.
    """
    query = select(Card).where(Card.tenant_id == tenant_id, Card.status == "in_stock")
    if card_id is not None:
        card = session.scalar(query.where(Card.id == card_id).with_for_update())
        if card is None:
            raise ConflictError("Thẻ đã chọn không còn trong kho. Chọn thẻ khác.")
        return card
    return session.scalar(
        query.order_by(func.length(Card.code), Card.code).limit(1).with_for_update(skip_locked=True)
    )


def _issue_card(
    session: Session,
    card: Card,
    allocation: Allocation,
    actor: str,
    reason: str | None,
    *,
    issued_on: date | None = None,
) -> None:
    issued_on = issued_on or tenant_today()
    card.allocation_id = allocation.id
    card.vehicle_id = allocation.vehicle_id
    card.issued_on = issued_on
    card.warranty_ends_on = _add_months(issued_on, CARD_WARRANTY_MONTHS)
    _change_card(session, card, "active", actor, reason, "issue")
    try:
        _flush(session)
    except IntegrityError as exc:
        raise ConflictError("Xe này đã có một thẻ đang hoạt động.") from exc


def _process_ended(
    session: Session, tenant_id: uuid.UUID, allocation: Allocation, actor: str
) -> None:
    """The "allocation ended" handling (US-12 card part); runs once per allocation."""
    for card in session.scalars(
        select(Card)
        .where(
            Card.tenant_id == tenant_id,
            Card.allocation_id == allocation.id,
            Card.status == "active",
        )
        .with_for_update()
    ):
        # The card keeps its last vehicle; staff decide later to retire it or return it.
        _change_card(session, card, "locked", actor, "Registration ended", "lock")
    allocation.ended_processed_at = datetime.now(UTC)
    # US-09: the space is free from the day after the end; the first in the queue gets it.
    if allocation.end_date is not None:
        offer_space_to_queue(
            session, tenant_id, allocation.space_id, allocation.end_date + timedelta(days=1), actor
        )


def _flush(session: Session) -> None:
    """Flush; on a clash (IntegrityError, re-raised) the transaction is rolled back, as before,
    unless the caller works in a savepoint (the #79 import saves each row in one). Then the
    caller's savepoint undoes the clash when the error leaves it: rolling back here would
    drop the caller's earlier rows too."""
    try:
        session.flush()
    except IntegrityError:
        if not session.in_nested_transaction():
            session.rollback()
        raise


def _flush_or_conflict(session: Session) -> None:
    try:
        _flush(session)
    except IntegrityError as exc:
        raise ConflictError(
            "Chỗ hoặc xe đã có đăng ký trùng ngày (có thể vừa được người khác duyệt)."
        ) from exc


def _view(session: Session, tenant_id: uuid.UUID, allocation_id: uuid.UUID) -> ParkedVehicle:
    rows = list_vehicles(session, tenant_id, on_date=date.min, allocation_id=allocation_id, limit=1)
    return rows[0]


def _add_months(day: date, months: int) -> date:
    month_index = day.month - 1 + months
    year, month = day.year + month_index // 12, month_index % 12 + 1
    leap = year % 4 == 0 and (year % 100 != 0 or year % 400 == 0)
    days = [31, 29 if leap else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31][month - 1]
    return date(year, month, min(day.day, days))


# Cards (US-22)

# The only status changes allowed; anything else is refused. Issuing (in stock to active)
# happens only by approving a registration, never as a plain status change.
CARD_TRANSITIONS: dict[str, frozenset[str]] = {
    "in_stock": frozenset({"active", "retired"}),
    "active": frozenset({"locked", "lost", "damaged"}),
    "locked": frozenset({"active", "in_stock", "lost", "damaged", "retired"}),
    "lost": frozenset({"retired"}),
    "damaged": frozenset({"retired"}),
    "retired": frozenset(),
}
# Staff action for a status change by `change_card_status`.
_STAFF_ACTIONS = {
    ("active", "locked"): "lock",
    ("locked", "active"): "unlock",
    ("locked", "in_stock"): "return_to_stock",
}
_TARGET_ACTIONS = {"lost": "mark_lost", "damaged": "mark_damaged", "retired": "retire"}
_REASON_REQUIRED = {"lock", "unlock"}
_STATUS_NAMES = {
    "in_stock": "trong kho",
    "active": "đang dùng",
    "locked": "đã khóa",
    "lost": "bị mất",
    "damaged": "bị hỏng",
    "retired": "đã loại bỏ",
}
MAX_CARD_CODE = 40


def list_cards(
    session: Session,
    tenant_id: uuid.UUID,
    *,
    status: str | None = None,
    search: str | None = None,
    company_id: uuid.UUID | None = None,
    offset: int = 0,
    limit: int = 100,
) -> list[CardRead]:
    """Cards by code, optionally of one status, of one holder company (`company_id`, Ops
    Hub's company picker) and matching `search` in the card code, the plate, the owner or
    the company. Holder names come from Directory, so matching and
    paging happen here; a tenant has hundreds of cards, not millions."""
    query = select(Card).where(Card.tenant_id == tenant_id)
    if status is not None:
        query = query.where(Card.status == status)
    rows = _card_reads(session, tenant_id, session.scalars(query).all())
    if company_id is not None:
        rows = [r for r in rows if r.company_id == company_id]
    if search and search.strip():
        rows = [r for r in rows if _card_matches(r, search)]
    rows.sort(key=lambda r: (len(r.code), r.code))
    return rows[offset : offset + limit]


def card_summary(session: Session, tenant_id: uuid.UUID) -> CardSummary:
    counts = dict.fromkeys(CARD_STATUSES, 0)
    for status, count in session.execute(
        select(Card.status, func.count()).where(Card.tenant_id == tenant_id).group_by(Card.status)
    ):
        counts[status] = count
    return CardSummary(counts=counts)


def get_card(session: Session, tenant_id: uuid.UUID, card_id: uuid.UUID) -> CardDetail:
    """A card with its history, oldest first: who held it, when, and every status change."""
    card = session.scalar(select(Card).where(Card.tenant_id == tenant_id, Card.id == card_id))
    if card is None:
        raise NotFoundError("Không tìm thấy thẻ.")
    events = session.scalars(
        select(CardEvent)
        .where(CardEvent.tenant_id == tenant_id, CardEvent.card_id == card.id)
        .order_by(CardEvent.occurred_at, CardEvent.created_at)
    ).all()
    allocations = _allocations(session, tenant_id, (e.allocation_id for e in events))
    vehicles = directory.get_vehicles(
        session, tenant_id, (e.vehicle_id for e in events if e.vehicle_id)
    )
    companies = directory.get_companies(
        session, tenant_id, (a.company_id for a in allocations.values())
    )
    history = [
        CardEventRead(
            id=e.id,
            action=e.action,
            from_status=e.from_status,
            to_status=e.to_status,
            reason=e.reason,
            actor=e.created_by,
            occurred_at=e.occurred_at,
            allocation_id=e.allocation_id,
            plate=vehicles[e.vehicle_id].plate_raw if e.vehicle_id in vehicles else None,
            company_name=companies[allocations[e.allocation_id].company_id].name
            if e.allocation_id in allocations
            else None,
        )
        for e in events
    ]
    (read,) = _card_reads(session, tenant_id, [card])
    return CardDetail(**read.model_dump(), history=history)


def add_card(session: Session, tenant_id: uuid.UUID, code: str, actor: str) -> CardRead:
    """Add one card to stock; refused when the code is already used by this tenant."""
    result = add_cards(session, tenant_id, [code], actor)
    if result.invalid:
        raise BusinessRuleError(f"Mã thẻ dài quá {MAX_CARD_CODE} ký tự.")
    if not result.added:
        raise ConflictError(f"Mã thẻ {result.duplicates[0] if result.duplicates else code} đã có.")
    card = session.scalar(
        select(Card).where(Card.tenant_id == tenant_id, Card.code == result.added[0])
    )
    return _card_reads(session, tenant_id, [card])[0]


def add_cards(
    session: Session, tenant_id: uuid.UUID, codes: list[str], actor: str
) -> CardBulkResult:
    """Add a list of codes to stock in one transaction.

    Codes are trimmed and upper-cased; blank entries are ignored. A code the tenant already
    has, or one listed twice, is skipped and reported; nothing is overwritten.
    """
    wanted: list[str] = []
    duplicates: list[str] = []
    invalid: list[str] = []
    for raw in codes:
        code = raw.strip().upper()
        if not code:
            continue
        if len(code) > MAX_CARD_CODE:
            invalid.append(code)
        elif code in wanted:
            duplicates.append(code)
        else:
            wanted.append(code)
    existing = set(
        session.scalars(select(Card.code).where(Card.tenant_id == tenant_id, Card.code.in_(wanted)))
    )
    added = [c for c in wanted if c not in existing]
    duplicates = [c for c in wanted if c in existing] + duplicates
    for code in added:
        card = Card(tenant_id=tenant_id, code=code, status="in_stock", created_by=actor)
        session.add(card)
        session.flush()
        _record_card_event(session, card, None, "add", None, actor)
    try:
        session.flush()
    except IntegrityError as exc:
        session.rollback()
        raise ConflictError("Một mã thẻ vừa được người khác thêm. Thử lại.") from exc
    session.commit()
    return CardBulkResult(added=added, duplicates=duplicates, invalid=invalid)


_RANGE_CODE = re.compile(r"^(.*?)(\d+)$")


def card_range_codes(first: str, last: str) -> list[str]:
    """Every code from `first` to `last`, such as "BB-0413" to "BB-0450".

    Both codes end in a number and share what comes before it. The number keeps the first
    code's width (leading zeros), so "0099" to "0102" gives "0099", "0100", "0101", "0102".
    """
    first, last = first.strip().upper(), last.strip().upper()
    start, end = _RANGE_CODE.match(first), _RANGE_CODE.match(last)
    if not start or not end:
        raise BusinessRuleError("Mã thẻ đầu và cuối phải kết thúc bằng số.")
    if start.group(1) != end.group(1):
        raise BusinessRuleError("Mã thẻ đầu và cuối phải có cùng phần chữ phía trước số.")
    prefix, width = start.group(1), len(start.group(2))
    low, high = int(start.group(2)), int(end.group(2))
    if low > high:
        raise BusinessRuleError("Mã thẻ đầu phải nhỏ hơn hoặc bằng mã thẻ cuối.")
    if high - low + 1 > MAX_BULK_CARDS:
        raise BusinessRuleError(f"Mỗi lần chỉ thêm được tối đa {MAX_BULK_CARDS} thẻ.")
    return [f"{prefix}{n:0{width}d}" for n in range(low, high + 1)]


def add_card_range(
    session: Session, tenant_id: uuid.UUID, first: str, last: str, actor: str
) -> CardBulkResult:
    """Add every code from `first` to `last` to stock; same skips as `add_cards`."""
    return add_cards(session, tenant_id, card_range_codes(first, last), actor)


def change_card_status(
    session: Session,
    tenant_id: uuid.UUID,
    card_id: uuid.UUID,
    data: CardStatusChange,
    actor: str,
) -> CardDetail:
    """Staff status change: lock, unlock, mark lost or damaged, retire, return to stock.

    Only the changes in `CARD_TRANSITIONS` are allowed, and issuing a card goes through
    approving a registration. Lock and unlock need a reason. Unlocking needs the card's
    registration to still run; returning to stock unlinks the card from its vehicle.
    """
    card = session.scalar(
        select(Card).where(Card.tenant_id == tenant_id, Card.id == card_id).with_for_update()
    )
    if card is None:
        raise NotFoundError("Không tìm thấy thẻ.")
    action = _STAFF_ACTIONS.get((card.status, data.status)) or _TARGET_ACTIONS.get(data.status)
    if action is None or data.status not in CARD_TRANSITIONS[card.status]:
        raise BusinessRuleError(
            f"Không thể chuyển thẻ {card.code} từ {_STATUS_NAMES[card.status]} "
            f"sang {_STATUS_NAMES[data.status]}."
        )
    if action in _REASON_REQUIRED and not data.reason:
        raise BusinessRuleError("Cần nhập lý do khi khóa hoặc mở khóa thẻ.")
    if action == "unlock":
        allocation = session.scalar(
            select(Allocation).where(
                Allocation.tenant_id == tenant_id, Allocation.id == card.allocation_id
            )
        )
        if allocation.voided_at is not None or allocation.ended_processed_at is not None:
            raise BusinessRuleError(
                "Đăng ký của thẻ này đã kết thúc. Trả thẻ về kho hoặc loại bỏ thẻ."
            )
        if card.vehicle_id != allocation.vehicle_id:
            # Locked by a vehicle change with a new card (US-10): an active card always
            # belongs to the allocation's current vehicle.
            raise BusinessRuleError(
                f"Thẻ {card.code} thuộc xe cũ của đăng ký này; xe đã được đổi. "
                "Trả thẻ về kho hoặc loại bỏ thẻ."
            )
    _change_card(session, card, data.status, actor, data.reason, action)
    try:
        session.flush()
    except IntegrityError as exc:
        session.rollback()
        raise ConflictError("Xe này đã có một thẻ đang hoạt động khác.") from exc
    session.commit()
    return get_card(session, tenant_id, card.id)


def _change_card(
    session: Session,
    card: Card,
    to_status: str,
    actor: str,
    reason: str | None,
    action: str,
    *,
    check: bool = True,
) -> None:
    """Change the status, write the card event and the audit entry, in the caller's
    transaction. `check=False` only for corrections such as voiding a registration."""
    if check and to_status not in CARD_TRANSITIONS[card.status]:
        raise BusinessRuleError(
            f"Không thể chuyển thẻ {card.code} từ {_STATUS_NAMES[card.status]} "
            f"sang {_STATUS_NAMES[to_status]}."
        )
    from_status = card.status
    card.status = to_status
    # The event keeps the holder the change was about, also when the card leaves it.
    _record_card_event(session, card, from_status, action, reason, actor)
    if to_status == "in_stock":
        card.allocation_id = card.vehicle_id = None
        card.issued_on = card.warranty_ends_on = None


def _record_card_event(
    session: Session,
    card: Card,
    from_status: str | None,
    action: str,
    reason: str | None,
    actor: str,
) -> None:
    session.add(
        CardEvent(
            tenant_id=card.tenant_id,
            card_id=card.id,
            action=action,
            from_status=from_status,
            to_status=card.status,
            reason=reason,
            allocation_id=card.allocation_id,
            vehicle_id=card.vehicle_id,
            occurred_at=datetime.now(UTC),
            created_by=actor,
        )
    )
    audit.record(
        tenant_id=card.tenant_id,
        actor=actor,
        action=action,
        entity="card",
        entity_id=card.id,
        changes={
            "status": card.status,
            **({"allocation_id": card.allocation_id} if card.allocation_id else {}),
            **({"reason": reason} if reason else {}),
        },
    )


def _allocations(session: Session, tenant_id: uuid.UUID, ids) -> dict[uuid.UUID, Allocation]:
    ids = {i for i in ids if i is not None}
    if not ids:
        return {}
    return {
        a.id: a
        for a in session.scalars(
            select(Allocation).where(Allocation.tenant_id == tenant_id, Allocation.id.in_(ids))
        )
    }


def _card_reads(session: Session, tenant_id: uuid.UUID, cards) -> list[CardRead]:
    cards = list(cards)
    allocations = _allocations(session, tenant_id, (c.allocation_id for c in cards))
    vehicles = directory.get_vehicles(
        session, tenant_id, (c.vehicle_id for c in cards if c.vehicle_id)
    )
    members = directory.get_members(session, tenant_id, (a.member_id for a in allocations.values()))
    companies = directory.get_companies(
        session, tenant_id, (a.company_id for a in allocations.values())
    )
    earlier = _earlier_vehicles(session, tenant_id, cards)
    old_vehicles = directory.get_vehicles(
        session, tenant_id, (v for ids in earlier.values() for v in ids)
    )
    result = []
    for card in cards:
        allocation = allocations.get(card.allocation_id)
        vehicle = vehicles.get(card.vehicle_id)
        result.append(
            CardRead(
                id=card.id,
                code=card.code,
                status=card.status,
                allocation_id=card.allocation_id,
                vehicle_id=card.vehicle_id,
                vehicle_type=vehicle.vehicle_type if vehicle else None,
                plate=vehicle.plate_raw if vehicle else None,
                member_name=members[allocation.member_id].full_name if allocation else None,
                company_id=allocation.company_id if allocation else None,
                company_name=companies[allocation.company_id].name if allocation else None,
                issued_on=card.issued_on,
                warranty_ends_on=card.warranty_ends_on,
                updated_at=card.updated_at,
                earlier_plates=[old_vehicles[v].plate_raw for v in earlier.get(card.id, [])],
            )
        )
    return result


def _earlier_vehicles(
    session: Session, tenant_id: uuid.UUID, cards: list[Card]
) -> dict[uuid.UUID, list[uuid.UUID]]:
    """For each card, the vehicles that used its allocation before the card's vehicle,
    oldest first (#28: "search by plate matches the card's vehicle and the earlier vehicles
    of its allocation"). A card kept through a vehicle change lists the old vehicle; a card
    locked by a change with a new card lists none of the later ones."""
    allocation_ids = {c.allocation_id for c in cards if c.allocation_id and c.vehicle_id}
    if not allocation_ids:
        return {}
    by_allocation: dict[uuid.UUID, list[AllocationVehicle]] = {}
    for period in session.scalars(
        select(AllocationVehicle)
        .where(
            AllocationVehicle.tenant_id == tenant_id,
            AllocationVehicle.allocation_id.in_(allocation_ids),
            AllocationVehicle.voided_at.is_(None),
        )
        .order_by(AllocationVehicle.valid_from)
    ):
        by_allocation.setdefault(period.allocation_id, []).append(period)
    result: dict[uuid.UUID, list[uuid.UUID]] = {}
    for card in cards:
        periods = by_allocation.get(card.allocation_id, [])
        last = max(
            (i for i, p in enumerate(periods) if p.vehicle_id == card.vehicle_id), default=None
        )
        if last is None:
            continue
        seen: list[uuid.UUID] = []
        for period in periods[:last]:
            if period.vehicle_id != card.vehicle_id and period.vehicle_id not in seen:
                seen.append(period.vehicle_id)
        if seen:
            result[card.id] = seen
    return result


def _card_matches(card: CardRead, search: str) -> bool:
    text_ = search.strip().lower()
    if text_ in card.code.lower():
        return True
    for value in (card.company_name, card.member_name):
        if value and text_ in value.lower():
            return True
    plate = directory.normalize_plate(search)
    if not plate:
        return False
    return any(
        plate in directory.normalize_plate(p) for p in (card.plate, *card.earlier_plates) if p
    )


# Card replacement (US-23)

# BeBee monthly parking template: a lost card, or one cracked, bent, deformed or damaged by
# water, humidity or chemicals, costs 120,000 VND per card.
CARD_REPLACEMENT_FEE = 120_000
# CONFIRM(#65, BeBee): whether VAT is added on top of the card fee. Built as a rate line like
# the monthly fees (10%); set to 0 if the 120,000 VND already includes it.
CARD_FEE_VAT_PERCENT = 10
# A replacement for a vehicle that had another one within this many days is flagged to staff.
REPEAT_REPLACEMENT_DAYS = 90
MAX_STOCK_CHOICES = 50
# Status the old card ends in; a chip fault is a damaged card.
_REPLACED_STATUS = {"lost": "lost", "damaged": "damaged", "chip_fault": "damaged"}
_REPLACEABLE = ("active", "locked", "lost", "damaged")
_REASON_TEXT = {"lost": "lost", "damaged": "physically damaged", "chip_fault": "chip fault"}


def vat_on(amount: int, percent: int) -> int:
    """VAT in whole VND, rounded half up."""
    return (amount * percent + 50) // 100


def replacement_fee(
    reason: ReplacementReason, warranty_ends_on: date | None, on_date: date
) -> FeeLine:
    """The fee for replacing a card on `on_date`.

    A chip fault on or before the end of the card's warranty (issue date + 6 months, from
    the card history) is free. Everything else costs `CARD_REPLACEMENT_FEE` plus VAT, billed
    on the notice of `on_date`'s month.
    """
    under_warranty = (
        reason == "chip_fault" and warranty_ends_on is not None and on_date <= warranty_ends_on
    )
    fee = 0 if under_warranty else CARD_REPLACEMENT_FEE
    vat = vat_on(fee, CARD_FEE_VAT_PERCENT)
    return FeeLine(
        under_warranty=under_warranty,
        fee_amount=fee,
        vat_rate_percent=CARD_FEE_VAT_PERCENT,
        vat_amount=vat,
        total_amount=fee + vat,
        billing_month=on_date.replace(day=1),
    )


def preview_replacement(
    session: Session, tenant_id: uuid.UUID, card_id: uuid.UUID, reason: ReplacementReason
) -> ReplacementPreview:
    """What replacing the card would do: fee, cards in stock, earlier replacements of the
    vehicle and, when it cannot be done now, why. Saves nothing."""
    card = session.scalar(select(Card).where(Card.tenant_id == tenant_id, Card.id == card_id))
    if card is None:
        raise NotFoundError("Không tìm thấy thẻ.")
    allocation = _allocations(session, tenant_id, [card.allocation_id]).get(card.allocation_id)
    today = tenant_today()
    stock = session.scalars(
        select(Card)
        .where(Card.tenant_id == tenant_id, Card.status == "in_stock")
        .order_by(func.length(Card.code), Card.code)
        .limit(MAX_STOCK_CHOICES)
    ).all()
    blocked = _replace_blocker(session, card, allocation, reason)
    if blocked is None and not stock:
        blocked = _NO_STOCK.format(code=card.code)
    stock_cards = [StockCard(id=c.id, code=c.code) for c in stock]
    return ReplacementPreview(
        card=_card_reads(session, tenant_id, [card])[0],
        reason=reason,
        fee=replacement_fee(reason, card.warranty_ends_on, today),
        in_stock=count_cards_in_stock(session, tenant_id),
        suggested_card=stock_cards[0] if stock_cards else None,
        stock_cards=stock_cards,
        recent_replacements=_recent_replacements(session, tenant_id, card.vehicle_id, today)
        if card.vehicle_id
        else [],
        repeat_window_days=REPEAT_REPLACEMENT_DAYS,
        blocked_reason=blocked,
    )


def replace_card(
    session: Session, tenant_id: uuid.UUID, card_id: uuid.UUID, data: CardReplace, actor: str
) -> CardReplacementRead:
    """Replace a lost or damaged card with one from stock, in one transaction.

    The old card is marked lost or damaged, which stops it opening the gate; a card from
    stock is issued to the same registration and vehicle; the fee line is written for this
    month's notice. Saving the same old card again returns the first replacement, so a
    double submit makes one new card and one fee line. With no card in stock nothing
    changes.
    """
    card = session.scalar(
        select(Card).where(Card.tenant_id == tenant_id, Card.id == card_id).with_for_update()
    )
    if card is None:
        raise NotFoundError("Không tìm thấy thẻ.")
    existing = _find_replacement(session, tenant_id, card.id)
    if existing is not None:
        return _replacement_read(session, tenant_id, existing, already_saved=True)
    allocation = session.scalar(
        select(Allocation)
        .where(Allocation.tenant_id == tenant_id, Allocation.id == card.allocation_id)
        .with_for_update()
    )
    blocked = _replace_blocker(session, card, allocation, data.reason)
    if blocked:
        raise BusinessRuleError(blocked)
    new_card = _pick_stock_card(session, tenant_id, data.new_card_id)
    if new_card is None:
        raise BusinessRuleError(_NO_STOCK.format(code=card.code))

    today = tenant_today()
    fee = replacement_fee(data.reason, card.warranty_ends_on, today)
    why = f"Replaced by card {new_card.code} ({_REASON_TEXT[data.reason]})"
    target = _REPLACED_STATUS[data.reason]
    if card.status == target:
        # Already reported lost or damaged (US-22): keep the status, record the replacement.
        _record_card_event(session, card, card.status, "replace", why, actor)
    else:
        _change_card(session, card, target, actor, why, "replace")
    try:
        # The old card leaves active/locked before the new one takes the registration.
        session.flush()
        _issue_card(
            session, new_card, allocation, actor, f"Replaces card {card.code} ({data.reason})"
        )
        replacement = CardReplacement(
            tenant_id=tenant_id,
            old_card_id=card.id,
            new_card_id=new_card.id,
            allocation_id=allocation.id,
            vehicle_id=allocation.vehicle_id,
            company_id=allocation.company_id,
            reason=data.reason,
            under_warranty=fee.under_warranty,
            fee_amount=fee.fee_amount,
            vat_rate_percent=fee.vat_rate_percent,
            vat_amount=fee.vat_amount,
            total_amount=fee.total_amount,
            billing_month=fee.billing_month,
            replaced_on=today,
            note=data.note,
            source_request_id=data.source_request_id,
            created_by=actor,
        )
        session.add(replacement)
        session.flush()
    except (IntegrityError, ConflictError) as exc:
        # Another submit of the same replacement won the race (no row lock on SQLite):
        # return what it saved instead of an error, so a double click is harmless.
        session.rollback()
        existing = _find_replacement(session, tenant_id, card_id)
        if existing is not None:
            return _replacement_read(session, tenant_id, existing, already_saved=True)
        if isinstance(exc, ConflictError):
            raise
        raise ConflictError("Thẻ này vừa được thay. Tải lại để xem kết quả.") from exc
    audit.record(
        tenant_id=tenant_id,
        actor=actor,
        action="replace",
        entity="card",
        entity_id=card.id,
        changes={
            "new_card_id": new_card.id,
            "reason": data.reason,
            "total_amount": fee.total_amount,
        },
    )
    session.commit()
    return _replacement_read(session, tenant_id, replacement, already_saved=False)


def list_card_fee_lines(
    session: Session, tenant_id: uuid.UUID, billing_month: date
) -> list[CardFeeLine]:
    """Card replacement fees to put on the payment notices of `billing_month` (US-20).

    Warranty replacements (fee 0) are not listed. Each replacement appears once.
    """
    rows = session.scalars(
        select(CardReplacement)
        .where(
            CardReplacement.tenant_id == tenant_id,
            CardReplacement.billing_month == billing_month.replace(day=1),
            CardReplacement.total_amount > 0,
        )
        .order_by(CardReplacement.replaced_on, CardReplacement.created_at)
    ).all()
    codes = _card_codes(session, tenant_id, rows)
    return [
        CardFeeLine(
            replacement_id=r.id,
            company_id=r.company_id,
            vehicle_id=r.vehicle_id,
            old_card_code=codes[r.old_card_id],
            new_card_code=codes[r.new_card_id],
            reason=r.reason,
            replaced_on=r.replaced_on,
            billing_month=r.billing_month,
            fee_amount=r.fee_amount,
            vat_rate_percent=r.vat_rate_percent,
            vat_amount=r.vat_amount,
            total_amount=r.total_amount,
        )
        for r in rows
    ]


_NO_STOCK = (
    "Hết thẻ trong kho: chưa thay được thẻ {code}. Nhập thêm thẻ, rồi báo khách khi có thẻ mới."
)


def _find_replacement(
    session: Session, tenant_id: uuid.UUID, old_card_id: uuid.UUID
) -> CardReplacement | None:
    return session.scalar(
        select(CardReplacement).where(
            CardReplacement.tenant_id == tenant_id, CardReplacement.old_card_id == old_card_id
        )
    )


def _replace_blocker(
    session: Session, card: Card, allocation: Allocation | None, reason: str
) -> str | None:
    """Why the card cannot be replaced, or None."""
    if card.status not in _REPLACEABLE:
        return (
            f"Thẻ {card.code} đang {_STATUS_NAMES[card.status]}: chỉ thay được thẻ đang dùng, "
            "đã khóa, bị mất hoặc bị hỏng."
        )
    target = _REPLACED_STATUS[reason]
    if card.status in ("lost", "damaged") and card.status != target:
        return f"Thẻ {card.code} đã được báo {_STATUS_NAMES[card.status]}. Chọn đúng lý do."
    if allocation is None or allocation.voided_at or allocation.ended_processed_at:
        return f"Đăng ký của thẻ {card.code} đã kết thúc, nên không cấp thẻ thay."
    # Another card in use for the allocation's current vehicle. A card locked by a vehicle
    # change (US-10) keeps the old vehicle and does not count.
    current = session.scalar(
        select(Card.code).where(
            Card.tenant_id == card.tenant_id,
            Card.allocation_id == allocation.id,
            Card.id != card.id,
            or_(
                Card.status == "active",
                and_(Card.status == "locked", Card.vehicle_id == allocation.vehicle_id),
            ),
        )
    )
    if current:
        return f"Xe này đã có thẻ {current} đang dùng."
    return None


def _recent_replacements(
    session: Session,
    tenant_id: uuid.UUID,
    vehicle_id: uuid.UUID,
    on_date: date,
    *,
    exclude_id: uuid.UUID | None = None,
) -> list[PastReplacement]:
    query = select(CardReplacement).where(
        CardReplacement.tenant_id == tenant_id,
        CardReplacement.vehicle_id == vehicle_id,
        CardReplacement.replaced_on >= on_date - timedelta(days=REPEAT_REPLACEMENT_DAYS),
    )
    if exclude_id is not None:
        query = query.where(CardReplacement.id != exclude_id)
    rows = session.scalars(
        query.order_by(CardReplacement.replaced_on.desc(), CardReplacement.created_at.desc())
    ).all()
    codes = _card_codes(session, tenant_id, rows)
    return [
        PastReplacement(
            id=r.id,
            old_card_code=codes[r.old_card_id],
            new_card_code=codes[r.new_card_id],
            reason=r.reason,
            replaced_on=r.replaced_on,
        )
        for r in rows
    ]


def _card_codes(session: Session, tenant_id: uuid.UUID, replacements) -> dict[uuid.UUID, str]:
    ids = {i for r in replacements for i in (r.old_card_id, r.new_card_id)}
    if not ids:
        return {}
    return dict(
        session.execute(
            select(Card.id, Card.code).where(Card.tenant_id == tenant_id, Card.id.in_(ids))
        ).all()
    )


def _replacement_read(
    session: Session, tenant_id: uuid.UUID, row: CardReplacement, *, already_saved: bool
) -> CardReplacementRead:
    cards = {c.id: c for c in _card_reads(session, tenant_id, _cards(session, tenant_id, row))}
    old_card, new_card = cards[row.old_card_id], cards[row.new_card_id]
    allocation = _allocations(session, tenant_id, [row.allocation_id])[row.allocation_id]
    member = directory.get_members(session, tenant_id, [allocation.member_id])[allocation.member_id]
    company = directory.get_companies(session, tenant_id, [row.company_id])[row.company_id]
    vehicle = directory.get_vehicles(session, tenant_id, [row.vehicle_id])[row.vehicle_id]
    fee = FeeLine(
        under_warranty=row.under_warranty,
        fee_amount=row.fee_amount,
        vat_rate_percent=row.vat_rate_percent,
        vat_amount=row.vat_amount,
        total_amount=row.total_amount,
        billing_month=row.billing_month,
    )
    # The customer's language (US-04): the member's, else the company's, else Vietnamese.
    language: Language = next(
        (lang for lang in (member.language, company.language) if lang in ("vi", "en")), "vi"
    )
    facts = _DraftFacts(
        member_name=member.full_name,
        company_name=company.name,
        plate=vehicle.plate_raw,
        old_code=old_card.code,
        new_code=new_card.code,
        fee=fee,
        replaced_on=row.replaced_on,
    )
    other = "en" if language == "vi" else "vi"
    return CardReplacementRead(
        id=row.id,
        reason=row.reason,
        note=row.note,
        old_card=old_card,
        new_card=new_card,
        fee=fee,
        replaced_on=row.replaced_on,
        replaced_by=row.created_by,
        source_request_id=row.source_request_id,
        already_saved=already_saved,
        recent_replacements=_recent_replacements(
            session, tenant_id, row.vehicle_id, row.replaced_on, exclude_id=row.id
        ),
        drafts=[confirmation_draft(facts, language), confirmation_draft(facts, other)],
    )


def _cards(session: Session, tenant_id: uuid.UUID, row: CardReplacement) -> list[Card]:
    return list(
        session.scalars(
            select(Card).where(
                Card.tenant_id == tenant_id, Card.id.in_((row.old_card_id, row.new_card_id))
            )
        )
    )


class _DraftFacts(NamedTuple):
    member_name: str
    company_name: str
    plate: str
    old_code: str
    new_code: str
    fee: FeeLine
    replaced_on: date


_MONTHS_EN = (
    "January February March April May June July August September October November December"
).split()

# The greeting of a confirmation a customer's request is answered with (cancel, space type
# swap, vehicle change). Channels' `greeting.personal` makes it "Dear <sender> - <company>,"
# when it sends: whoever wrote the request, who may not be the vehicle's owner, so the owner
# is named in the text instead. Same words as Channels' templates (`templates.GREETING`).
GENERIC_GREETING = {"en": "Dear Customer,", "vi": "Kính gửi Quý khách,"}


def _vnd(amount: int, language: str) -> str:
    text_ = f"{amount:,}"
    return (text_.replace(",", ".") if language == "vi" else text_) + " VND"


def confirmation_draft(facts: _DraftFacts, language: Language) -> ConfirmationDraft:
    """The confirmation reply for staff to check and send (US-23, US-04).

    Card codes, dates and money come from the saved replacement; nothing is generated by
    the AI, so the amounts in the reply always match the fee line.
    """
    fee, month = facts.fee, facts.fee.billing_month
    if language == "vi":
        if fee.total_amount:
            fee_text = (
                f"Phí thay thẻ: {_vnd(fee.fee_amount, 'vi')} + VAT {fee.vat_rate_percent}% "
                f"{_vnd(fee.vat_amount, 'vi')} = {_vnd(fee.total_amount, 'vi')}, được cộng vào "
                f"thông báo phí tháng {month:%m/%Y} của {facts.company_name}."
            )
        else:
            fee_text = "Không thu phí: thẻ bị lỗi chip trong thời gian bảo hành 6 tháng."
        body = (
            f"Kính gửi anh/chị {facts.member_name},\n\n"
            f"Ban quản lý đã thay thẻ xe {facts.old_code} của xe {facts.plate}. "
            f"Thẻ mới là {facts.new_code}, dùng được từ ngày {facts.replaced_on:%d/%m/%Y}. "
            f"Thẻ cũ {facts.old_code} đã bị khóa và không còn mở được cổng.\n\n"
            f"{fee_text}\n\n"
            "Trân trọng,\nBan quản lý BeBee"
        )
        return ConfirmationDraft(
            language="vi", subject=f"Thẻ xe mới {facts.new_code} cho xe {facts.plate}", body=body
        )
    if fee.total_amount:
        fee_text = (
            f"Replacement fee: {_vnd(fee.fee_amount, 'en')} + VAT {fee.vat_rate_percent}% "
            f"{_vnd(fee.vat_amount, 'en')} = {_vnd(fee.total_amount, 'en')}, added to the "
            f"{_MONTHS_EN[month.month - 1]} {month.year} payment notice for {facts.company_name}."
        )
    else:
        fee_text = "There is no fee: the chip fault is covered by the 6-month card warranty."
    body = (
        f"Dear {facts.member_name},\n\n"
        f"We have replaced parking card {facts.old_code} for vehicle {facts.plate}. "
        f"Your new card is {facts.new_code}, valid from "
        f"{facts.replaced_on.day} {_MONTHS_EN[facts.replaced_on.month - 1]} "
        f"{facts.replaced_on.year}. "
        f"The old card {facts.old_code} is locked and no longer opens the gate.\n\n"
        f"{fee_text}\n\n"
        "Best regards,\nBeBee Building Management"
    )
    return ConfirmationDraft(
        language="en", subject=f"New parking card {facts.new_code} for {facts.plate}", body=body
    )


# Change vehicle (US-10, #51)


def move_card_to_vehicle(
    session: Session,
    tenant_id: uuid.UUID,
    card_id: uuid.UUID,
    vehicle_id: uuid.UUID,
    actor: str,
    *,
    reason: str | None = None,
) -> Card:
    """Move an issued card (active or locked) to its allocation's current vehicle, in the
    caller's transaction (#28 decision 6). Flushes, never commits.

    Called after the allocation's vehicle changed: the card must end up on the vehicle the
    allocation now has, so an active card always matches it.
    """
    card = session.scalar(
        select(Card).where(Card.tenant_id == tenant_id, Card.id == card_id).with_for_update()
    )
    if card is None:
        raise NotFoundError("Không tìm thấy thẻ.")
    if card.status not in ("active", "locked"):
        raise BusinessRuleError(f"Thẻ {card.code} đang {_STATUS_NAMES[card.status]}.")
    allocation = _allocations(session, tenant_id, [card.allocation_id])[card.allocation_id]
    if allocation.vehicle_id != vehicle_id:
        raise BusinessRuleError("Thẻ chỉ chuyển sang xe hiện tại của đăng ký.")
    card.vehicle_id = vehicle_id
    _record_card_event(session, card, card.status, "move_vehicle", reason, actor)
    try:
        session.flush()
    except IntegrityError as exc:
        session.rollback()
        raise ConflictError("Xe mới đã có một thẻ đang hoạt động.") from exc
    return card


def lock_card(
    session: Session, tenant_id: uuid.UUID, card_id: uuid.UUID, actor: str, *, reason: str
) -> Card:
    """Lock an active card; it keeps its allocation and vehicle (the old plate). Flushes,
    never commits."""
    card = session.scalar(
        select(Card).where(Card.tenant_id == tenant_id, Card.id == card_id).with_for_update()
    )
    if card is None:
        raise NotFoundError("Không tìm thấy thẻ.")
    _change_card(session, card, "locked", actor, reason, "lock")
    session.flush()
    return card


def list_vehicle_history(
    session: Session, tenant_id: uuid.UUID, allocation_id: uuid.UUID
) -> list[VehiclePeriod]:
    """The vehicles that used the allocation's space, oldest first."""
    allocation = session.scalar(
        select(Allocation).where(Allocation.tenant_id == tenant_id, Allocation.id == allocation_id)
    )
    if allocation is None:
        raise NotFoundError("Không tìm thấy đăng ký.")
    return _history(session, tenant_id, allocation.id)


def preview_vehicle_change(
    session: Session,
    tenant_id: uuid.UUID,
    allocation_id: uuid.UUID,
    new_vehicle_id: uuid.UUID | None,
    effective_date: date,
    card_action: CardAction = "keep",
    new_card_id: uuid.UUID | None = None,
) -> VehicleChangePreview:
    """What approving the change would do, for the review screen: both vehicles, the card,
    the cards in stock, why it cannot be approved or what staff must confirm, and the
    confirmation it would send (#94). Without a new vehicle (its plate is not in Directory
    yet) it shows what it can. Saves nothing."""
    allocation = session.scalar(
        select(Allocation).where(Allocation.tenant_id == tenant_id, Allocation.id == allocation_id)
    )
    if allocation is None:
        raise NotFoundError("Không tìm thấy đăng ký.")
    stock = session.scalars(
        select(Card)
        .where(Card.tenant_id == tenant_id, Card.status == "in_stock")
        .order_by(func.length(Card.code), Card.code)
        .limit(MAX_STOCK_CHOICES)
    ).all()
    stock_cards = [StockCard(id=c.id, code=c.code) for c in stock]
    current_card = _current_card(session, tenant_id, allocation)
    blocked, warnings = _change_problems(
        session, tenant_id, allocation, new_vehicle_id, effective_date, card_action, tenant_today()
    )
    summaries = _summaries(session, tenant_id, [allocation.vehicle_id, new_vehicle_id])
    view = _view(session, tenant_id, allocation.id)
    drafts: list[ConfirmationDraft] = []
    if new_vehicle_id is not None and new_vehicle_id in summaries and not blocked:
        # The card codes the change would use: replace takes the picked card, else the
        # lowest-numbered one in stock, as `change_vehicle` does.
        picked = next((c for c in stock_cards if c.id == new_card_id), None)
        booked = effective_date > tenant_today()
        new_card = (
            (picked or (stock_cards[0] if stock_cards else None))
            if card_action == "replace" and not booked
            else None
        )
        code = current_card.code if current_card else None
        drafts = _change_drafts(
            session,
            tenant_id,
            allocation,
            view,
            summaries[allocation.vehicle_id],
            summaries[new_vehicle_id],
            effective_date,
            kept_code=code if card_action == "keep" else None,
            locked_code=code if card_action == "replace" else None,
            new_code=new_card.code if new_card else None,
            booked=booked,
        )
    return VehicleChangePreview(
        allocation=view,
        current_vehicle=summaries[allocation.vehicle_id],
        new_vehicle=summaries.get(new_vehicle_id) if new_vehicle_id else None,
        effective_date=effective_date,
        card_action=card_action,
        current_card=StockCard(id=current_card.id, code=current_card.code)
        if current_card
        else None,
        in_stock=count_cards_in_stock(session, tenant_id),
        suggested_card=stock_cards[0] if stock_cards else None,
        stock_cards=stock_cards,
        blocked_reason=blocked[1] if blocked else None,
        blocked_code=blocked[0] if blocked else None,
        warnings=warnings,
        drafts=drafts,
    )


def change_vehicle(
    session: Session,
    tenant_id: uuid.UUID,
    allocation_id: uuid.UUID,
    data: VehicleChange,
    actor: str,
) -> VehicleChangeRead:
    """Swap the vehicle inside the same allocation from `effective_date` (#28 decision 1).

    The allocation stays one tenancy, so billing still sees one allocation and a change in
    the month bills one full month (US-20); it is never ended and started again. The current
    history row ends the day before the effective date, a row for the new vehicle starts on
    it, and `allocations.vehicle_id` becomes the new vehicle. The card follows `card_action`
    in the same transaction: `keep` moves it to the new vehicle; `replace` locks it (it
    keeps the old plate) and issues a card from stock to the new vehicle, refused with
    nothing changed when the stock is empty. Staff approve this, from a request the AI read
    or in the admin portal; the AI never calls it. Submitting the same change twice returns
    the first result.
    """
    allocation = _open_allocation(session, tenant_id, allocation_id)
    periods = _periods(session, tenant_id, allocation.id, lock=True)
    if (
        len(periods) > 1
        and periods[-1].vehicle_id == data.new_vehicle_id
        and periods[-1].valid_from == data.effective_date
    ):
        # The form was submitted twice: report what the first submit saved.
        session.rollback()
        return _change_read(session, tenant_id, allocation_id, data, already_saved=True)
    blocked, warnings = _change_problems(
        session,
        tenant_id,
        allocation,
        data.new_vehicle_id,
        data.effective_date,
        data.card_action,
        tenant_today(),
        new_card_id=data.new_card_id,
    )
    if blocked:
        code, message = blocked
        error = {"vehicle_not_found": NotFoundError, "vehicle_busy": ConflictError}.get(
            code, BusinessRuleError
        )
        raise error(message)
    confirmed = {
        "past_date": data.confirm_past_date,
        "unverified_plate": data.confirm_unverified_plate,
    }
    for warning in warnings:
        if not confirmed[warning.code]:
            raise ConfirmationRequiredError(warning.message)

    card = _current_card(session, tenant_id, allocation)
    old_vehicle_id = allocation.vehicle_id
    new_plate = directory.get_vehicles(session, tenant_id, [data.new_vehicle_id])[
        data.new_vehicle_id
    ].plate_raw
    # #84: a later date is booked. The history gets its periods now, so the new vehicle is
    # reserved from that date and billing sees it; the space keeps its vehicle and card until
    # the daily pass applies the change on the date.
    booked = data.effective_date > tenant_today()
    periods[-1].valid_to = data.effective_date - timedelta(days=1)
    period = _period(
        allocation, data.new_vehicle_id, data.effective_date, allocation.end_date, actor
    )
    # DC-88: the request shows the change it led to from this row, not from a guess.
    period.source_request_id = data.source_request_id
    period.card_action = data.card_action
    session.add(period)
    if not booked:
        allocation.vehicle_id = data.new_vehicle_id
    try:
        session.flush()
    except IntegrityError as exc:
        # Another approval put the new vehicle on a space between the check and now.
        session.rollback()
        raise ConflictError(
            "Xe mới vừa được đăng ký chỗ khác trong khoảng ngày này. Tải lại để xem."
        ) from exc

    if not booked:
        why = f"Vehicle changed to {new_plate} from {data.effective_date.isoformat()}"
        _card_for_new_vehicle(
            session, tenant_id, allocation, card, data.card_action, actor, why, data.new_card_id
        )
    audit.record(
        tenant_id=tenant_id,
        actor=actor,
        action="book_vehicle_change" if booked else "change_vehicle",
        entity="allocation",
        entity_id=allocation.id,
        changes={
            "old_vehicle_id": old_vehicle_id,
            "new_vehicle_id": data.new_vehicle_id,
            "effective_date": data.effective_date,
            "card_action": data.card_action,
            **({"card_id": card.id} if card is not None else {}),
            **({"source_request_id": data.source_request_id} if data.source_request_id else {}),
        },
    )
    session.commit()
    return _change_read(session, tenant_id, allocation_id, data, already_saved=False)


def _card_for_new_vehicle(
    session: Session,
    tenant_id: uuid.UUID,
    allocation: Allocation,
    card: Card | None,
    card_action: str,
    actor: str,
    why: str,
    new_card_id: uuid.UUID | None = None,
) -> None:
    """The card part of a vehicle change, once `allocation.vehicle_id` is the new vehicle:
    `keep` moves the card to it; `replace` locks it and issues one from stock."""
    if card_action == "keep":
        if card is not None:
            move_card_to_vehicle(
                session, tenant_id, card.id, allocation.vehicle_id, actor, reason=why
            )
        return
    if card is not None and card.status == "active":
        lock_card(session, tenant_id, card.id, actor, reason=f"{why}; replaced by a new card")
    old_code = f" (replaces card {card.code})" if card is not None else ""
    take_card_from_stock(
        session, tenant_id, allocation, actor, card_id=new_card_id, reason=why + old_code
    )


def apply_booked_vehicle_changes(
    session: Session, tenant_id: uuid.UUID, today: date | None = None
) -> int:
    """Daily pass (#84, #51 rule): vehicle changes booked for a date that has come are
    applied: the space gets the new vehicle and the card follows the choice staff made
    (`replace` takes the lowest card in stock now; with none, the card is kept and the card
    history says so). Applied ones no longer match, so running it again changes nothing.
    Returns how many were applied."""
    today = today or tenant_today()
    rows = session.execute(
        select(Allocation, AllocationVehicle)
        .join(
            AllocationVehicle,
            and_(
                AllocationVehicle.tenant_id == Allocation.tenant_id,
                AllocationVehicle.allocation_id == Allocation.id,
            ),
        )
        .where(
            Allocation.tenant_id == tenant_id,
            Allocation.voided_at.is_(None),
            Allocation.ended_processed_at.is_(None),
            AllocationVehicle.voided_at.is_(None),
            AllocationVehicle.valid_from <= today,
            or_(AllocationVehicle.valid_to.is_(None), AllocationVehicle.valid_to >= today),
            AllocationVehicle.vehicle_id != Allocation.vehicle_id,
        )
        .order_by(AllocationVehicle.valid_from, Allocation.id)
        .with_for_update(of=Allocation)
    ).all()
    for allocation, period in rows:
        card = _current_card(session, tenant_id, allocation)
        old_vehicle_id = allocation.vehicle_id
        plate = directory.get_vehicles(session, tenant_id, [period.vehicle_id])[
            period.vehicle_id
        ].plate_raw
        allocation.vehicle_id = period.vehicle_id
        why = f"Vehicle changed to {plate} from {period.valid_from.isoformat()} (booked)"
        action = period.card_action or "keep"
        if action == "replace" and not count_cards_in_stock(session, tenant_id):
            logger.warning(
                "booked vehicle change kept the card: none in stock tenant=%s allocation=%s",
                tenant_id,
                allocation.id,
            )
            action, why = "keep", why + "; no card in stock, card kept"
        _card_for_new_vehicle(session, tenant_id, allocation, card, action, SYSTEM, why)
        audit.record(
            tenant_id=tenant_id,
            actor=SYSTEM,
            action="apply_booked_vehicle_change",
            entity="allocation",
            entity_id=allocation.id,
            changes={
                "old_vehicle_id": old_vehicle_id,
                "new_vehicle_id": period.vehicle_id,
                "effective_date": period.valid_from,
                "card_action": action,
            },
        )
    session.commit()
    return len(rows)


def cancel_booked_vehicle_change(
    session: Session, tenant_id: uuid.UUID, allocation_id: uuid.UUID, actor: str
) -> list[VehiclePeriod]:
    """Staff cancel a vehicle change booked for a later date (#84): its period is voided and
    the current vehicle keeps the space as before. Nothing else had changed yet. Commits."""
    allocation = _open_allocation(session, tenant_id, allocation_id)
    periods = _periods(session, tenant_id, allocation.id, lock=True)
    booked = _booked_period(allocation, periods)
    if booked is None:
        raise BusinessRuleError("Chỗ này không có lịch đổi xe nào đang chờ.")
    booked.voided_at = datetime.now(UTC)
    periods[-2].valid_to = allocation.end_date
    _flush(session)
    audit.record(
        tenant_id=tenant_id,
        actor=actor,
        action="cancel_booked_vehicle_change",
        entity="allocation",
        entity_id=allocation.id,
        changes={"vehicle_id": booked.vehicle_id, "effective_date": booked.valid_from},
    )
    session.commit()
    return _history(session, tenant_id, allocation.id)


def list_request_vehicle_changes(
    session: Session, tenant_id: uuid.UUID, request_id: uuid.UUID
) -> list[RequestVehicleChange]:
    """The vehicle changes staff approved from one service request (DC-88), oldest first.

    Read from the vehicle history rows `change_vehicle` saved with the request's id, so a
    change made in the admin portal (no request) is never shown on a request, and a voided
    allocation's changes count nowhere. Reads only."""
    rows = session.scalars(
        select(AllocationVehicle)
        .where(
            AllocationVehicle.tenant_id == tenant_id,
            AllocationVehicle.source_request_id == request_id,
            AllocationVehicle.voided_at.is_(None),
        )
        .order_by(AllocationVehicle.created_at, AllocationVehicle.id)
    ).all()
    changes: list[RequestVehicleChange] = []
    for row in rows:
        periods = _periods(session, tenant_id, row.allocation_id)
        index = next(i for i, p in enumerate(periods) if p.id == row.id)
        if index == 0:
            continue  # Not a change: nothing came before it (never written so).
        old_vehicle_id = periods[index - 1].vehicle_id
        summaries = _summaries(session, tenant_id, [old_vehicle_id, row.vehicle_id])
        view = _view(session, tenant_id, row.allocation_id)
        allocation = session.get(Allocation, row.allocation_id)
        changes.append(
            RequestVehicleChange(
                allocation_id=row.allocation_id,
                zone_name=view.zone_name,
                space_number=view.space_number,
                old_vehicle=summaries[old_vehicle_id],
                new_vehicle=summaries[row.vehicle_id],
                card_action=row.card_action or "keep",
                effective_date=row.valid_from,
                changed_by=row.changed_by,
                changed_at=row.created_at,
                booked=allocation is not None and _booked_period(allocation, periods) is row,
            )
        )
    return changes


def _current_card(session: Session, tenant_id: uuid.UUID, allocation: Allocation) -> Card | None:
    """The allocation's card for its current vehicle: active, else locked."""
    cards = session.scalars(
        select(Card).where(
            Card.tenant_id == tenant_id,
            Card.allocation_id == allocation.id,
            Card.vehicle_id == allocation.vehicle_id,
            Card.status.in_(("active", "locked")),
        )
    ).all()
    return next((c for c in cards if c.status == "active"), cards[0] if cards else None)


def _booked_period(
    allocation: Allocation, periods: Sequence[AllocationVehicle]
) -> AllocationVehicle | None:
    """The change booked for a later date and not applied yet: the last period is for a
    vehicle other than the allocation's current one (#84). Due ones count until the daily
    pass applies them."""
    if len(periods) > 1 and periods[-1].vehicle_id != allocation.vehicle_id:
        return periods[-1]
    return None


def _refused_vehicle(
    session: Session, tenant_id: uuid.UUID, allocation: Allocation, new: VehicleDetail | None
) -> tuple[str, str] | None:
    """Why the new vehicle can never go on this allocation's space, whatever the date: it
    belongs to someone else (a transfer) or is of another type (Adjust space). Reads only."""
    if new is None or new.id == allocation.vehicle_id:
        return None
    if new.member_id != allocation.member_id:
        holder = directory.get_members(session, tenant_id, [allocation.member_id])[
            allocation.member_id
        ]
        return (
            "other_owner",
            f"Xe {new.plate_raw} thuộc {new.member.full_name}, không phải người giữ chỗ "
            f"({holder.full_name}). Đổi sang xe của người khác là chuyển nhượng chỗ, "
            "chưa hỗ trợ.",
        )
    space, zone = session.execute(
        select(Space, Zone)
        .join(Zone, and_(Zone.tenant_id == Space.tenant_id, Zone.id == Space.zone_id))
        .where(Space.tenant_id == tenant_id, Space.id == allocation.space_id)
    ).one()
    if new.vehicle_type != zone.vehicle_type:
        return (
            "other_type",
            f"Chỗ {space.number} dành cho {_TYPE_NAMES[zone.vehicle_type]}, nhưng xe mới là "
            f"{_TYPE_NAMES[new.vehicle_type]}. Đổi loại xe là yêu cầu Điều chỉnh chỗ (US-11).",
        )
    return None


def _change_problems(
    session: Session,
    tenant_id: uuid.UUID,
    allocation: Allocation,
    new_vehicle_id: uuid.UUID | None,
    effective_date: date,
    card_action: CardAction,
    today: date,
    *,
    new_card_id: uuid.UUID | None = None,
) -> tuple[tuple[str, str] | None, list[ChangeWarning]]:
    """Why the change cannot be approved (a code and the message, first reason only), and
    the warnings staff must confirm. Reads only."""
    warnings: list[ChangeWarning] = []

    def blocked(code: str, message: str):
        return (code, message), warnings

    if allocation.voided_at is not None:
        return blocked("voided", "Đăng ký này đã bị hủy.")
    if allocation.ended_processed_at is not None or (
        allocation.end_date is not None and allocation.end_date < today
    ):
        return blocked("ended", "Đăng ký này đã kết thúc, không đổi xe được.")
    new = directory.get_vehicle(session, tenant_id, new_vehicle_id) if new_vehicle_id else None
    # #84: another owner's or another type's vehicle can never go on this space, whatever
    # the date: say so first, so staff send that reason instead of asking about the date.
    refused = _refused_vehicle(session, tenant_id, allocation, new)
    if refused is not None:
        return blocked(*refused)
    # #51 rule, decided on #84 (staging request #53): a future effective date is booked now
    # and the daily pass applies it on that date. One booked change at a time.
    periods = _periods(session, tenant_id, allocation.id)
    booked = _booked_period(allocation, periods)
    if booked is not None:
        plate = directory.get_vehicles(session, tenant_id, [booked.vehicle_id])[
            booked.vehicle_id
        ].plate_raw
        return blocked(
            "booked",
            f"Đã hẹn đổi sang xe {plate} từ ngày {booked.valid_from:%d/%m/%Y}. Hủy lịch hẹn "
            "đó trước khi đổi sang xe khác.",
        )
    current_from = periods[-1].valid_from if periods else allocation.start_date
    if effective_date <= current_from:
        return blocked(
            "before_current",
            f"Ngày hiệu lực phải sau ngày {current_from:%d/%m/%Y}, ngày xe hiện tại bắt đầu "
            "dùng chỗ này. Nếu đăng ký sai xe ngay từ đầu, hãy hủy đăng ký và duyệt lại.",
        )
    if new is None:
        return blocked(
            "vehicle_not_found",
            "Biển số mới chưa có trong Danh bạ. Tạo xe trước (cùng chủ xe với đăng ký).",
        )
    if new.id == allocation.vehicle_id:
        return blocked("same_vehicle", "Xe này đang dùng chỗ này rồi.")
    if new.deactivated_at or new.member.deactivated_at or new.company.deactivated_at:
        return blocked("inactive", "Xe mới, chủ xe hoặc công ty đã ngưng dùng.")
    # The allocations constraint covers the new vehicle over the whole allocation, the
    # history one from the effective date; check both so staff see a clear reason.
    taken = _other_space_of(session, tenant_id, new.id, allocation)
    if taken is not None or _vehicle_busy(
        session, tenant_id, new.id, effective_date, allocation.end_date, ignore=allocation.id
    ):
        where = f" (chỗ {taken})" if taken else ""
        return blocked(
            "vehicle_busy",
            f"Xe {new.plate_raw} đang có chỗ đậu khác{where} trong khoảng ngày này.",
        )
    if card_action == "replace" and effective_date > today:
        # Booked: the card comes from stock on the effective date, the lowest one then.
        if new_card_id is not None:
            return blocked(
                "card_on_date",
                "Đổi xe đã hẹn ngày lấy thẻ trong kho vào đúng ngày đó: không chọn thẻ trước.",
            )
    elif card_action == "replace":
        if new_card_id is not None:
            in_stock = session.scalar(
                select(
                    exists().where(
                        Card.tenant_id == tenant_id,
                        Card.id == new_card_id,
                        Card.status == "in_stock",
                    )
                )
            )
            if not in_stock:
                return blocked(
                    "card_not_in_stock", "Thẻ đã chọn không còn trong kho. Chọn thẻ khác."
                )
        elif not count_cards_in_stock(session, tenant_id):
            return blocked(
                "no_stock",
                "Hết thẻ trong kho nên không thay thẻ được. Chọn giữ thẻ cũ, hoặc nhập thêm thẻ.",
            )
    if effective_date < today:
        warnings.append(
            ChangeWarning(
                code="past_date",
                message=f"Ngày hiệu lực {effective_date:%d/%m/%Y} đã qua. Kiểm tra lại với "
                "khách rồi xác nhận.",
            )
        )
    if not new.plate_verified:
        warnings.append(
            ChangeWarning(
                code="unverified_plate",
                message=f"Biển số {new.plate_raw} không đúng định dạng biển Việt Nam (chưa xác "
                "minh). Kiểm tra lại rồi xác nhận.",
            )
        )
    return None, warnings


def _other_space_of(
    session: Session, tenant_id: uuid.UUID, vehicle_id: uuid.UUID, allocation: Allocation
) -> str | None:
    """The space number of another allocation of the vehicle that overlaps this one."""
    conditions = [
        Allocation.tenant_id == tenant_id,
        Allocation.vehicle_id == vehicle_id,
        Allocation.id != allocation.id,
        Allocation.voided_at.is_(None),
        or_(Allocation.end_date.is_(None), Allocation.end_date >= allocation.start_date),
    ]
    if allocation.end_date is not None:
        conditions.append(Allocation.start_date <= allocation.end_date)
    return session.scalar(
        select(Space.number)
        .join(
            Allocation,
            and_(Allocation.tenant_id == Space.tenant_id, Allocation.space_id == Space.id),
        )
        .where(*conditions)
        .limit(1)
    )


def _summaries(session: Session, tenant_id: uuid.UUID, ids) -> dict[uuid.UUID, VehicleSummary]:
    vehicles = directory.get_vehicles(session, tenant_id, (i for i in ids if i is not None))
    members = directory.get_members(session, tenant_id, (v.member_id for v in vehicles.values()))
    return {
        v.id: VehicleSummary(
            vehicle_id=v.id,
            vehicle_type=v.vehicle_type,
            plate=v.plate_raw,
            plate_verified=v.plate_verified,
            brand_model=v.brand_model,
            member_id=v.member_id,
            member_name=members[v.member_id].full_name,
            active=v.deactivated_at is None,
        )
        for v in vehicles.values()
    }


def _history(
    session: Session, tenant_id: uuid.UUID, allocation_id: uuid.UUID
) -> list[VehiclePeriod]:
    periods = _periods(session, tenant_id, allocation_id)
    vehicles = directory.get_vehicles(session, tenant_id, (p.vehicle_id for p in periods))
    allocation = session.get(Allocation, allocation_id)
    booked = _booked_period(allocation, periods) if allocation is not None else None
    return [
        VehiclePeriod(
            id=p.id,
            vehicle_id=p.vehicle_id,
            plate=vehicles[p.vehicle_id].plate_raw,
            brand_model=vehicles[p.vehicle_id].brand_model,
            valid_from=p.valid_from,
            valid_to=p.valid_to,
            changed_by=p.changed_by,
            changed_at=p.created_at,
            booked=p is booked,
        )
        for p in periods
    ]


def _change_read(
    session: Session,
    tenant_id: uuid.UUID,
    allocation_id: uuid.UUID,
    data: VehicleChange,
    *,
    already_saved: bool,
) -> VehicleChangeRead:
    allocation = _allocations(session, tenant_id, [allocation_id])[allocation_id]
    history = _history(session, tenant_id, allocation_id)
    # The vehicle of the period just before the one that starts on the effective date.
    index = next(i for i, p in enumerate(history) if p.valid_from == data.effective_date)
    old_vehicle_id = history[index - 1].vehicle_id
    new_vehicle_id = history[index].vehicle_id
    booked = history[index].booked
    summaries = _summaries(session, tenant_id, [old_vehicle_id, new_vehicle_id])
    cards = session.scalars(
        select(Card).where(Card.tenant_id == tenant_id, Card.allocation_id == allocation_id)
    ).all()
    reads = {c.id: c for c in _card_reads(session, tenant_id, cards)}
    current = next(
        (
            reads[c.id]
            for c in cards
            if c.status in ("active", "locked") and c.vehicle_id == allocation.vehicle_id
        ),
        None,
    )
    locked_old = next(
        (reads[c.id] for c in cards if c.status == "locked" and c.vehicle_id == old_vehicle_id),
        None,
    )
    if booked:
        # Nothing moved yet: the card on the space now is the one kept, or locked on the date.
        kept = current if data.card_action == "keep" else None
        locked, new = (current if data.card_action == "replace" else None), None
    elif data.card_action == "keep":
        kept, locked, new = current, None, None
    else:
        kept, locked, new = None, locked_old, current
    view = _view(session, tenant_id, allocation_id)
    drafts = _change_drafts(
        session,
        tenant_id,
        allocation,
        view,
        summaries[old_vehicle_id],
        summaries[new_vehicle_id],
        data.effective_date,
        kept_code=kept.code if kept else None,
        locked_code=locked.code if locked else None,
        new_code=new.code if new else None,
        booked=booked,
    )
    return VehicleChangeRead(
        allocation=view,
        old_vehicle=summaries[old_vehicle_id],
        new_vehicle=summaries[new_vehicle_id],
        booked=booked,
        effective_date=data.effective_date,
        card_action=data.card_action,
        kept_card=kept,
        locked_card=locked,
        new_card=new,
        history=history,
        already_saved=already_saved,
        drafts=drafts,
    )


def _change_drafts(
    session: Session,
    tenant_id: uuid.UUID,
    allocation: Allocation,
    view: ParkedVehicle,
    old_vehicle: VehicleSummary,
    new_vehicle: VehicleSummary,
    effective_date: date,
    *,
    kept_code: str | None,
    locked_code: str | None,
    new_code: str | None,
    booked: bool = False,
) -> list[ConfirmationDraft]:
    """The confirmation of a vehicle change in both languages, the holder's first: from the
    saved change, or (#94) from the preview, so staff see what is sent before approving."""
    member = directory.get_members(session, tenant_id, [allocation.member_id])[allocation.member_id]
    company = directory.get_companies(session, tenant_id, [allocation.company_id])[
        allocation.company_id
    ]
    language: Language = next(
        (lang for lang in (member.language, company.language) if lang in ("vi", "en")), "vi"
    )
    facts = _ChangeFacts(
        member_name=new_vehicle.member_name,  # the owner named in the text, not the greeting
        zone_name=view.zone_name,
        space_number=view.space_number,
        old_plate=old_vehicle.plate,
        new_plate=new_vehicle.plate,
        new_brand_model=new_vehicle.brand_model,
        effective_date=effective_date,
        kept_code=kept_code,
        locked_code=locked_code,
        new_code=new_code,
        booked=booked,
    )
    other: Language = "en" if language == "vi" else "vi"
    return [vehicle_change_draft(facts, language), vehicle_change_draft(facts, other)]


class _ChangeFacts(NamedTuple):
    member_name: str
    zone_name: str
    space_number: str
    old_plate: str
    new_plate: str
    new_brand_model: str | None
    effective_date: date
    kept_code: str | None
    locked_code: str | None
    new_code: str | None
    # #84: booked for a later date; the card moves, or is replaced, on that date.
    booked: bool = False


def vehicle_change_draft(facts: _ChangeFacts, language: Language) -> ConfirmationDraft:
    """The confirmation reply for staff to check and send (US-10, US-04).

    Plates, dates and card codes come from the saved change; nothing is written by the AI.
    The monthly fee is unchanged: the allocation goes on and the vehicle type is the same.
    """
    day = facts.effective_date
    vehicle = facts.new_plate + (f" ({facts.new_brand_model})" if facts.new_brand_model else "")
    if facts.booked:
        return _booked_change_draft(facts, language, vehicle)
    if language == "vi":
        if facts.kept_code:
            card = f"Thẻ xe {facts.kept_code} tiếp tục dùng cho xe mới."
        elif facts.new_code and facts.locked_code:
            card = (
                f"Thẻ cũ {facts.locked_code} đã bị khóa. Thẻ mới của xe là {facts.new_code}, "
                "vui lòng nhận thẻ tại quầy quản lý."
            )
        elif facts.new_code:
            card = f"Thẻ xe mới là {facts.new_code}, vui lòng nhận thẻ tại quầy quản lý."
        else:
            card = ""
        body = (
            f"{GENERIC_GREETING['vi']}\n\n"
            f"Ban quản lý đã cập nhật chỗ đậu {facts.space_number} ({facts.zone_name}): từ ngày "
            f"{day:%d/%m/%Y}, xe {vehicle} (chủ xe: {facts.member_name}) thay cho xe "
            f"{facts.old_plate}."
            + (f" {card}" if card else "")
            + "\n\nPhí giữ xe hằng tháng không thay đổi.\n\n"
            "Trân trọng,\nBan quản lý BeBee"
        )
        return ConfirmationDraft(
            language="vi", subject=f"Xác nhận đổi xe cho chỗ {facts.space_number}", body=body
        )
    if facts.kept_code:
        card = f"Parking card {facts.kept_code} now works for the new vehicle."
    elif facts.new_code and facts.locked_code:
        card = (
            f"The old card {facts.locked_code} is locked. Your new card is {facts.new_code}; "
            "please collect it at the management desk."
        )
    elif facts.new_code:
        card = f"Your new card is {facts.new_code}; please collect it at the management desk."
    else:
        card = ""
    body = (
        f"{GENERIC_GREETING['en']}\n\n"
        f"We have updated parking space {facts.space_number} ({facts.zone_name}): from "
        f"{day.day} {_MONTHS_EN[day.month - 1]} {day.year}, vehicle {vehicle} "
        f"(owner: {facts.member_name}) replaces vehicle {facts.old_plate}."
        + (f" {card}" if card else "")
        + "\n\nYour monthly parking fee does not change.\n\n"
        "Best regards,\nBeBee Building Management"
    )
    return ConfirmationDraft(
        language="en",
        subject=f"Vehicle change confirmed for space {facts.space_number}",
        body=body,
    )


def _booked_change_draft(facts: _ChangeFacts, language: Language, vehicle: str):
    """The confirmation of a change booked for a later date (#84): what happens on that
    date. The new card's code is not known yet: it comes from stock on the day."""
    day = facts.effective_date
    if language == "vi":
        if facts.kept_code:
            card = f"Thẻ xe {facts.kept_code} sẽ dùng cho xe mới từ ngày đó."
        elif facts.locked_code:
            card = (
                f"Từ ngày đó, thẻ cũ {facts.locked_code} sẽ bị khóa và xe mới được cấp thẻ mới; "
                "vui lòng nhận thẻ tại quầy quản lý từ ngày đó."
            )
        else:
            card = ""
        body = (
            f"Kính gửi anh/chị {facts.member_name},\n\n"
            f"Ban quản lý đã ghi nhận đổi xe cho chỗ đậu {facts.space_number} "
            f"({facts.zone_name}): từ ngày {day:%d/%m/%Y}, xe {vehicle} sẽ thay cho xe "
            f"{facts.old_plate}. Đến ngày đó, xe {facts.old_plate} vẫn dùng chỗ này."
            + (f" {card}" if card else "")
            + "\n\nPhí giữ xe hằng tháng không thay đổi.\n\n"
            "Trân trọng,\nBan quản lý BeBee"
        )
        return ConfirmationDraft(
            language="vi", subject=f"Xác nhận lịch đổi xe cho chỗ {facts.space_number}", body=body
        )
    if facts.kept_code:
        card = f"Parking card {facts.kept_code} will work for the new vehicle from that day."
    elif facts.locked_code:
        card = (
            f"From that day the old card {facts.locked_code} will be locked and the new vehicle "
            "gets a new card; please collect it at the management desk from that day."
        )
    else:
        card = ""
    when = f"{day.day} {_MONTHS_EN[day.month - 1]} {day.year}"
    body = (
        f"Dear {facts.member_name},\n\n"
        f"We have scheduled the vehicle change for parking space {facts.space_number} "
        f"({facts.zone_name}): from {when}, vehicle {vehicle} will replace vehicle "
        f"{facts.old_plate}. Until then, {facts.old_plate} keeps using the space."
        + (f" {card}" if card else "")
        + "\n\nYour monthly parking fee does not change.\n\n"
        "Best regards,\nBeBee Building Management"
    )
    return ConfirmationDraft(
        language="en",
        subject=f"Vehicle change scheduled for space {facts.space_number}",
        body=body,
    )


# ---------------------------------------------------------------------------
# Space type swap (US-11)
# ---------------------------------------------------------------------------


def _waitlist_read(
    session: Session, tenant_id: uuid.UUID, entry: WaitlistEntry
) -> WaitlistEntryRead:
    """The entry with its place in the queue (rank among 'waiting' and 'offered' entries of
    the same type by `(queued_at, id)`, from 1); None once it has left the queue."""
    read = WaitlistEntryRead.model_validate(entry)
    if entry.status not in WAITLIST_ACTIVE:
        return read
    ahead = session.scalar(
        select(func.count()).select_from(
            _queue(tenant_id, entry.vehicle_type)
            .where(
                or_(
                    WaitlistEntry.queued_at < entry.queued_at,
                    and_(
                        WaitlistEntry.queued_at == entry.queued_at,
                        WaitlistEntry.id < entry.id,
                    ),
                )
            )
            .subquery()
        )
    )
    return read.model_copy(update={"position": (ahead or 0) + 1})


def _swap_draft(
    old: ParkedVehicle,
    new: ParkedVehicle,
    effective_date: date,
    language: Language,
) -> ConfirmationDraft:
    """Confirmation draft informing the customer of their approved space-type swap."""
    day = effective_date
    old_type = _TYPE_NAMES[old.vehicle_type]
    new_type = _TYPE_NAMES[new.vehicle_type]
    if language == "vi":
        body = (
            f"{GENERIC_GREETING['vi']}\n\n"
            f"Ban quản lý đã duyệt đổi chỗ đậu cho {old_type} {old.plate} "
            f"(chủ xe: {old.member_name}) sang "
            f"chỗ {new.space_number} ({new.zone_name}) dành cho {new_type}, "
            f"hiệu lực từ ngày {day:%d/%m/%Y}.\n\n"
            f"Chỗ cũ: {old.space_number} ({old.zone_name}) — kết thúc ngày "
            f"{(day - timedelta(days=1)):%d/%m/%Y}.\n"
            f"Chỗ mới: {new.space_number} ({new.zone_name}) — bắt đầu từ ngày {day:%d/%m/%Y}.\n\n"
            "Trân trọng,\nBan quản lý BeBee"
        )
        return ConfirmationDraft(
            language="vi",
            subject=f"Đã duyệt đổi chỗ sang {new_type} cho xe {old.plate}",
            body=body,
        )
    old_type_en = "scooter" if old.vehicle_type == "scooter" else "car"
    new_type_en = "scooter" if new.vehicle_type == "scooter" else "car"
    body = (
        f"{GENERIC_GREETING['en']}\n\n"
        f"We have approved your request to change parking space type for vehicle {old.plate} "
        f"(owner: {old.member_name}) from {old_type_en} to {new_type_en}, effective {day.day} "
        f"{_MONTHS_EN[day.month - 1]} {day.year}.\n\n"
        f"Old space: {old.space_number} ({old.zone_name}) — ended "
        f"{(day - timedelta(days=1)).day} {_MONTHS_EN[(day - timedelta(days=1)).month - 1]} "
        f"{(day - timedelta(days=1)).year}.\n"
        f"New space: {new.space_number} ({new.zone_name}) — from "
        f"{day.day} {_MONTHS_EN[day.month - 1]} {day.year}.\n\n"
        "Best regards,\nBeBee Building Management"
    )
    return ConfirmationDraft(
        language="en",
        subject=f"Space type change approved for vehicle {old.plate}",
        body=body,
    )


def _waitlist_draft(
    member_name: str,
    plate: str,
    vehicle_type: str,
    position: int,
    language: Language,
) -> ConfirmationDraft:
    """Draft informing the customer they have been added to the swap waitlist."""
    type_vi = _TYPE_NAMES[vehicle_type]
    if language == "vi":
        body = (
            f"Kính gửi anh/chị {member_name},\n\n"
            f"Hiện tại không còn chỗ trống cho {type_vi}. "
            f"Xe {plate} đã được đưa vào danh sách chờ (vị trí #{position}). "
            "Chúng tôi sẽ liên hệ khi có chỗ trống.\n\n"
            "Trân trọng,\nBan quản lý BeBee"
        )
        return ConfirmationDraft(
            language="vi",
            subject=f"Danh sách chờ chỗ {type_vi} cho xe {plate}",
            body=body,
        )
    type_en = "scooter" if vehicle_type == "scooter" else "car"
    body = (
        f"Dear {member_name},\n\n"
        f"There are no {type_en} spaces available at this time. "
        f"Vehicle {plate} has been added to the waitlist (position #{position}). "
        "We will contact you when a space becomes available.\n\n"
        "Best regards,\nBeBee Building Management"
    )
    return ConfirmationDraft(
        language="en",
        subject=f"Waitlist for {type_en} space — vehicle {plate}",
        body=body,
    )


# Space type swap (US-11, #52)
#
# Workflow:
# 1. `preview_swap`: for the allocation and the new vehicle type, staff see the free spaces
#    of that type from the effective date (US-05's check), whether the company's lease
#    limit allows it, the card and the cards in stock, and any open swap waitlist entry.
#    `preview_swap_confirmation` gives the confirmation for the space staff pick.
# 2a. A space is free: `swap_allocation` ends the current allocation the day before the
#    effective date (end_reason 'swapped') and starts a new one on the chosen space for the
#    holder's vehicle of the new type, in one transaction. Two allocations, because the rate
#    changes on that date (billing reads both). The card is replaced by default (a new
#    zone) or kept and moved. An open swap waitlist entry for the allocation is closed as
#    'allocated'.
# 2b. None is free: `join_swap_waitlist` queues the holder for the new type; they keep their
#    space until a swap is approved. `withdraw_waitlist_entry` takes the entry out again.
# The freed old space is offered to its own queue by US-09 (not built yet), which reads
# the allocation that ended with reason 'swapped'.
# Decisions: docs/decisions/DC-52-us-11-adjust-space.md.


def _open_swap_entry(
    session: Session, tenant_id: uuid.UUID, allocation_id: uuid.UUID
) -> WaitlistEntry | None:
    """The holder's active swap waitlist entry for this allocation, if any."""
    return session.scalar(
        select(WaitlistEntry)
        .where(
            WaitlistEntry.tenant_id == tenant_id,
            WaitlistEntry.swap_from_allocation_id == allocation_id,
            WaitlistEntry.kind == "swap",
            WaitlistEntry.status.in_(WAITLIST_ACTIVE),
        )
        .order_by(WaitlistEntry.queued_at)
        .limit(1)
    )


def _limit_reason(
    session: Session, tenant_id: uuid.UUID, allocation: Allocation, vehicle_type: str, start: date
) -> str | None:
    """Why the company's lease limit refuses a space of `vehicle_type` from `start`; None
    when it allows it. Read only: approval checks again with the company row locked."""
    company = directory.get_companies(session, tenant_id, [allocation.company_id])[
        allocation.company_id
    ]
    try:
        _check_space_limit(session, tenant_id, company, vehicle_type, start, None)
    except BusinessRuleError as exc:
        return str(exc)
    return None


def preview_swap(
    session: Session,
    tenant_id: uuid.UUID,
    allocation_id: uuid.UUID,
    new_vehicle_type: VehicleType,
    effective_date: date,
) -> SwapPreview:
    """What a swap would find, for the review screen (workflow step 1). Saves nothing."""
    allocation = session.scalar(
        select(Allocation).where(Allocation.tenant_id == tenant_id, Allocation.id == allocation_id)
    )
    if allocation is None or allocation.voided_at is not None:
        raise NotFoundError("Không tìm thấy đăng ký.")
    new_vehicle_type = VehicleType(new_vehicle_type)
    card = _current_card(session, tenant_id, allocation)
    waiting = _open_swap_entry(session, tenant_id, allocation.id)
    return SwapPreview(
        allocation=_view(session, tenant_id, allocation.id),
        new_vehicle_type=new_vehicle_type,
        effective_date=effective_date,
        availability=check_availability(session, tenant_id, new_vehicle_type, effective_date),
        limit_reason=_limit_reason(
            session, tenant_id, allocation, new_vehicle_type.value, effective_date
        ),
        current_card=card.code if card else None,
        in_stock=count_cards_in_stock(session, tenant_id),
        waiting=_waitlist_read(session, tenant_id, waiting) if waiting else None,
    )


def preview_swap_confirmation(
    session: Session,
    tenant_id: uuid.UUID,
    allocation_id: uuid.UUID,
    new_vehicle_type: VehicleType,
    effective_date: date,
    space_id: uuid.UUID,
) -> list[ConfirmationDraft]:
    """The confirmation approving a swap onto `space_id` would send, the customer's language
    first, built by the same code as the swap's. Saves nothing and checks only that the space
    is of the new type: approval checks everything again."""
    allocation = session.scalar(
        select(Allocation).where(Allocation.tenant_id == tenant_id, Allocation.id == allocation_id)
    )
    if allocation is None or allocation.voided_at is not None:
        raise NotFoundError("Không tìm thấy đăng ký.")
    row = session.execute(
        select(Space, Zone)
        .join(Zone, and_(Zone.tenant_id == Space.tenant_id, Zone.id == Space.zone_id))
        .where(Space.tenant_id == tenant_id, Space.id == space_id)
    ).first()
    if row is None:
        raise NotFoundError("Không tìm thấy chỗ đậu mới.")
    space, zone = row
    new_vehicle_type = VehicleType(new_vehicle_type)
    if zone.vehicle_type != new_vehicle_type.value:
        raise BusinessRuleError(
            f"Chỗ {space.number} dành cho {_TYPE_NAMES[zone.vehicle_type]}, "
            f"không phải {_TYPE_NAMES[new_vehicle_type.value]}."
        )
    old = _view(session, tenant_id, allocation.id)
    new = old.model_copy(
        update={
            "vehicle_type": new_vehicle_type,
            "space_id": space.id,
            "space_number": space.number,
            "zone_name": zone.name,
        }
    )
    languages = _customer_languages(session, tenant_id, allocation)
    return [_swap_draft(old, new, effective_date, lang) for lang in languages]


def swap_allocation(
    session: Session,
    tenant_id: uuid.UUID,
    allocation_id: uuid.UUID,
    data: SwapRequest,
    actor: str,
) -> SwapResult:
    """Approve a space-type swap: end the current allocation and start a new one.

    The old allocation ends on `effective_date - 1 day` (end_reason='swapped');
    the new one starts on `effective_date` on the chosen space of the new type.
    Both are written in one transaction. Card handling follows `data.card_action`:
    'keep' moves the existing card to the new allocation's vehicle;
    'replace' locks the old card and issues a new one from stock.

    The old space is offered to its queue when the old allocation's end is processed
    (now, when it ended yesterday or earlier; otherwise by the daily pass). A new space held
    for the waitlist (US-09) can only be taken by the swap entry it is held for; the swap
    entry for this allocation and type leaves the queue as `allocated`.
    """
    old_allocation = _open_allocation(session, tenant_id, allocation_id)
    if old_allocation.ended_processed_at is not None:
        raise BusinessRuleError("Đăng ký này đã kết thúc.")
    new_type = data.new_vehicle_type.value

    # Dates: the old space keeps at least one day, and the swap falls inside the allocation.
    if data.effective_date <= old_allocation.start_date:
        raise BusinessRuleError(
            "Ngày hiệu lực phải sau ngày bắt đầu của đăng ký "
            f"({old_allocation.start_date:%d/%m/%Y}). Nếu duyệt nhầm loại chỗ ngay từ đầu, "
            "hãy hủy đăng ký và duyệt lại."
        )
    if old_allocation.end_date is not None and data.effective_date > old_allocation.end_date:
        raise BusinessRuleError(
            f"Đăng ký kết thúc ngày {old_allocation.end_date:%d/%m/%Y}, "
            "nên ngày hiệu lực phải trước ngày đó."
        )
    today = tenant_today()
    if data.effective_date < today and not data.confirm_past_date:
        raise ConfirmationRequiredError(
            f"Ngày hiệu lực {data.effective_date:%d/%m/%Y} đã qua. Kiểm tra lại với khách "
            "rồi xác nhận."
        )
    earliest = earliest_start_date(today)
    if today <= data.effective_date < earliest and not data.confirm_short_notice:
        raise ConfirmationRequiredError(
            "Thẻ xe cần đăng ký trước 1 ngày, nên ngày hiệu lực sớm nhất là "
            f"{earliest:%d/%m/%Y}. Xác nhận nếu vẫn muốn duyệt."
        )

    # The vehicle on the new space: the holder's own, active, of the new type (decision 1).
    vehicle = directory.get_vehicle(session, tenant_id, data.new_vehicle_id)
    if vehicle is None:
        raise NotFoundError("Không tìm thấy xe mới. Tạo xe trong Danh bạ trước.")
    if vehicle.deactivated_at or vehicle.member.deactivated_at or vehicle.company.deactivated_at:
        raise BusinessRuleError("Xe mới, chủ xe hoặc công ty đã ngưng dùng.")
    if vehicle.member_id != old_allocation.member_id:
        raise BusinessRuleError(
            f"Xe {vehicle.plate_raw} không thuộc người giữ chỗ. Đổi chỗ chỉ dùng xe của "
            "chính người giữ chỗ."
        )
    if vehicle.vehicle_type != new_type:
        raise BusinessRuleError(
            f"Xe {vehicle.plate_raw} là {_TYPE_NAMES[vehicle.vehicle_type]}, "
            f"không phải {_TYPE_NAMES[new_type]}."
        )
    if vehicle.id != old_allocation.vehicle_id and (
        _overlaps(
            session, tenant_id, Allocation.vehicle_id == vehicle.id, data.effective_date, None
        )
        or _vehicle_busy(session, tenant_id, vehicle.id, data.effective_date, None)
    ):
        raise ConflictError(f"Xe {vehicle.plate_raw} đang có chỗ đậu khác từ ngày này.")

    # The new space: of the new type, active, free from the effective date.
    row = session.execute(
        select(Space, Zone)
        .join(Zone, and_(Zone.tenant_id == Space.tenant_id, Zone.id == Space.zone_id))
        .where(Space.tenant_id == tenant_id, Space.id == data.space_id)
        .with_for_update(of=Space)
    ).first()
    if row is None:
        raise NotFoundError("Không tìm thấy chỗ đậu mới.")
    space, zone = row
    if zone.vehicle_type != new_type:
        raise BusinessRuleError(
            f"Chỗ {space.number} dành cho {_TYPE_NAMES[zone.vehicle_type]}, "
            f"không phải {_TYPE_NAMES[new_type]}."
        )
    if space.status != "active" or zone.status != "active":
        raise BusinessRuleError(f"Chỗ {space.number} đang tạm ngưng sử dụng.")
    hold = _active_hold(session, tenant_id, SpaceHold.space_id == space.id, lock=True)
    if hold is not None:
        held_for = (
            session.get(WaitlistEntry, hold.waitlist_entry_id) if hold.waitlist_entry_id else None
        )
        if held_for is None or held_for.swap_from_allocation_id != old_allocation.id:
            raise BusinessRuleError(_held_for_queue(space.number, hold))
    if _overlaps(session, tenant_id, Allocation.space_id == space.id, data.effective_date, None):
        raise ConflictError(
            f"Chỗ {space.number} đã có đăng ký từ ngày {data.effective_date:%d/%m/%Y}."
            + _next_free_hint(session, tenant_id, new_type, data.effective_date, space.id)
        )

    # The company's lease limit for the new type, as on any approval (decision 4). The old
    # allocation ends before the new one starts, so it never counts with it.
    company = directory.get_companies(session, tenant_id, [old_allocation.company_id])[
        old_allocation.company_id
    ]
    _check_space_limit(session, tenant_id, company, new_type, data.effective_date, None)

    # Card: refuse a replacement with an empty stock before anything changes.
    card = _current_card(session, tenant_id, old_allocation)
    if data.card_action == "replace" and data.new_card_id is None:
        if not count_cards_in_stock(session, tenant_id):
            raise BusinessRuleError(
                "Hết thẻ trong kho nên không thay thẻ được. Chọn giữ thẻ cũ, hoặc nhập thêm thẻ."
            )

    # End the old allocation the day before; its vehicle history ends with it.
    end_old = data.effective_date - timedelta(days=1)
    periods = _periods(session, tenant_id, old_allocation.id, lock=True)
    _fit_periods(session, tenant_id, old_allocation, periods, old_allocation.start_date, end_old)
    old_allocation.end_date = end_old
    old_allocation.end_reason = "swapped"
    _flush_or_conflict(session)

    # Start the new allocation on the new space, with its first vehicle history row.
    new_allocation = Allocation(
        tenant_id=tenant_id,
        space_id=space.id,
        member_id=old_allocation.member_id,
        vehicle_id=vehicle.id,
        company_id=old_allocation.company_id,
        start_date=data.effective_date,
        end_date=None,
        source_request_id=data.source_request_id,
        approved_by=actor,
        approved_at=datetime.now(UTC),
        created_by=actor,
    )
    session.add(new_allocation)
    try:
        _flush_or_conflict(session)
        session.add(_period(new_allocation, vehicle.id, data.effective_date, None, actor))
        _flush_or_conflict(session)
    except ConflictError as exc:
        hint = _next_free_hint(session, tenant_id, new_type, data.effective_date)
        raise ConflictError(f"{exc}{hint}") from exc

    # Card, before the old allocation's end is processed (which would lock it there).
    why = f"Space swapped to {space.number} from {data.effective_date.isoformat()}"
    if card is not None and data.card_action == "keep":
        # The same card moves to the new allocation and vehicle, with an event and audit.
        card.allocation_id = new_allocation.id
        card.vehicle_id = vehicle.id
        _record_card_event(session, card, card.status, "move_allocation", why, actor)
        session.flush()
    elif data.card_action == "replace":
        if card is not None and card.status == "active":
            lock_card(session, tenant_id, card.id, actor, reason=f"{why}; replaced")
        take_card_from_stock(
            session, tenant_id, new_allocation, actor, card_id=data.new_card_id, reason=why
        )

    # An end date already past runs the "allocation ended" handling now (US-12 card part).
    if end_old < today:
        _process_ended(session, tenant_id, old_allocation, actor)
    _flush_or_conflict(session)

    # A space held for this swap entry (US-09) becomes the new allocation, and the swap the
    # holder waited for has happened: their entry for the new type leaves the queue.
    if hold is not None:
        _convert_hold(session, tenant_id, hold, new_allocation.id, actor)
    swap_entry = session.scalar(
        select(WaitlistEntry)
        .where(
            WaitlistEntry.tenant_id == tenant_id,
            WaitlistEntry.kind == "swap",
            WaitlistEntry.swap_from_allocation_id == old_allocation.id,
            WaitlistEntry.vehicle_type == data.new_vehicle_type.value,
            WaitlistEntry.status.in_(WAITLIST_ACTIVE),
        )
        .with_for_update()
    )
    if swap_entry is not None:
        _leave(session, tenant_id, swap_entry, "allocated", None, actor)
    audit.record(
        tenant_id=tenant_id,
        actor=actor,
        action="swap_allocation",
        entity="allocation",
        entity_id=old_allocation.id,
        changes={
            "new_allocation_id": new_allocation.id,
            "new_space_id": space.id,
            "new_vehicle_id": vehicle.id,
            "effective_date": data.effective_date,
            "card_action": data.card_action,
            **({"source_request_id": data.source_request_id} if data.source_request_id else {}),
        },
    )
    session.commit()

    old_view = _view(session, tenant_id, old_allocation.id)
    new_view = _view(session, tenant_id, new_allocation.id)
    languages = _customer_languages(session, tenant_id, old_allocation)
    drafts = [_swap_draft(old_view, new_view, data.effective_date, lang) for lang in languages]
    return SwapResult(old_allocation=old_view, new_allocation=new_view, drafts=drafts)


def _customer_languages(
    session: Session, tenant_id: uuid.UUID, allocation: Allocation
) -> tuple[Language, Language]:
    """The customer's language first (member's, else company's, else Vietnamese), as US-23."""
    member = directory.get_members(session, tenant_id, [allocation.member_id])[allocation.member_id]
    company = directory.get_companies(session, tenant_id, [allocation.company_id])[
        allocation.company_id
    ]
    first = next(
        (lang for lang in (member.language, company.language) if lang in ("vi", "en")), "vi"
    )
    return (first, "en" if first == "vi" else "vi")


def join_swap_waitlist(
    session: Session,
    tenant_id: uuid.UUID,
    allocation_id: uuid.UUID,
    data: SwapWaitlistRequest,
    actor: str,
) -> SwapWaitlistResult:
    """Queue the holder for a space of the new type; they keep their space (step 2b).

    Asking twice returns the open entry. The entry records the vehicle of the new type when
    it is known (decision 1); otherwise it stays empty until the swap is approved.
    """
    allocation = _open_allocation(session, tenant_id, allocation_id)
    if allocation.ended_processed_at is not None:
        raise BusinessRuleError("Đăng ký này đã kết thúc.")
    new_type = data.new_vehicle_type.value

    vehicle = None
    if data.new_vehicle_id is not None:
        vehicle = directory.get_vehicle(session, tenant_id, data.new_vehicle_id)
        if vehicle is None or vehicle.member_id != allocation.member_id:
            raise BusinessRuleError("Xe mới phải là xe của người giữ chỗ.")
        if vehicle.vehicle_type != new_type:
            raise BusinessRuleError(
                f"Xe {vehicle.plate_raw} là {_TYPE_NAMES[vehicle.vehicle_type]}, "
                f"không phải {_TYPE_NAMES[new_type]}."
            )

    existing = _open_swap_entry(session, tenant_id, allocation_id)
    if existing is not None and existing.vehicle_type == new_type:
        entry = existing
    else:
        entry = WaitlistEntry(
            tenant_id=tenant_id,
            member_id=allocation.member_id,
            vehicle_type=new_type,
            vehicle_id=vehicle.id if vehicle else None,
            plate=vehicle.plate if vehicle else None,
            company_id=allocation.company_id,
            request_id=data.source_request_id,
            kind="swap",
            swap_from_allocation_id=allocation_id,
            # The clock, not the transaction start, so two joins keep their order.
            queued_at=datetime.now(UTC),
            status="waiting",
            created_by=actor,
        )
        session.add(entry)
        session.flush()
        audit.record(
            tenant_id=tenant_id,
            actor=actor,
            action="join_swap_waitlist",
            entity="waitlist_entry",
            entity_id=entry.id,
            changes={
                "allocation_id": allocation_id,
                "new_vehicle_type": new_type,
                **({"source_request_id": data.source_request_id} if data.source_request_id else {}),
            },
        )
        session.commit()
    entry_read = _waitlist_read(session, tenant_id, entry)

    kept = _view(session, tenant_id, allocation_id)
    position = entry_read.position or 1
    drafts = [
        _waitlist_draft(kept.member_name, kept.plate, new_type, position, lang)
        for lang in _customer_languages(session, tenant_id, allocation)
    ]
    return SwapWaitlistResult(waitlist_entry=entry_read, kept_allocation=kept, drafts=drafts)


def withdraw_waitlist_entry(
    session: Session, tenant_id: uuid.UUID, entry_id: uuid.UUID, reason: str, actor: str
) -> WaitlistEntryRead:
    """The customer withdraws by email: the entry leaves the queue ('withdrawn'), everyone
    behind moves up, and the space they hold is not touched (US-11 scenario 4). Commits."""
    return leave_waitlist(
        session, tenant_id, entry_id, status="withdrawn", reason=reason, actor=actor
    )


# Waitlist for a new space (US-08 #49). The queue is shared with swap entries (US-11).

# How an entry leaves the queue here. `allocated`: staff approved a space for its request.
# Declined and expired come with offers (US-09).
WAITLIST_LEAVE_STATUSES = ("allocated", "withdrawn", "removed")
TYPE_CHANGED_REASON = "Yêu cầu đã đổi loại xe."


def join_waitlist(
    session: Session,
    tenant_id: uuid.UUID,
    *,
    member_id: uuid.UUID,
    vehicle_type: VehicleType,
    plate: str | None,
    request_id: uuid.UUID | None,
    actor: str,
    request_vehicle: int = 1,
    keep_place_from: datetime | None = None,
) -> WaitlistJoin:
    """Put a customer's vehicle in the queue for its type, or find it already there.

    `request_vehicle`: which of the request's waiting vehicles of this type this is (1, 2,
    ...): a request for several has one entry per vehicle still without a space (DC-81).
    `keep_place_from`: the time the request first joined, so a vehicle that joins later
    takes the request's place instead of the back of the queue.

    The same vehicle is never queued twice: an active entry of the same company, type and
    plate (or of the same member, type and `request_vehicle` while either plate is unknown)
    is returned as `already_waiting`, and a plate that arrives later is filled in. The
    request's own entry for this type and number comes back as `same_request`. Leaving the
    queue (a vehicle dropped, the type changed) is the caller's, with `leave_waitlist`.
    Flushes; the caller commits (the free-space check joins in the same transaction as its
    result).
    """
    vehicle_type = VehicleType(vehicle_type)
    plate = directory.normalize_plate(plate) if plate and plate.strip() else None
    member = directory.get_member(session, tenant_id, member_id)
    if member is None:
        raise NotFoundError("Không tìm thấy chủ xe.")
    if member.deactivated_at or member.company.deactivated_at:
        raise BusinessRuleError("Chủ xe hoặc công ty đã ngưng dùng.")

    if request_vehicle < 1:
        raise BusinessRuleError("Số thứ tự xe không hợp lệ.")
    if request_id is not None:
        own = _active_entry(
            session,
            tenant_id,
            WaitlistEntry.request_id == request_id,
            WaitlistEntry.vehicle_type == vehicle_type.value,
            WaitlistEntry.request_vehicle == request_vehicle,
        )
        if own is not None:
            _add_plate(session, tenant_id, own, plate)
            return WaitlistJoin(
                entry=_waitlist_read(session, tenant_id, own), outcome="same_request"
            )

    existing = _find_waiting(
        session, tenant_id, member.company_id, member_id, vehicle_type, plate, request_vehicle
    )
    if existing is None:
        entry = WaitlistEntry(
            tenant_id=tenant_id,
            member_id=member_id,
            company_id=member.company_id,
            vehicle_type=vehicle_type.value,
            request_id=request_id,
            request_vehicle=request_vehicle,
            # The clock, not the transaction start, so two joins in one transaction keep
            # their order.
            queued_at=keep_place_from or datetime.now(UTC),
            created_by=actor,
        )
        if plate:
            _fill_plate(session, tenant_id, entry, plate)
        try:
            with session.begin_nested():
                session.add(entry)
                session.flush()
        except IntegrityError:
            # The same customer joined from another request at the same moment.
            existing = _find_waiting(
                session,
                tenant_id,
                member.company_id,
                member_id,
                vehicle_type,
                plate,
                request_vehicle,
            )
            if existing is None:
                raise
        else:
            audit.record(
                tenant_id=tenant_id,
                actor=actor,
                action="join_waitlist",
                entity="waitlist_entry",
                entity_id=entry.id,
                changes={
                    "vehicle_type": entry.vehicle_type,
                    "vehicle_id": entry.vehicle_id,
                    "request_id": request_id,
                    "request_vehicle": request_vehicle,
                },
            )
            return WaitlistJoin(entry=_waitlist_read(session, tenant_id, entry), outcome="joined")
    _add_plate(session, tenant_id, existing, plate)
    return WaitlistJoin(
        entry=_waitlist_read(session, tenant_id, existing), outcome="already_waiting"
    )


def get_waitlist_entry(
    session: Session, tenant_id: uuid.UUID, entry_id: uuid.UUID
) -> WaitlistEntryRead | None:
    """The entry with its current place in the queue (none once it has left the queue)."""
    entry = session.scalar(
        select(WaitlistEntry).where(
            WaitlistEntry.tenant_id == tenant_id, WaitlistEntry.id == entry_id
        )
    )
    return _waitlist_read(session, tenant_id, entry) if entry else None


def get_waitlist_entries(
    session: Session, tenant_id: uuid.UUID, entry_ids: Sequence[uuid.UUID]
) -> list[WaitlistEntryRead]:
    """The entries with their places in the queue, in the order of `entry_ids` (an id that
    is no entry is left out)."""
    if not entry_ids:
        return []
    rows = {
        row.id: row
        for row in session.scalars(
            select(WaitlistEntry).where(
                WaitlistEntry.tenant_id == tenant_id, WaitlistEntry.id.in_(list(entry_ids))
            )
        )
    }
    return [_waitlist_read(session, tenant_id, rows[i]) for i in entry_ids if i in rows]


def get_waitlist_position(
    session: Session, tenant_id: uuid.UUID, entry_id: uuid.UUID
) -> int | None:
    entry = get_waitlist_entry(session, tenant_id, entry_id)
    return entry.position if entry else None


def list_waitlist(
    session: Session, tenant_id: uuid.UUID, vehicle_type: VehicleType
) -> list[WaitlistEntryRead]:
    """The queue for one vehicle type, first in line first."""
    rows = session.scalars(
        _queue(tenant_id, VehicleType(vehicle_type).value).order_by(
            WaitlistEntry.queued_at, WaitlistEntry.id
        )
    )
    return [
        WaitlistEntryRead.model_validate(row).model_copy(update={"position": number})
        for number, row in enumerate(rows, start=1)
    ]


def list_waitlist_rows(
    session: Session, tenant_id: uuid.UUID, vehicle_type: VehicleType
) -> list[WaitlistRow]:
    """The queue for one vehicle type with company and member names (US-21 Waitlist page);
    a swap entry also names the space its member keeps while waiting."""
    entries = list_waitlist(session, tenant_id, vehicle_type)
    companies = directory.get_companies(session, tenant_id, {e.company_id for e in entries})
    members = directory.get_members(session, tenant_id, {e.member_id for e in entries})
    swap_ids = {e.swap_from_allocation_id for e in entries if e.swap_from_allocation_id}
    kept = {}
    if swap_ids:
        kept = {
            row[0]: (row[1], row[2])
            for row in session.execute(
                select(Allocation.id, Zone.name, Space.number)
                .join(
                    Space,
                    and_(Space.tenant_id == Allocation.tenant_id, Space.id == Allocation.space_id),
                )
                .join(Zone, and_(Zone.tenant_id == Space.tenant_id, Zone.id == Space.zone_id))
                .where(Allocation.tenant_id == tenant_id, Allocation.id.in_(swap_ids))
            )
        }
    holds = {h.waitlist_entry_id: h for h in _active_holds_by_space(session, tenant_id).values()}
    rows = []
    for entry in entries:
        zone_name, space_number = kept.get(entry.swap_from_allocation_id, (None, None))
        company = companies.get(entry.company_id)
        member = members.get(entry.member_id)
        rows.append(
            WaitlistRow(
                **entry.model_dump(),
                company_name=company.name if company else "",
                member_name=member.full_name if member else "",
                swap_from_zone_name=zone_name,
                swap_from_space_number=space_number,
                hold=holds.get(entry.id),
            )
        )
    return rows


def leave_waitlist(
    session: Session,
    tenant_id: uuid.UUID,
    entry_id: uuid.UUID,
    *,
    status: str,
    reason: str | None,
    actor: str,
    commit: bool = True,
) -> WaitlistEntryRead:
    """Take an entry out of the queue; everyone behind it moves up with no update.
    `withdrawn` and `removed` need a reason. `commit=False` leaves the transaction to the
    caller (approval of the entry's request)."""
    if status not in WAITLIST_LEAVE_STATUSES:
        raise BusinessRuleError("Trạng thái rời danh sách chờ không hợp lệ.")
    reason = reason.strip() if reason else None
    if status != "allocated" and not reason:
        raise BusinessRuleError("Cần ghi lý do.")
    entry = session.scalar(
        select(WaitlistEntry)
        .where(WaitlistEntry.tenant_id == tenant_id, WaitlistEntry.id == entry_id)
        .with_for_update()
    )
    if entry is None:
        raise NotFoundError("Không tìm thấy mục trong danh sách chờ.")
    if entry.status not in WAITLIST_ACTIVE:
        raise BusinessRuleError("Mục này đã rời danh sách chờ.")
    _leave(session, tenant_id, entry, status, reason, actor)
    if commit:
        session.commit()
    return _waitlist_read(session, tenant_id, entry)


def _queue(tenant_id: uuid.UUID, vehicle_type: str):
    return select(WaitlistEntry).where(
        WaitlistEntry.tenant_id == tenant_id,
        WaitlistEntry.vehicle_type == vehicle_type,
        WaitlistEntry.status.in_(WAITLIST_ACTIVE),
    )


def _active_entry(session: Session, tenant_id: uuid.UUID, *conditions) -> WaitlistEntry | None:
    """The first active new-space entry matching `conditions` (swap entries, US-11, keep
    their own rule in `join_swap_waitlist`)."""
    return session.scalar(
        select(WaitlistEntry)
        .where(
            WaitlistEntry.tenant_id == tenant_id,
            WaitlistEntry.kind == "new",
            WaitlistEntry.status.in_(WAITLIST_ACTIVE),
            *conditions,
        )
        .order_by(WaitlistEntry.queued_at, WaitlistEntry.id)
        .limit(1)
        .with_for_update()
    )


def _find_waiting(
    session: Session,
    tenant_id: uuid.UUID,
    company_id: uuid.UUID,
    member_id: uuid.UUID,
    vehicle_type: VehicleType,
    plate: str | None,
    request_vehicle: int = 1,
) -> WaitlistEntry | None:
    """The customer's active entry for this vehicle: same company, type and plate; or, when a
    plate is unknown on either side, the same member, type and `request_vehicle` (a
    request's second scooter is not another request's first)."""
    same_type = WaitlistEntry.vehicle_type == vehicle_type.value
    same_number = and_(same_type, WaitlistEntry.request_vehicle == request_vehicle)
    if plate:
        found = _active_entry(
            session,
            tenant_id,
            same_type,
            WaitlistEntry.company_id == company_id,
            WaitlistEntry.plate == plate,
        )
        if found is not None:
            return found
        return _active_entry(
            session,
            tenant_id,
            same_number,
            WaitlistEntry.member_id == member_id,
            WaitlistEntry.plate.is_(None),
        )
    return _active_entry(session, tenant_id, same_number, WaitlistEntry.member_id == member_id)


def _add_plate(
    session: Session, tenant_id: uuid.UUID, entry: WaitlistEntry, plate: str | None
) -> None:
    """A plate that arrived later, on an entry that has none, unless another active entry of
    the company already waits with it (the email names one plate for two vehicles)."""
    if not plate or entry.plate is not None:
        return
    taken = _active_entry(
        session,
        tenant_id,
        WaitlistEntry.company_id == entry.company_id,
        WaitlistEntry.vehicle_type == entry.vehicle_type,
        WaitlistEntry.plate == plate,
    )
    if taken is not None:
        return
    _fill_plate(session, tenant_id, entry, plate)
    session.flush()


def _fill_plate(session: Session, tenant_id: uuid.UUID, entry: WaitlistEntry, plate: str) -> None:
    """Set the plate, and the vehicle when the member owns a Directory vehicle of that type
    with this plate."""
    entry.plate = plate
    vehicle = directory.find_vehicle_by_plate(session, tenant_id, plate)
    if (
        vehicle is not None
        and vehicle.member_id == entry.member_id
        and vehicle.vehicle_type == entry.vehicle_type
    ):
        entry.vehicle_id = vehicle.id


def _leave(
    session: Session,
    tenant_id: uuid.UUID,
    entry: WaitlistEntry,
    status: str,
    reason: str | None,
    actor: str,
) -> None:
    entry.status = status
    entry.status_reason = reason
    session.flush()
    audit.record(
        tenant_id=tenant_id,
        actor=actor,
        action="leave_waitlist",
        entity="waitlist_entry",
        entity_id=entry.id,
        changes={"status": status},
    )
    # US-09: a customer who leaves the queue gives up the space held for them.
    hold = _active_hold(session, tenant_id, SpaceHold.waitlist_entry_id == entry.id, lock=True)
    if hold is not None:
        _end_hold(session, tenant_id, hold, "released", _RELEASED[status], actor)
        offer_space_to_queue(session, tenant_id, hold.space_id, hold.held_from, actor)


# ---------------------------------------------------------------------------
# Offer a freed space to the queue (US-09 #50)
# ---------------------------------------------------------------------------

# Why a hold was released when its customer left the queue another way.
_RELEASED = {
    "allocated": "Khách đã được duyệt một chỗ khác.",
    "withdrawn": "Khách đã rút khỏi danh sách chờ.",
    "removed": "Nhân viên đã đưa khách ra khỏi danh sách chờ.",
    "declined": "Khách đã từ chối.",
    "expired": "Hết hạn xác nhận.",
}

HoldListener = Callable[[Engine | Connection, uuid.UUID, uuid.UUID, str], None]
_hold_listeners: list[HoldListener] = []
_HOLD_EVENTS = "parking.hold_events"


def on_hold_changed(listener: HoldListener) -> Callable[[], None]:
    """Call `listener(bind, tenant_id, hold_id, status)` after each commit that offered a
    space or changed a hold: `offered`, `confirmed`, `converted`, `declined`, `expired`,
    `released`. It runs after the commit, so it uses its own session on `bind`. Channels
    sends the "space held for you" and staff emails from it. Returns a function that
    unsubscribes."""
    _hold_listeners.append(listener)
    return lambda: _hold_listeners.remove(listener)


def _hold_changed(session: Session, hold: SpaceHold) -> None:
    session.info.setdefault(_HOLD_EVENTS, []).append((hold.tenant_id, hold.id, hold.status))


@event.listens_for(Session, "after_commit")
def _publish_hold_events(session: Session) -> None:
    changes = session.info.pop(_HOLD_EVENTS, [])
    if not changes or not _hold_listeners:
        return
    bind = session.get_bind()
    for tenant_id, hold_id, status in changes:
        for listener in list(_hold_listeners):
            try:
                listener(bind, tenant_id, hold_id, status)
            except Exception as exc:
                # Ids and the error type only (PDPL); the hold itself is saved.
                logger.warning(
                    "hold listener failed tenant=%s hold=%s status=%s error=%s",
                    tenant_id,
                    hold_id,
                    status,
                    type(exc).__name__,
                )


@event.listens_for(Session, "after_rollback")
def _drop_hold_events(session: Session) -> None:
    session.info.pop(_HOLD_EVENTS, None)


def get_settings(session: Session, tenant_id: uuid.UUID) -> ParkingSettingsRead:
    return ParkingSettingsRead(offer_hold_days=_hold_days(session, tenant_id))


def update_settings(
    session: Session, tenant_id: uuid.UUID, data: ParkingSettingsUpdate, actor: str
) -> ParkingSettingsRead:
    """Change the tenant's Parking settings; holds already offered keep their deadline."""
    row = session.scalar(
        select(ParkingSettings).where(ParkingSettings.tenant_id == tenant_id).with_for_update()
    )
    if row is None:
        row = ParkingSettings(tenant_id=tenant_id, created_by=actor)
        session.add(row)
    before = row.offer_hold_days
    row.offer_hold_days = data.offer_hold_days
    session.flush()
    audit.record(
        tenant_id=tenant_id,
        actor=actor,
        action="update",
        entity="parking_settings",
        entity_id=row.id,
        changes={"offer_hold_days": {"from": before, "to": data.offer_hold_days}},
    )
    session.commit()
    return get_settings(session, tenant_id)


def offer_space_to_queue(
    session: Session, tenant_id: uuid.UUID, space_id: uuid.UUID, held_from: date, actor: str
) -> SpaceHoldRead | None:
    """Hold a freed space for the first `waiting` customer of its vehicle type (US-09).

    Nothing happens when the space is not active, is already held, is not free from
    `held_from` onwards, or nobody is waiting: the space is then simply free. The customer
    has the tenant's `offer_hold_days` to confirm, to the end of the last day. Their entry
    becomes `offered` and keeps its place. Flushes; the caller commits, and the "offered"
    event goes out after the commit.
    """
    held_from = max(held_from, tenant_today())
    row = session.execute(
        select(Space, Zone)
        .join(Zone, and_(Zone.tenant_id == Space.tenant_id, Zone.id == Space.zone_id))
        .where(Space.tenant_id == tenant_id, Space.id == space_id)
        .with_for_update(of=Space)
    ).first()
    if row is None:
        return None
    space, zone = row
    if space.status != "active" or zone.status != "active":
        return None
    if _active_hold(session, tenant_id, SpaceHold.space_id == space.id) is not None:
        return None
    if _overlaps(session, tenant_id, Allocation.space_id == space.id, held_from, None):
        return None
    entry = session.scalar(
        select(WaitlistEntry)
        .where(
            WaitlistEntry.tenant_id == tenant_id,
            WaitlistEntry.vehicle_type == zone.vehicle_type,
            WaitlistEntry.status == "waiting",
        )
        .order_by(WaitlistEntry.queued_at, WaitlistEntry.id)
        .limit(1)
        .with_for_update()
    )
    if entry is None:
        return None
    hold = SpaceHold(
        tenant_id=tenant_id,
        space_id=space.id,
        waitlist_entry_id=entry.id,
        held_from=held_from,
        expires_at=_offer_deadline(tenant_today(), _hold_days(session, tenant_id)),
        status="offered",
        created_by=actor,
    )
    entry.status = "offered"
    session.add(hold)
    session.flush()
    audit.record(
        tenant_id=tenant_id,
        actor=actor,
        action="offer_space",
        entity="space_hold",
        entity_id=hold.id,
        changes={
            "space_id": space.id,
            "waitlist_entry_id": entry.id,
            "held_from": held_from,
            "expires_at": hold.expires_at,
        },
    )
    _hold_changed(session, hold)
    return _hold_read(session, tenant_id, hold)


def offer_free_space(
    session: Session, tenant_id: uuid.UUID, vehicle_type: VehicleType, actor: str
) -> SpaceHoldRead:
    """Staff offer a space that is free now to the first customer waiting for that type
    (spaces freed before holds existed, or when staff want to restart an offer)."""
    vehicle_type = VehicleType(vehicle_type)
    type_name = _TYPE_NAMES[vehicle_type.value]
    if not _anyone_waiting(session, tenant_id, vehicle_type):
        raise BusinessRuleError(f"Không có ai đang chờ chỗ {type_name}.")
    free = check_availability(session, tenant_id, vehicle_type, tenant_today(), limit=_ALL)
    for candidate in free.candidates:
        hold = offer_space_to_queue(session, tenant_id, candidate.space_id, tenant_today(), actor)
        if hold is not None:
            session.commit()
            return hold
    raise BusinessRuleError(f"Không có chỗ {type_name} nào trống để mời.")


def offer_free_spaces(session: Session, tenant_id: uuid.UUID) -> int:
    """Daily pass safety net (#72): nobody waits while a space of their type is free.

    The offers above start when something happens to a space (an allocation ends, a space
    is added or unblocked, a hold ends). A space that became free another way (free before
    US-09 went live, changed outside this service, or a missed trigger) would otherwise
    never be offered. For each vehicle type, each space free from today goes to the next
    `waiting` customer in line through `offer_space_to_queue`, until the queue or the free
    spaces run out. Commits; returns how many spaces were offered (0 on a second run)."""
    offered = 0
    for vehicle_type in VehicleType:
        if not _anyone_waiting(session, tenant_id, vehicle_type):
            continue
        free = check_availability(session, tenant_id, vehicle_type, tenant_today(), limit=_ALL)
        for candidate in free.candidates:
            hold = offer_space_to_queue(
                session, tenant_id, candidate.space_id, tenant_today(), SYSTEM
            )
            if hold is not None:
                offered += 1
                if not _anyone_waiting(session, tenant_id, vehicle_type):
                    break
    session.commit()
    return offered


def _anyone_waiting(session: Session, tenant_id: uuid.UUID, vehicle_type: VehicleType) -> bool:
    """A customer waits for `vehicle_type` without a space held for them yet."""
    return bool(
        session.scalar(
            select(
                exists().where(
                    WaitlistEntry.tenant_id == tenant_id,
                    WaitlistEntry.vehicle_type == VehicleType(vehicle_type).value,
                    WaitlistEntry.status == "waiting",
                )
            )
        )
    )


def list_holds(
    session: Session, tenant_id: uuid.UUID, *, active_only: bool = True
) -> list[SpaceHoldRead]:
    """Holds, newest first; only `offered` and `confirmed` ones by default."""
    query = select(SpaceHold).where(SpaceHold.tenant_id == tenant_id)
    if active_only:
        query = query.where(SpaceHold.status.in_(HOLD_ACTIVE))
    holds = session.scalars(query.order_by(SpaceHold.created_at.desc(), SpaceHold.id)).all()
    return _hold_reads(session, tenant_id, holds)


def get_hold(session: Session, tenant_id: uuid.UUID, hold_id: uuid.UUID) -> SpaceHoldRead:
    hold = session.scalar(
        select(SpaceHold).where(SpaceHold.tenant_id == tenant_id, SpaceHold.id == hold_id)
    )
    if hold is None:
        raise NotFoundError("Không tìm thấy lời mời giữ chỗ.")
    return _hold_read(session, tenant_id, hold)


def get_entry_hold(
    session: Session, tenant_id: uuid.UUID, entry_id: uuid.UUID
) -> SpaceHoldRead | None:
    """The space held for a waitlist entry now (`offered` or `confirmed`), if any."""
    hold = _active_hold(session, tenant_id, SpaceHold.waitlist_entry_id == entry_id)
    return _hold_read(session, tenant_id, hold) if hold else None


def hold_spaces_for_request(
    session: Session,
    tenant_id: uuid.UUID,
    *,
    request_id: uuid.UUID,
    company_id: uuid.UUID,
    wanted: list[tuple[VehicleType | str, int]],
    held_from: date,
    expires_at: datetime,
    actor: str,
) -> list[SpaceHoldRead]:
    """Hold free spaces for a service request until the customer confirms (US-24): `count`
    spaces of each vehicle type, the first free ones from `held_from` (the request's start
    date), until `expires_at` (worked out by the caller in working hours).

    Refused when the request already holds spaces, the company's lease has no room for
    them, or there are not enough free spaces; nothing is held then. Flushes; the caller
    commits. The spaces are out of `check_availability` for everyone else until the hold
    is converted, released or expires (`expire_holds`).
    """
    if _active_hold(session, tenant_id, SpaceHold.request_id == request_id) is not None:
        raise BusinessRuleError("Yêu cầu này đã có chỗ đang được giữ.")
    company = directory.get_companies(session, tenant_id, [company_id]).get(company_id)
    if company is None or company.deactivated_at:
        raise BusinessRuleError("Công ty không còn hoạt động.")
    holds: list[SpaceHold] = []
    for vehicle_type, count in wanted:
        vehicle_type = VehicleType(vehicle_type)
        use = _space_use(
            session, tenant_id, company_id, vehicle_type.value, held_from, None, lock=True
        )
        if use is not None and use.limit - use.used < count:
            raise BusinessRuleError(
                f"{company.name} không còn đủ chỗ {_TYPE_NAMES[vehicle_type.value]} theo hợp đồng."
            )
        free = check_availability(session, tenant_id, vehicle_type, held_from, limit=_ALL)
        taken = 0
        for candidate in free.candidates:
            if taken == count:
                break
            space = _locked_space(session, tenant_id, candidate.space_id)
            if space.status != "active" or _active_hold(
                session, tenant_id, SpaceHold.space_id == space.id
            ):
                continue
            hold = SpaceHold(
                tenant_id=tenant_id,
                space_id=space.id,
                request_id=request_id,
                company_id=company_id,
                held_from=held_from,
                expires_at=expires_at,
                status="offered",
                created_by=actor,
            )
            session.add(hold)
            holds.append(hold)
            taken += 1
        if taken < count:
            raise BusinessRuleError(
                f"Không còn đủ {count} chỗ {_TYPE_NAMES[vehicle_type.value]} trống để giữ."
            )
    _flush_or_conflict(session)
    for hold in holds:
        audit.record(
            tenant_id=tenant_id,
            actor=actor,
            action="hold_for_request",
            entity="space_hold",
            entity_id=hold.id,
            changes={
                "space_id": hold.space_id,
                "request_id": request_id,
                "held_from": held_from,
                "expires_at": expires_at,
            },
        )
        _hold_changed(session, hold)
    return _hold_reads(session, tenant_id, holds)


def get_request_holds(
    session: Session, tenant_id: uuid.UUID, request_id: uuid.UUID, *, active_only: bool = True
) -> list[SpaceHoldRead]:
    """The spaces held for a service request (US-24), oldest first; only `offered` and
    `confirmed` ones by default."""
    query = select(SpaceHold).where(
        SpaceHold.tenant_id == tenant_id, SpaceHold.request_id == request_id
    )
    if active_only:
        query = query.where(SpaceHold.status.in_(HOLD_ACTIVE))
    holds = session.scalars(query.order_by(SpaceHold.created_at, SpaceHold.id)).all()
    return _hold_reads(session, tenant_id, holds)


def confirm_request_holds(
    session: Session, tenant_id: uuid.UUID, request_id: uuid.UUID, actor: str
) -> list[SpaceHoldRead]:
    """The customer confirmed (US-24): the request's held spaces no longer expire and wait
    for staff to approve. Confirming again changes nothing. Flushes; the caller commits."""
    holds = session.scalars(
        select(SpaceHold)
        .where(
            SpaceHold.tenant_id == tenant_id,
            SpaceHold.request_id == request_id,
            SpaceHold.status == "offered",
        )
        .with_for_update()
    ).all()
    for hold in holds:
        hold.status = "confirmed"
        session.flush()
        audit.record(
            tenant_id=tenant_id,
            actor=actor,
            action="confirm_offer",
            entity="space_hold",
            entity_id=hold.id,
            changes={"status": "confirmed", "request_id": request_id},
        )
        _hold_changed(session, hold)
    return get_request_holds(session, tenant_id, request_id)


def release_request_holds(
    session: Session,
    tenant_id: uuid.UUID,
    request_id: uuid.UUID,
    reason: str,
    actor: str,
    *,
    status: str = "released",
) -> int:
    """End the request's active holds (US-24): `released` by staff or because the request
    no longer needs them, `declined` when the customer said no. Each space goes to the next
    in its queue, or is simply free. Returns how many ended. Flushes; the caller commits."""
    if status not in ("released", "declined"):
        raise ValueError(status)
    holds = session.scalars(
        select(SpaceHold)
        .where(
            SpaceHold.tenant_id == tenant_id,
            SpaceHold.request_id == request_id,
            SpaceHold.status.in_(HOLD_ACTIVE),
        )
        .order_by(SpaceHold.created_at, SpaceHold.id)
        .with_for_update()
    ).all()
    for hold in holds:
        _end_hold(session, tenant_id, hold, status, reason, actor)
        offer_space_to_queue(session, tenant_id, hold.space_id, hold.held_from, actor)
    return len(holds)


def confirm_hold(
    session: Session, tenant_id: uuid.UUID, hold_id: uuid.UUID, actor: str
) -> SpaceHoldRead:
    """The customer said yes (staff press "They accepted"): the hold no longer expires and
    waits for staff to approve the allocation. Saying yes again changes nothing."""
    hold = _locked_hold(session, tenant_id, hold_id)
    if hold.status == "confirmed":
        return _hold_read(session, tenant_id, hold)
    if hold.status != "offered":
        raise BusinessRuleError("Lời mời giữ chỗ này đã kết thúc.")
    hold.status = "confirmed"
    session.flush()
    audit.record(
        tenant_id=tenant_id,
        actor=actor,
        action="confirm_offer",
        entity="space_hold",
        entity_id=hold.id,
        changes={"status": "confirmed"},
    )
    _hold_changed(session, hold)
    session.commit()
    return _hold_read(session, tenant_id, hold)


def decline_hold(
    session: Session, tenant_id: uuid.UUID, hold_id: uuid.UUID, reason: str, actor: str
) -> SpaceHoldRead:
    """The customer said no, or staff pass the space on ("Offer to next in line now"): the
    hold and the entry are `declined` with the reason, and the space is offered to the next
    in line, or becomes free when nobody waits."""
    hold = _locked_hold(session, tenant_id, hold_id)
    if hold.status not in HOLD_ACTIVE:
        raise BusinessRuleError("Lời mời giữ chỗ này đã kết thúc.")
    _end_hold(session, tenant_id, hold, "declined", reason, actor)
    entry = session.scalar(
        select(WaitlistEntry)
        .where(WaitlistEntry.tenant_id == tenant_id, WaitlistEntry.id == hold.waitlist_entry_id)
        .with_for_update()
    )
    if entry is not None and entry.status in WAITLIST_ACTIVE:
        _leave(session, tenant_id, entry, "declined", reason, actor)
    offer_space_to_queue(session, tenant_id, hold.space_id, hold.held_from, actor)
    session.commit()
    return _hold_read(session, tenant_id, hold)


def expire_holds(session: Session, tenant_id: uuid.UUID, now: datetime | None = None) -> int:
    """Daily pass: holds the customer did not confirm in time are `expired`, their entries
    leave the queue as `expired` and each space goes to the next in line. A `confirmed`
    hold waits for staff and never expires. Returns how many expired."""
    now = (now or datetime.now(UTC)).astimezone(UTC)
    holds = session.scalars(
        select(SpaceHold)
        .where(
            SpaceHold.tenant_id == tenant_id,
            SpaceHold.status == "offered",
            SpaceHold.expires_at < now,
        )
        .order_by(SpaceHold.expires_at, SpaceHold.id)
        .with_for_update()
    ).all()
    for hold in holds:
        _end_hold(session, tenant_id, hold, "expired", None, SYSTEM)
        entry = session.scalar(
            select(WaitlistEntry)
            .where(WaitlistEntry.tenant_id == tenant_id, WaitlistEntry.id == hold.waitlist_entry_id)
            .with_for_update()
        )
        if entry is not None and entry.status in WAITLIST_ACTIVE:
            _leave(session, tenant_id, entry, "expired", None, SYSTEM)
        offer_space_to_queue(session, tenant_id, hold.space_id, hold.held_from, SYSTEM)
    session.commit()
    return len(holds)


def process_ended_allocations(
    session: Session, tenant_id: uuid.UUID, today: date | None = None
) -> int:
    """Daily pass (US-12 contract, until the job queue #21): allocations whose end date has
    passed get the "allocation ended" handling once: the card is locked and the space is
    offered to the queue from the day after the end. Returns how many were processed."""
    today = today or tenant_today()
    allocations = session.scalars(
        select(Allocation)
        .where(
            Allocation.tenant_id == tenant_id,
            Allocation.voided_at.is_(None),
            Allocation.ended_processed_at.is_(None),
            Allocation.end_date < today,
        )
        .order_by(Allocation.end_date, Allocation.id)
        .with_for_update()
    ).all()
    for allocation in allocations:
        _process_ended(session, tenant_id, allocation, SYSTEM)
    session.commit()
    return len(allocations)


SYSTEM = "system"


def _hold_days(session: Session, tenant_id: uuid.UUID) -> int:
    days = session.scalar(
        select(ParkingSettings.offer_hold_days).where(ParkingSettings.tenant_id == tenant_id)
    )
    return days or DEFAULT_OFFER_HOLD_DAYS


def _offer_deadline(offered_on: date, days: int) -> datetime:
    """The end of the last day to confirm in the tenant's time zone, stored in UTC."""
    last = datetime.combine(offered_on + timedelta(days=days), time.max, tzinfo=TENANT_TIME_ZONE)
    return last.astimezone(UTC)


def _aware(value: datetime) -> datetime:
    """SQLite returns stored UTC times without their zone."""
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _active_hold(
    session: Session, tenant_id: uuid.UUID, *conditions, lock: bool = False
) -> SpaceHold | None:
    query = select(SpaceHold).where(
        SpaceHold.tenant_id == tenant_id, SpaceHold.status.in_(HOLD_ACTIVE), *conditions
    )
    return session.scalar(query.with_for_update() if lock else query)


def _locked_hold(session: Session, tenant_id: uuid.UUID, hold_id: uuid.UUID) -> SpaceHold:
    hold = session.scalar(
        select(SpaceHold)
        .where(SpaceHold.tenant_id == tenant_id, SpaceHold.id == hold_id)
        .with_for_update()
    )
    if hold is None:
        raise NotFoundError("Không tìm thấy lời mời giữ chỗ.")
    return hold


def _end_hold(
    session: Session,
    tenant_id: uuid.UUID,
    hold: SpaceHold,
    status: str,
    reason: str | None,
    actor: str,
) -> None:
    hold.status = status
    hold.status_reason = reason
    session.flush()
    audit.record(
        tenant_id=tenant_id,
        actor=actor,
        action=f"{status}_offer",
        entity="space_hold",
        entity_id=hold.id,
        changes={"status": status, **({"reason": reason} if reason else {})},
    )
    _hold_changed(session, hold)


def _convert_hold(
    session: Session, tenant_id: uuid.UUID, hold: SpaceHold, allocation_id: uuid.UUID, actor: str
) -> None:
    """Staff approved the held space for its customer: the hold becomes the allocation."""
    hold.status = "converted"
    hold.allocation_id = allocation_id
    session.flush()
    audit.record(
        tenant_id=tenant_id,
        actor=actor,
        action="convert_offer",
        entity="space_hold",
        entity_id=hold.id,
        changes={"status": "converted", "allocation_id": allocation_id},
    )
    _hold_changed(session, hold)


def _hold_for_request(
    session: Session, tenant_id: uuid.UUID, hold: SpaceHold, request_id: uuid.UUID | None
) -> bool:
    """Whether the allocation being approved is for the request the space is held for."""
    if request_id is None:
        return False
    if hold.request_id is not None:
        return hold.request_id == request_id
    entry_request = session.scalar(
        select(WaitlistEntry.request_id).where(
            WaitlistEntry.tenant_id == tenant_id, WaitlistEntry.id == hold.waitlist_entry_id
        )
    )
    return entry_request == request_id


def _held_for_queue(number: str, hold: SpaceHold) -> str:
    if hold.request_id is not None:
        until = _aware(hold.expires_at).astimezone(TENANT_TIME_ZONE)
        return f"Chỗ {number} đang được giữ cho một yêu cầu đăng ký chỗ" + (
            " đã được khách xác nhận."
            if hold.status == "confirmed"
            else f" đến {until:%H:%M %d/%m/%Y}."
        )
    if hold.status == "confirmed":
        return f"Chỗ {number} đang được giữ cho khách trong danh sách chờ đã đồng ý, chờ duyệt."
    until = _aware(hold.expires_at).astimezone(TENANT_TIME_ZONE)
    return f"Chỗ {number} đang được giữ cho người đầu danh sách chờ đến hết ngày {until:%d/%m/%Y}."


def _active_holds_by_space(
    session: Session, tenant_id: uuid.UUID
) -> dict[uuid.UUID, SpaceHoldRead]:
    holds = session.scalars(
        select(SpaceHold).where(SpaceHold.tenant_id == tenant_id, SpaceHold.status.in_(HOLD_ACTIVE))
    ).all()
    return {h.space_id: h for h in _hold_reads(session, tenant_id, holds)}


def _hold_read(session: Session, tenant_id: uuid.UUID, hold: SpaceHold) -> SpaceHoldRead:
    return _hold_reads(session, tenant_id, [hold])[0]


def _hold_reads(session: Session, tenant_id: uuid.UUID, holds) -> list[SpaceHoldRead]:
    holds = list(holds)
    if not holds:
        return []
    places = {
        row[0]: row[1:]
        for row in session.execute(
            select(Space.id, Space.number, Zone.name, Zone.vehicle_type)
            .join(Zone, and_(Zone.tenant_id == Space.tenant_id, Zone.id == Space.zone_id))
            .where(Space.tenant_id == tenant_id, Space.id.in_({h.space_id for h in holds}))
        )
    }
    return [
        SpaceHoldRead(
            id=h.id,
            space_id=h.space_id,
            space_number=places[h.space_id][0],
            zone_name=places[h.space_id][1],
            vehicle_type=places[h.space_id][2],
            waitlist_entry_id=h.waitlist_entry_id,
            request_id=h.request_id,
            held_from=h.held_from,
            expires_at=_aware(h.expires_at),
            status=h.status,
            status_reason=h.status_reason,
            allocation_id=h.allocation_id,
            created_at=_aware(h.created_at) if h.created_at else None,
        )
        for h in holds
    ]
