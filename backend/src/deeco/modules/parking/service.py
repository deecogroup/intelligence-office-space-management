"""Public Parking functions. Other modules call these; they never query Parking tables."""

import uuid
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import and_, exists, func, or_, select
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
from deeco.modules.parking.models import CARD_STATUSES, Allocation, Card, CardEvent, Space, Zone
from deeco.modules.parking.schemas import (
    AllocationCreate,
    AllocationEnd,
    AllocationUpdate,
    Availability,
    CardBulkResult,
    CardDetail,
    CardEventRead,
    CardRead,
    CardStatusChange,
    CardStock,
    CardSummary,
    CompanyVehicles,
    MonthBasis,
    ParkedVehicle,
    SpaceCandidate,
    VehicleType,
)

MAX_CANDIDATES = 10
CARD_WARRANTY_MONTHS = 6
# "Today" is the tenant's local date; until tenants have a time zone setting, use BeBee's.
TENANT_TIME_ZONE = ZoneInfo("Asia/Ho_Chi_Minh")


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
    """Ending (cancelling) before the 15th bills half a month; from the 15th, a full month."""
    return "half" if end_date.day < HALF_MONTH_FROM_DAY else "full"


def check_availability(
    session: Session,
    tenant_id: uuid.UUID,
    vehicle_type: VehicleType,
    start_date: date,
    *,
    limit: int = MAX_CANDIDATES,
) -> Availability:
    """Count the spaces free for `vehicle_type` from `start_date` onwards.

    A space is free when it is active, sits in an active zone of that vehicle type and
    has no non-voided allocation on or after `start_date` (an allocation that starts
    later also blocks it, decision 3). Holds on freed spaces (`space_holds`, US-09) will
    also block a space once that table exists.
    """
    vehicle_type = VehicleType(vehicle_type)
    taken = exists().where(
        Allocation.tenant_id == Space.tenant_id,
        Allocation.space_id == Space.id,
        Allocation.voided_at.is_(None),
        or_(Allocation.end_date.is_(None), Allocation.end_date >= start_date),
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
) -> list[ParkedVehicle]:
    """Vehicles holding a space on or after `on_date` (future starts included), and up to
    `to_date` when given, sorted by company name, zone and space.

    Each row carries the allocation's current card (active or locked), if any, and the
    company, owner and plate from Directory. Sorting by company name needs Directory, so
    the matching rows are sorted and paged here rather than in SQL; a tenant has hundreds
    of allocations, not millions.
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
    return result[offset : offset + limit]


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
    session: Session, tenant_id: uuid.UUID, data: AllocationCreate, actor: str
) -> ParkedVehicle:
    """Allocate a space to a vehicle (staff approval, US-07), optionally issuing a card.

    Refused with a clear reason when the vehicle, its owner or company is inactive, the
    vehicle type does not match the zone, the space or zone is not active, or the space or
    vehicle already has an allocation in the date range. The database constraints refuse
    the same overlap if two approvals race.
    """
    vehicle = directory.get_vehicles(session, tenant_id, [data.vehicle_id]).get(data.vehicle_id)
    if vehicle is None:
        raise NotFoundError("Không tìm thấy xe.")
    member = directory.get_members(session, tenant_id, [vehicle.member_id])[vehicle.member_id]
    company = directory.get_companies(session, tenant_id, [member.company_id])[member.company_id]
    if vehicle.deactivated_at or member.deactivated_at or company.deactivated_at:
        raise BusinessRuleError("Xe, chủ xe hoặc công ty đã ngưng dùng.")

    row = session.execute(
        select(Space, Zone)
        .join(Zone, and_(Zone.tenant_id == Space.tenant_id, Zone.id == Space.zone_id))
        .where(Space.tenant_id == tenant_id, Space.id == data.space_id)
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
    if _overlaps(
        session, tenant_id, Allocation.space_id == space.id, data.start_date, data.end_date
    ):
        raise ConflictError(
            f"Chỗ {space.number} không còn trống trong khoảng ngày này."
            + _next_free_hint(session, tenant_id, zone.vehicle_type, data.start_date, space.id)
        )
    if _overlaps(
        session, tenant_id, Allocation.vehicle_id == vehicle.id, data.start_date, data.end_date
    ):
        raise ConflictError("Xe này đã có chỗ đậu trong khoảng ngày này.")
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
    except ConflictError as exc:
        # Another approval took the space between the check above and this insert.
        hint = _next_free_hint(session, tenant_id, zone_type, data.start_date)
        raise ConflictError(f"{exc}{hint}") from exc
    if data.issue_card:
        take_card_from_stock(session, tenant_id, allocation, actor, card_id=data.card_id)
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
        },
    )
    session.commit()
    return _view(session, tenant_id, allocation.id)


def update_allocation(
    session: Session,
    tenant_id: uuid.UUID,
    allocation_id: uuid.UUID,
    data: AllocationUpdate,
    actor: str,
) -> ParkedVehicle:
    """Correct the dates of an allocation. Ending it normally goes through `end_allocation`."""
    allocation = _open_allocation(session, tenant_id, allocation_id)
    fields = data.model_dump(exclude_unset=True)
    if fields.get("start_date", allocation.start_date) is None:
        raise BusinessRuleError("Ngày bắt đầu không được để trống.")
    changes = {k: v for k, v in fields.items() if getattr(allocation, k) != v}
    start = changes.get("start_date", allocation.start_date)
    end = changes["end_date"] if "end_date" in changes else allocation.end_date
    if end is not None and end < start:
        raise BusinessRuleError("Ngày kết thúc phải từ ngày bắt đầu trở đi.")
    # Check before changing the row, so the reason is clear (the constraints also refuse it).
    others = Allocation.id != allocation.id
    if _overlaps(
        session, tenant_id, and_(others, Allocation.space_id == allocation.space_id), start, end
    ):
        raise ConflictError("Chỗ này đã có đăng ký khác trong khoảng ngày mới.")
    if _overlaps(
        session, tenant_id, and_(others, Allocation.vehicle_id == allocation.vehicle_id), start, end
    ):
        raise ConflictError("Xe này đã có chỗ khác trong khoảng ngày mới.")
    for name, value in changes.items():
        setattr(allocation, name, value)
    _flush_or_conflict(session)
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
    if allocation.ended_processed_at is not None:
        raise BusinessRuleError("Đăng ký này đã kết thúc.")
    if data.end_date < allocation.start_date:
        raise BusinessRuleError("Ngày kết thúc phải từ ngày bắt đầu trở đi.")
    allocation.end_date = data.end_date
    allocation.end_reason = data.end_reason
    if data.end_date < tenant_today():
        _process_ended(session, tenant_id, allocation, actor)
    _flush_or_conflict(session)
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


def void_allocation(
    session: Session, tenant_id: uuid.UUID, allocation_id: uuid.UUID, reason: str, actor: str
) -> None:
    """Undo a wrong approval without deleting it. A voided allocation counts nowhere; its
    active or locked card goes back to stock."""
    allocation = _open_allocation(session, tenant_id, allocation_id)
    allocation.voided_at = datetime.now(UTC)
    allocation.voided_reason = reason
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
) -> Card:
    """Issue a card in stock to the allocation's vehicle (US-07). Flushes, never commits.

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
    else:
        card = session.scalar(
            query.order_by(func.length(Card.code), Card.code)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if card is None:
            raise BusinessRuleError("Hết thẻ trong kho. Bỏ chọn cấp thẻ hoặc nhập thêm thẻ.")
    issued_on = tenant_today()
    card.allocation_id = allocation.id
    card.vehicle_id = allocation.vehicle_id
    card.issued_on = issued_on
    card.warranty_ends_on = _add_months(issued_on, CARD_WARRANTY_MONTHS)
    _change_card(session, card, "active", actor, None, "issue")
    try:
        session.flush()
    except IntegrityError as exc:
        session.rollback()
        raise ConflictError("Xe này đã có một thẻ đang hoạt động.") from exc
    return card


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


def _flush_or_conflict(session: Session) -> None:
    try:
        session.flush()
    except IntegrityError as exc:
        session.rollback()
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
    offset: int = 0,
    limit: int = 100,
) -> list[CardRead]:
    """Cards by code, optionally of one status and matching `search` in the card code, the
    plate, the owner or the company. Holder names come from Directory, so matching and
    paging happen here; a tenant has hundreds of cards, not millions."""
    query = select(Card).where(Card.tenant_id == tenant_id)
    if status is not None:
        query = query.where(Card.status == status)
    rows = _card_reads(session, tenant_id, session.scalars(query).all())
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
            )
        )
    return result


def _card_matches(card: CardRead, search: str) -> bool:
    text_ = search.strip().lower()
    if text_ in card.code.lower():
        return True
    for value in (card.company_name, card.member_name):
        if value and text_ in value.lower():
            return True
    plate = directory.normalize_plate(search)
    return bool(plate and card.plate and plate in directory.normalize_plate(card.plate))
