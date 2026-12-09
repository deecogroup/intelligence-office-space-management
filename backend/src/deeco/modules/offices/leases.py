"""Room leases (DC-77): private offices leased whole, cowork rooms leased by seat.

A lease copies its room's fees when it is made (`rules.lease_fees`), proposes a deposit of
the room's deposit months, and carries car and scooter spaces. Capacity is checked in code
with the room row locked, so two leases saved at the same moment are checked one after the
other: a private office has one company on any day; a cowork room's leases never go past its
seats or its parking on any day.

The company's space limits follow its running leases: the sum of their parking, set in
Directory through `set_space_limits_from_leases`. That is done after every lease change for
today, and by the daily pass (`daily.py`) as leases start and end.

Public functions filter by tenant and commit (the route is the outer caller), except
`refresh_space_limits`, which flushes for the caller's transaction.
"""

import logging
import uuid
from calendar import monthrange
from collections.abc import Iterable
from datetime import date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from deeco.core import audit
from deeco.core.exceptions import BusinessRuleError, ConflictError, NotFoundError
from deeco.modules.directory import service as directory
from deeco.modules.offices import rules
from deeco.modules.offices.models import Floor, Room, RoomLease
from deeco.modules.offices.schemas import (
    LeaseCreate,
    LeaseQuote,
    LeaseRead,
    LeaseUpdate,
    LeaseVoid,
    RentLine,
    RoomKind,
    RoomOccupancy,
)

logger = logging.getLogger("deeco.offices.leases")

TENANT_TIME_ZONE = ZoneInfo("Asia/Ho_Chi_Minh")
SYSTEM_ACTOR = "system"


def today() -> date:
    """Today in Vietnam, where BeBee's leases start and end."""
    return datetime.now(TENANT_TIME_ZONE).date()


def lease_status(lease: RoomLease, on: date) -> str:
    if lease.status == "voided":
        return "voided"
    if lease.start_date > on:
        return "upcoming"
    if lease.end_date is not None and lease.end_date < on:
        return "ended"
    return "running"


# Reading


def list_room_leases(session: Session, tenant_id: uuid.UUID, room_id: uuid.UUID) -> list[LeaseRead]:
    """The room's leases, newest first, voided ones included."""
    _get_room(session, tenant_id, room_id)
    rows = session.scalars(
        select(RoomLease)
        .where(RoomLease.tenant_id == tenant_id, RoomLease.room_id == room_id)
        .order_by(RoomLease.start_date.desc(), RoomLease.created_at.desc())
    ).all()
    return _reads(session, tenant_id, rows)


def list_company_leases(
    session: Session, tenant_id: uuid.UUID, company_id: uuid.UUID
) -> list[LeaseRead]:
    """The company's leases, newest first, voided ones included."""
    rows = session.scalars(
        select(RoomLease)
        .where(RoomLease.tenant_id == tenant_id, RoomLease.company_id == company_id)
        .order_by(RoomLease.start_date.desc(), RoomLease.created_at.desc())
    ).all()
    return _reads(session, tenant_id, rows)


def get_lease(session: Session, tenant_id: uuid.UUID, lease_id: uuid.UUID) -> LeaseRead:
    return _reads(session, tenant_id, [_get_lease(session, tenant_id, lease_id)])[0]


def quote(
    session: Session, tenant_id: uuid.UUID, room_id: uuid.UUID, seats: int | None
) -> LeaseQuote:
    """What a lease of the room would cost a month, the deposit proposed, and what is free
    from today on (the lowest free on any day ahead)."""
    room = _get_room(session, tenant_id, room_id)
    seats = seats if room.kind == RoomKind.cowork else None
    monthly, seat_fee, service = rules.lease_fees(
        room.kind, room.monthly_fee, room.service_fee_per_m2, Decimal(room.area_m2), seats
    )
    peak = _peak(_leases_from(session, tenant_id, room.id, today(), None), today(), None)
    return LeaseQuote(
        kind=RoomKind(room.kind),
        seats=seats,
        seat_fee=seat_fee,
        monthly_fee=monthly,
        service_fee=service,
        deposit_months=room.deposit_months,
        deposit=rules.proposed_deposit(room.deposit_months, monthly, service),
        free_seats=max(0, room.max_seats - peak[0]) if room.kind == RoomKind.cowork else None,
        free_car_parking=max(0, room.car_parking - peak[1]),
        free_scooter_parking=max(0, room.scooter_parking - peak[2]),
    )


def occupancy(
    session: Session, tenant_id: uuid.UUID, room_ids: Iterable[uuid.UUID], on: date | None = None
) -> dict[uuid.UUID, RoomOccupancy]:
    """Each room's running leases on the day (default today); rooms with none are left out."""
    on = on or today()
    ids = list(room_ids)
    if not ids:
        return {}
    rows = session.scalars(
        select(RoomLease).where(
            RoomLease.tenant_id == tenant_id,
            RoomLease.room_id.in_(ids),
            RoomLease.status == "active",
            RoomLease.start_date <= on,
            or_(RoomLease.end_date.is_(None), RoomLease.end_date >= on),
        )
    ).all()
    if not rows:
        return {}
    rooms = {
        r.id: r
        for r in session.scalars(select(Room).where(Room.tenant_id == tenant_id, Room.id.in_(ids)))
    }
    names = directory.get_companies(session, tenant_id, {r.company_id for r in rows})
    result: dict[uuid.UUID, RoomOccupancy] = {}
    for room_id in {r.room_id for r in rows}:
        mine = [r for r in rows if r.room_id == room_id]
        room = rooms[room_id]
        result[room_id] = RoomOccupancy(
            companies=sorted({names[r.company_id].name for r in mine if r.company_id in names}),
            seats_used=sum(r.seats or room.max_seats for r in mine),
            car_parking_used=sum(r.car_parking for r in mine),
            scooter_parking_used=sum(r.scooter_parking for r in mine),
        )
    return result


def rent_lines(
    session: Session,
    tenant_id: uuid.UUID,
    year: int,
    month: int,
    company_id: uuid.UUID | None = None,
) -> list[RentLine]:
    """DC-78, for Billing: one entry per lease that runs on some day of the month (voided
    ones left out), with its days in the month and the rent and service charge for them.
    By room name, then first day."""
    first = date(year, month, 1)
    days_in_month = monthrange(year, month)[1]
    last = date(year, month, days_in_month)
    query = select(RoomLease).where(
        RoomLease.tenant_id == tenant_id,
        RoomLease.status == "active",
        RoomLease.start_date <= last,
        or_(RoomLease.end_date.is_(None), RoomLease.end_date >= first),
    )
    if company_id is not None:
        query = query.where(RoomLease.company_id == company_id)
    rows = session.scalars(query).all()
    if not rows:
        return []
    rooms = {
        r.id: r
        for r in session.scalars(
            select(Room).where(Room.tenant_id == tenant_id, Room.id.in_({x.room_id for x in rows}))
        )
    }
    lines = []
    for lease in rows:
        room = rooms[lease.room_id]
        start = max(lease.start_date, first)
        end = min(lease.end_date or last, last)
        days = (end - start).days + 1
        lines.append(
            RentLine(
                lease_id=lease.id,
                company_id=lease.company_id,
                room_name=room.name,
                kind=RoomKind(lease.kind),
                seats=lease.seats,
                area_m2=Decimal(room.area_m2),
                first_day=start,
                last_day=end,
                days=days,
                days_in_month=days_in_month,
                monthly_fee=lease.monthly_fee,
                service_fee=lease.service_fee,
                rent=rules.prorate(lease.monthly_fee, days, days_in_month),
                service=(
                    None
                    if lease.service_fee is None
                    else rules.prorate(lease.service_fee, days, days_in_month)
                ),
            )
        )
    return sorted(lines, key=lambda line: (line.room_name.lower(), line.first_day))


# Changes


def create_lease(
    session: Session, tenant_id: uuid.UUID, room_id: uuid.UUID, data: LeaseCreate, actor: str
) -> LeaseRead:
    """Lease the room to an active company from `start_date` (to `end_date`, inclusive)."""
    room = _get_room(session, tenant_id, room_id, lock=True)
    if room.status != "active":
        raise BusinessRuleError("This room is inactive. Make it active before leasing it.")
    company = directory.get_company(session, tenant_id, data.company_id)
    if company is None:
        raise NotFoundError("Company not found.")
    if company.deactivated_at is not None:
        raise BusinessRuleError("The company is deactivated.")
    if room.kind == RoomKind.cowork:
        if data.seats is None:
            raise BusinessRuleError("Enter how many seats the company takes.")
        seats = data.seats
        car = data.car_parking or 0
        scooter = data.scooter_parking or 0
    else:
        if data.seats is not None:
            raise BusinessRuleError("A private office is leased whole; leave seats empty.")
        seats = None
        car = room.car_parking if data.car_parking is None else data.car_parking
        scooter = room.scooter_parking if data.scooter_parking is None else data.scooter_parking
    _check_capacity(
        session, tenant_id, room, data.start_date, data.end_date, seats, car, scooter, None
    )
    monthly, seat_fee, service = rules.lease_fees(
        room.kind, room.monthly_fee, room.service_fee_per_m2, Decimal(room.area_m2), seats
    )
    deposit = (
        rules.proposed_deposit(room.deposit_months, monthly, service)
        if data.deposit is None
        else data.deposit
    )
    lease = RoomLease(
        tenant_id=tenant_id,
        room_id=room.id,
        company_id=company.id,
        kind=room.kind,
        seats=seats,
        car_parking=car,
        scooter_parking=scooter,
        monthly_fee=monthly,
        seat_fee=seat_fee,
        service_fee=service,
        deposit=deposit,
        deposit_received_on=data.deposit_received_on,
        start_date=data.start_date,
        end_date=data.end_date,
        notes=data.notes,
        created_by=actor,
    )
    session.add(lease)
    session.flush()
    audit.record(
        tenant_id=tenant_id,
        actor=actor,
        action="create",
        entity="office_lease",
        entity_id=lease.id,
        changes={"room_id": str(room.id), "company_id": str(company.id), "kind": lease.kind},
    )
    refresh_space_limits(session, tenant_id, [company.id], today(), actor)
    session.commit()
    return get_lease(session, tenant_id, lease.id)


def update_lease(
    session: Session, tenant_id: uuid.UUID, lease_id: uuid.UUID, data: LeaseUpdate, actor: str
) -> LeaseRead:
    """Set the last day, the deposit and its dates, or the notes. Only the fields sent change.
    A later last day (or none) is checked against the room's capacity again."""
    lease = _get_lease(session, tenant_id, lease_id)
    sent = data.model_fields_set
    if lease.status == "voided" and sent - {"notes"}:
        raise BusinessRuleError("This lease is voided; only its notes can change.")
    changes: dict[str, object] = {}
    if "end_date" in sent and data.end_date != lease.end_date:
        if data.end_date is not None and data.end_date < lease.start_date:
            raise BusinessRuleError("The last day is before the lease starts.")
        longer = data.end_date is None or (
            lease.end_date is not None and data.end_date > lease.end_date
        )
        if longer:
            room = _get_room(session, tenant_id, lease.room_id, lock=True)
            _check_capacity(
                session,
                tenant_id,
                room,
                lease.start_date,
                data.end_date,
                lease.seats,
                lease.car_parking,
                lease.scooter_parking,
                lease.id,
            )
        lease.end_date = data.end_date
        changes["end_date"] = True
    for field in ("deposit", "deposit_received_on", "deposit_returned_on", "notes"):
        if field in sent and getattr(data, field) != getattr(lease, field):
            if field == "deposit" and data.deposit is None:
                raise BusinessRuleError("Enter the deposit, or 0.")
            setattr(lease, field, getattr(data, field))
            changes[field] = True
    if lease.deposit_returned_on is not None:
        if lease.deposit_received_on is None:
            raise BusinessRuleError("Record when the deposit was received first.")
        if lease.deposit_returned_on < lease.deposit_received_on:
            raise BusinessRuleError("The deposit cannot be returned before it was received.")
    if changes:
        session.flush()
        audit.record(
            tenant_id=tenant_id,
            actor=actor,
            action="update",
            entity="office_lease",
            entity_id=lease.id,
            changes=changes,
        )
        refresh_space_limits(session, tenant_id, [lease.company_id], today(), actor)
    session.commit()
    return get_lease(session, tenant_id, lease.id)


def void_lease(
    session: Session, tenant_id: uuid.UUID, lease_id: uuid.UUID, data: LeaseVoid, actor: str
) -> LeaseRead:
    """Void a lease made by mistake, before its first day. A lease that has started is ended
    with its last day instead. The row is kept."""
    lease = _get_lease(session, tenant_id, lease_id)
    if lease.status == "voided":
        raise ConflictError("This lease is already voided.")
    if lease.start_date <= today():
        raise BusinessRuleError(
            "This lease has started, so it cannot be voided. Set its last day instead."
        )
    lease.status = "voided"
    lease.voided_reason = data.reason
    session.flush()
    audit.record(
        tenant_id=tenant_id,
        actor=actor,
        action="void",
        entity="office_lease",
        entity_id=lease.id,
        changes={"status": "voided"},
    )
    refresh_space_limits(session, tenant_id, [lease.company_id], today(), actor)
    session.commit()
    return get_lease(session, tenant_id, lease.id)


# Space limits (Directory)


def refresh_space_limits(
    session: Session,
    tenant_id: uuid.UUID,
    company_ids: Iterable[uuid.UUID],
    on: date,
    actor: str,
) -> int:
    """Set each company's space limits to the parking of its leases running on `on`; release
    them (staff may type them again) for a company that no longer leases a room. Returns the
    companies changed. Flushes; the caller commits."""
    ids = set(company_ids)
    if not ids:
        return 0
    running = session.scalars(
        select(RoomLease).where(
            RoomLease.tenant_id == tenant_id,
            RoomLease.company_id.in_(ids),
            RoomLease.status == "active",
            RoomLease.start_date <= on,
            or_(RoomLease.end_date.is_(None), RoomLease.end_date >= on),
        )
    ).all()
    flagged = directory.companies_with_limits_from_leases(session, tenant_id)
    companies = directory.get_companies(session, tenant_id, ids)
    changed = 0
    for company_id in sorted(ids):
        company = companies.get(company_id)
        if company is None:
            continue
        mine = [r for r in running if r.company_id == company_id]
        if mine:
            car = sum(r.car_parking for r in mine)
            scooter = sum(r.scooter_parking for r in mine)
            if (
                company.space_limit_from_leases
                and company.car_space_limit == car
                and company.scooter_space_limit == scooter
            ):
                continue
            directory.set_space_limits_from_leases(
                session, tenant_id, company_id, car=car, scooter=scooter, actor=actor
            )
        elif company_id in flagged:
            directory.set_space_limits_from_leases(
                session, tenant_id, company_id, car=None, scooter=None, actor=actor
            )
        else:
            continue
        changed += 1
    return changed


def refresh_all_space_limits(session: Session, tenant_id: uuid.UUID, on: date) -> int:
    """The daily pass: every company with a lease, or whose limits still come from leases."""
    with_leases = set(
        session.scalars(
            select(RoomLease.company_id)
            .where(RoomLease.tenant_id == tenant_id, RoomLease.status == "active")
            .distinct()
        ).all()
    )
    ids = with_leases | directory.companies_with_limits_from_leases(session, tenant_id)
    changed = refresh_space_limits(session, tenant_id, ids, on, SYSTEM_ACTOR)
    session.commit()
    return changed


# Rooms (called by service.update_room and delete_room)


def check_room_change(
    session: Session,
    tenant_id: uuid.UUID,
    room: Room,
    *,
    kind: str,
    max_seats: int,
    car_parking: int,
    scooter_parking: int,
    status: str,
) -> None:
    """Refuse a room change that its current or future leases cannot keep: a new kind, fewer
    seats or parking than leased on some day ahead, or making it inactive."""
    ahead = _leases_from(session, tenant_id, room.id, today(), None)
    if not ahead:
        return
    if kind != room.kind:
        raise BusinessRuleError(
            "This room has current or future leases, so its type cannot change. End them first."
        )
    if status != "active":
        raise BusinessRuleError(
            "This room has current or future leases, so it cannot be made inactive. End them first."
        )
    seats, car, scooter = _peak(ahead, today(), None)
    if kind == RoomKind.cowork and max_seats < seats:
        raise BusinessRuleError(
            f"Its leases use {seats} seats on some day ahead; keep at least that."
        )
    if car_parking < car or scooter_parking < scooter:
        raise BusinessRuleError(
            f"Its leases use {car} car and {scooter} scooter spaces on some day ahead; "
            "keep at least that."
        )


def room_has_leases(session: Session, tenant_id: uuid.UUID, room_id: uuid.UUID) -> bool:
    return (
        session.scalar(
            select(RoomLease.id)
            .where(RoomLease.tenant_id == tenant_id, RoomLease.room_id == room_id)
            .limit(1)
        )
        is not None
    )


# Helpers


def _check_capacity(
    session: Session,
    tenant_id: uuid.UUID,
    room: Room,
    start: date,
    end: date | None,
    seats: int | None,
    car: int,
    scooter: int,
    exclude_id: uuid.UUID | None,
) -> None:
    """Refuse a lease of [start, end] that would overbook the room on any day. The caller
    holds the room row locked."""
    if car > room.car_parking or scooter > room.scooter_parking:
        raise BusinessRuleError(
            f"The room allows {room.car_parking} car and {room.scooter_parking} scooter spaces."
        )
    others = [
        lease
        for lease in _leases_from(session, tenant_id, room.id, start, end)
        if lease.id != exclude_id
    ]
    if room.kind == RoomKind.private_office:
        if others:
            first = min(others, key=lambda lease: lease.start_date)
            names = directory.get_companies(session, tenant_id, [first.company_id])
            name = names[first.company_id].name if first.company_id in names else "another company"
            raise ConflictError(
                f"{room.name} is already leased to {name} from {_day(first.start_date)}"
                f"{' to ' + _day(first.end_date) if first.end_date else ''}."
            )
        return
    if (seats or 0) > room.max_seats:
        raise BusinessRuleError(f"{room.name} has {room.max_seats} seats.")
    for day in _points(others, start):
        on_day = [lease for lease in others if _runs_on(lease, day)]
        used = sum(lease.seats or 0 for lease in on_day) + (seats or 0)
        used_car = sum(lease.car_parking for lease in on_day) + car
        used_scooter = sum(lease.scooter_parking for lease in on_day) + scooter
        if used > room.max_seats:
            raise ConflictError(
                f"On {_day(day)} {room.name} would have {used} of {room.max_seats} seats leased. "
                f"{max(0, room.max_seats - used + (seats or 0))} are free then."
            )
        if used_car > room.car_parking or used_scooter > room.scooter_parking:
            raise ConflictError(
                f"On {_day(day)} {room.name}'s leases would use {used_car} of "
                f"{room.car_parking} car and {used_scooter} of {room.scooter_parking} scooter "
                "spaces."
            )


def _leases_from(
    session: Session, tenant_id: uuid.UUID, room_id: uuid.UUID, start: date, end: date | None
) -> list[RoomLease]:
    """The room's active leases that run on some day of [start, end] (end None: no end)."""
    query = select(RoomLease).where(
        RoomLease.tenant_id == tenant_id,
        RoomLease.room_id == room_id,
        RoomLease.status == "active",
        or_(RoomLease.end_date.is_(None), RoomLease.end_date >= start),
    )
    if end is not None:
        query = query.where(RoomLease.start_date <= end)
    return list(session.scalars(query).all())


def _points(leases: list[RoomLease], start: date) -> list[date]:
    """The days on which use can be highest: the window's first day, and each later start."""
    return sorted({start} | {lease.start_date for lease in leases if lease.start_date > start})


def _runs_on(lease: RoomLease, day: date) -> bool:
    return lease.start_date <= day and (lease.end_date is None or lease.end_date >= day)


def _peak(leases: list[RoomLease], start: date, end: date | None) -> tuple[int, int, int]:
    """The most seats, car and scooter spaces the leases use on any one day from `start`."""
    best = (0, 0, 0)
    for day in _points(leases, start):
        on_day = [lease for lease in leases if _runs_on(lease, day)]
        best = (
            max(best[0], sum(lease.seats or 0 for lease in on_day)),
            max(best[1], sum(lease.car_parking for lease in on_day)),
            max(best[2], sum(lease.scooter_parking for lease in on_day)),
        )
    return best


def _day(value: date) -> str:
    return f"{value.day} {value:%b %Y}"


def _get_room(
    session: Session, tenant_id: uuid.UUID, room_id: uuid.UUID, *, lock: bool = False
) -> Room:
    query = select(Room).where(Room.tenant_id == tenant_id, Room.id == room_id)
    room = session.scalar(query.with_for_update() if lock else query)
    if room is None:
        raise NotFoundError("Room not found.")
    return room


def _get_lease(session: Session, tenant_id: uuid.UUID, lease_id: uuid.UUID) -> RoomLease:
    lease = session.scalar(
        select(RoomLease)
        .where(RoomLease.tenant_id == tenant_id, RoomLease.id == lease_id)
        .with_for_update()
    )
    if lease is None:
        raise NotFoundError("Lease not found.")
    return lease


def _reads(session: Session, tenant_id: uuid.UUID, rows) -> list[LeaseRead]:
    if not rows:
        return []
    rooms = {
        r.id: r
        for r in session.scalars(
            select(Room).where(Room.tenant_id == tenant_id, Room.id.in_({x.room_id for x in rows}))
        )
    }
    floors = {
        f.id: f
        for f in session.scalars(
            select(Floor).where(
                Floor.tenant_id == tenant_id, Floor.id.in_({r.floor_id for r in rooms.values()})
            )
        )
    }
    companies = directory.get_companies(session, tenant_id, {x.company_id for x in rows})
    on = today()
    reads = []
    for lease in rows:
        room = rooms[lease.room_id]
        company = companies.get(lease.company_id)
        reads.append(
            LeaseRead(
                id=lease.id,
                room_id=room.id,
                room_name=room.name,
                floor_id=room.floor_id,
                floor_name=floors[room.floor_id].name,
                company_id=lease.company_id,
                company_name=company.name if company else "Unknown company",
                kind=RoomKind(lease.kind),
                seats=lease.seats,
                car_parking=lease.car_parking,
                scooter_parking=lease.scooter_parking,
                monthly_fee=lease.monthly_fee,
                seat_fee=lease.seat_fee,
                service_fee=lease.service_fee,
                deposit=lease.deposit,
                deposit_received_on=lease.deposit_received_on,
                deposit_returned_on=lease.deposit_returned_on,
                start_date=lease.start_date,
                end_date=lease.end_date,
                status=lease_status(lease, on),
                voided_reason=lease.voided_reason,
                notes=lease.notes,
            )
        )
    return reads
