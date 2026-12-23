"""A request's waitlist entries, one per vehicle still without a space (US-08, DC-81).

A request for several vehicles waits in every queue it needs at once: a scooter in the
scooter queue and a car in the car queue, two scooters as two entries. Each vehicle of the
request still without a space (`waiting_vehicles`: the vehicles of the email, less those an
allocation from the request already holds) is paired with one of the request's active
entries of its type (`pair`: the same plate first, then in the email's order), so approval
uses the space held for that vehicle's own entry (US-09) and takes only that entry out of
the queue.

`sync` keeps the entries in step with the request, in the caller's transaction:

- vehicles beyond the free spaces of their type join its queue (`parking.join_waitlist`
  with the entry's number), at the request's time: the time it first joined, so a vehicle
  that joins later (a reply adds it, or staff left it for later) is not put behind
  customers who asked after. Not beyond the lease limit, and not for a type whose entry
  staff removed or whose offer the customer turned down (staff decide from there);
- an entry with no vehicle left for it (a reply drops a vehicle, or changes its type) is
  withdrawn, a held space last. A space freed meanwhile never takes an entry out: the
  vehicle keeps its place until it is approved.

The links (`RequestWaitlistEntry`) also keep an entry the customer was already on from
another request (a new thread), as `requests.waitlist_entry_id` did for one entry.
"""

import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from deeco.core import audit
from deeco.core.exceptions import BusinessRuleError, NotFoundError
from deeco.modules.channels import analysis
from deeco.modules.channels.analysis import Extracted
from deeco.modules.channels.models import RequestWaitlistEntry
from deeco.modules.directory import service as directory
from deeco.modules.parking import service as parking
from deeco.modules.parking.schemas import (
    ParkedVehicle,
    VehicleType,
    WaitlistEntryRead,
    WaitlistJoin,
)

logger = logging.getLogger("deeco.channels.request_waitlist")

# Why an entry left the queue, shown on the Waitlist page (Vietnamese, as Parking's own).
VEHICLE_DROPPED_REASON = "Yêu cầu không còn xe này."
# DC-80 withdrew a queued request that changed to several vehicles; such a request joins
# again now, like one whose vehicle type changed or whose vehicle was dropped.
SEVERAL_VEHICLES_REASON = "Yêu cầu đã đổi sang nhiều xe: nhân viên xử lý."
# US-31: the customer no longer wants the request. Not automatic: a request that asks again
# later is left to staff.
CUSTOMER_WITHDREW_REASON = "Khách hàng không còn nhu cầu."
_AUTOMATIC_REASONS = {
    VEHICLE_DROPPED_REASON,
    SEVERAL_VEHICLES_REASON,
    parking.TYPE_CHANGED_REASON,
}


@dataclass(frozen=True)
class Waiting:
    """A vehicle of the request with no space from it yet."""

    vehicle_type: str
    # Normalised; None until the customer gives it.
    plate: str | None
    # Its index in the email's vehicle list (`analysis.vehicle_list`); None for a vehicle
    # the email counts but does not describe ("2 scooters").
    index: int | None


def waiting_vehicles(
    extracted: Extracted | None, allocations: list[ParkedVehicle]
) -> dict[str, list[Waiting]]:
    """Per vehicle type, the request's vehicles still without a space, in the email's order.
    The listed vehicles when the email describes them, else the counts. An allocation from
    the request takes the vehicle with its plate, or else the first one without a match."""
    listed = analysis.vehicle_list(extracted)
    vehicles: list[Waiting] = []
    if extracted is not None and extracted.vehicles:
        vehicles = [
            Waiting(v.vehicle_type, _plate(v.plate.normalized) if v.plate else None, i)
            for i, v in enumerate(listed)
            if v.vehicle_type
        ]
    else:
        counts = analysis.requested_vehicles(extracted)
        # One vehicle: its plate is the request's. Counts alone name no plate.
        single = len(counts) == 1 and counts[0][1] == 1
        plate = (
            _plate(extracted.plate.normalized) if single and extracted and extracted.plate else None
        )
        for vehicle_type, count in counts:
            vehicles += [Waiting(vehicle_type, plate, None) for _ in range(count)]
    out: dict[str, list[Waiting]] = {}
    for vehicle in vehicles:
        out.setdefault(vehicle.vehicle_type, []).append(vehicle)
    for vehicle_type, of_type in out.items():
        held = [a for a in allocations if a.vehicle_type == vehicle_type]
        plates = {directory.normalize_plate(a.plate) for a in held}
        left = [v for v in of_type if not (v.plate and v.plate in plates)]
        unmatched = len(held) - (len(of_type) - len(left))
        out[vehicle_type] = left[max(unmatched, 0) :]
    return {t: v for t, v in out.items() if v}


def pair(
    waiting: list[Waiting], entries: list[WaitlistEntryRead]
) -> tuple[list[tuple[Waiting, WaitlistEntryRead | None]], list[WaitlistEntryRead]]:
    """Pair one type's waiting vehicles with that type's active entries: the same plate
    first, then the rest in order (the email's for vehicles, the entry number's for entries).
    Returns each vehicle with its entry or None, and the entries with no vehicle."""
    free = sorted(entries, key=lambda e: (e.request_vehicle, e.queued_at))
    by_vehicle: dict[int, WaitlistEntryRead] = {}
    for i, vehicle in enumerate(waiting):
        match = next((e for e in free if vehicle.plate and e.plate == vehicle.plate), None)
        if match is not None:
            by_vehicle[i] = match
            free.remove(match)
    for i, vehicle in enumerate(waiting):
        if i in by_vehicle:
            continue
        # A plate on both sides that differs is another vehicle.
        match = next((e for e in free if not (vehicle.plate and e.plate)), None)
        if match is not None:
            by_vehicle[i] = match
            free.remove(match)
    return [(v, by_vehicle.get(i)) for i, v in enumerate(waiting)], free


def entry_ids(session: Session, tenant_id: uuid.UUID, request_id: uuid.UUID) -> list[uuid.UUID]:
    """The request's linked entries, oldest link first."""
    return list(
        session.scalars(
            select(RequestWaitlistEntry.entry_id)
            .where(
                RequestWaitlistEntry.tenant_id == tenant_id,
                RequestWaitlistEntry.request_id == request_id,
            )
            .order_by(RequestWaitlistEntry.created_at, RequestWaitlistEntry.id)
        )
    )


def entries(
    session: Session, tenant_id: uuid.UUID, request_id: uuid.UUID
) -> list[WaitlistEntryRead]:
    """Every entry the request joined or found, with its place (None once it left)."""
    return parking.get_waitlist_entries(
        session, tenant_id, entry_ids(session, tenant_id, request_id)
    )


def active(found: list[WaitlistEntryRead]) -> list[WaitlistEntryRead]:
    return [e for e in found if e.position is not None]


def entry_for_vehicle(
    extracted: Extracted | None,
    allocations: list[ParkedVehicle],
    found: list[WaitlistEntryRead],
    index: int | None,
) -> WaitlistEntryRead | None:
    """The active entry of the request's vehicle `index` (the email's order; None for a
    request for one vehicle), or None when it has none."""
    waiting = waiting_vehicles(extracted, allocations)
    for vehicle_type, of_type in waiting.items():
        pairs, _ = pair(of_type, [e for e in active(found) if e.vehicle_type.value == vehicle_type])
        for vehicle, entry in pairs:
            if index is None or vehicle.index == index:
                return entry
    return None


def link(
    session: Session, tenant_id: uuid.UUID, request_id: uuid.UUID, entry_id: uuid.UUID, actor: str
) -> bool:
    """Link the entry to the request, once. True when the link is new. Flushes."""
    exists = session.scalar(
        select(RequestWaitlistEntry.id).where(
            RequestWaitlistEntry.tenant_id == tenant_id,
            RequestWaitlistEntry.request_id == request_id,
            RequestWaitlistEntry.entry_id == entry_id,
        )
    )
    if exists is not None:
        return False
    session.add(
        RequestWaitlistEntry(
            tenant_id=tenant_id,
            request_id=request_id,
            entry_id=entry_id,
            created_by=actor,
            # The clock, not the transaction start: links made together keep their order
            # (the waitlist emails' keys name the newest).
            created_at=datetime.now(UTC),
        )
    )
    session.flush()
    return True


@dataclass(frozen=True)
class Synced:
    # Entries new to the request (joined, or found from another request), in join order.
    joined: list[WaitlistJoin]
    left: list[uuid.UUID]


def sync(
    session: Session,
    tenant_id: uuid.UUID,
    *,
    request_id: uuid.UUID,
    member_id: uuid.UUID | None,
    company_id: uuid.UUID | None,
    extracted: Extracted | None,
    free: dict[str, int],
    start: date,
    actor: str,
    reason: str,
    leave_out: frozenset[int] = frozenset(),
    join: bool = True,
) -> Synced:
    """Queue the request's vehicles beyond the free spaces of their type (`free`: the free
    count per type from `start`), and withdraw entries with no vehicle left. `leave_out`:
    vehicles staff took off the approval (the email names them but gives no plate). Without
    `join` no vehicle is queued, only existing entries kept in step (DC-100). Flushes; the
    caller commits. `reason` goes into the audit (`check`, `left_for_later`)."""
    allocations = parking.list_request_allocations(session, tenant_id, request_id)
    waiting = {
        t: kept
        for t, of_type in waiting_vehicles(extracted, allocations).items()
        if (kept := [v for v in of_type if v.index is None or v.index not in leave_out])
    }
    found = entries(session, tenant_id, request_id)
    queued = active(found)
    left: list[uuid.UUID] = []
    joined: list[WaitlistJoin] = []

    # A type the request no longer asks for: its entries leave.
    for entry in queued:
        if entry.vehicle_type.value not in waiting and entry.request_id == request_id:
            _leave(session, tenant_id, request_id, entry, parking.TYPE_CHANGED_REASON, actor)
            left.append(entry.id)

    place = _request_time(found, request_id)
    for vehicle_type, of_type in waiting.items():
        mine = [e for e in queued if e.vehicle_type.value == vehicle_type]
        pairs, spare = pair(of_type, mine)
        # A vehicle dropped: an entry with no vehicle leaves, a held space last.
        extra = len(mine) - len(of_type)
        if extra > 0:
            spare.sort(key=lambda e: parking.get_entry_hold(session, tenant_id, e.id) is not None)
            for entry in spare[:extra]:
                if entry.request_id == request_id:
                    _leave(session, tenant_id, request_id, entry, VEHICLE_DROPPED_REASON, actor)
                    left.append(entry.id)
        for vehicle, entry in pairs:
            if entry is not None and vehicle.plate and entry.plate is None:
                _join(
                    session, tenant_id, request_id, member_id, vehicle, entry.request_vehicle, actor
                )
        if member_id is None or not join:
            continue
        target = _target(
            session, tenant_id, company_id, vehicle_type, len(of_type), free, start, request_id
        )
        unpaired = [v for v, e in pairs if e is None]
        wanted = min(max(target - (len(of_type) - len(unpaired)), 0), len(unpaired))
        if wanted == 0 or _staff_decide(found, request_id, vehicle_type):
            continue
        used = {e.request_vehicle for e in mine if e.id not in left}
        number = 0
        for vehicle in unpaired[:wanted]:
            number += 1
            while number in used:
                number += 1
            result = _join(
                session, tenant_id, request_id, member_id, vehicle, number, actor, place=place
            )
            if result is None:
                break
            used.add(number)
            if link(session, tenant_id, request_id, result.entry.id, actor):
                joined.append(result)
                audit.record(
                    tenant_id=tenant_id,
                    actor=actor,
                    action="join_waitlist",
                    entity="request",
                    entity_id=request_id,
                    changes={
                        "entry_id": result.entry.id,
                        "outcome": result.outcome,
                        "position": result.entry.position,
                        "vehicle_type": vehicle_type,
                        "request_vehicle": number,
                        "reason": reason,
                        "kept_place": place is not None,
                    },
                )
            if place is None:
                place = result.entry.queued_at
    return Synced(joined=joined, left=left)


def leave_approved(
    session: Session,
    tenant_id: uuid.UUID,
    request_id: uuid.UUID,
    extracted: Extracted | None,
    allocations: list[ParkedVehicle],
    indexes: list[int] | None,
    actor: str,
) -> list[uuid.UUID]:
    """The vehicles just approved have a space: their own entries leave the queue as
    `allocated`. `allocations` and `indexes` are from before the approval (`indexes`: the
    vehicles approved, in the email's order; None for a request for one vehicle). Flushes;
    the caller commits."""
    found = active(entries(session, tenant_id, request_id))
    if not found:
        return []
    waiting = waiting_vehicles(extracted, allocations)
    done: list[uuid.UUID] = []
    for vehicle_type, of_type in waiting.items():
        pairs, _ = pair(of_type, [e for e in found if e.vehicle_type.value == vehicle_type])
        for vehicle, entry in pairs:
            if entry is None or (indexes is not None and vehicle.index not in indexes):
                continue
            parking.leave_waitlist(
                session,
                tenant_id,
                entry.id,
                status="allocated",
                reason=None,
                actor=actor,
                commit=False,
            )
            done.append(entry.id)
    return done


def leave_all(
    session: Session, tenant_id: uuid.UUID, request_id: uuid.UUID, reason: str, actor: str
) -> list[uuid.UUID]:
    """Every entry of the request still in a queue leaves it as `withdrawn` (US-31: the
    customer withdrew the request). An entry another request links too (the customer was
    already on the queue from it) stays. Flushes; the caller commits."""
    shared = set(
        session.scalars(
            select(RequestWaitlistEntry.entry_id).where(
                RequestWaitlistEntry.tenant_id == tenant_id,
                RequestWaitlistEntry.request_id != request_id,
            )
        )
    )
    found = [e for e in active(entries(session, tenant_id, request_id)) if e.id not in shared]
    for entry in found:
        _leave(session, tenant_id, request_id, entry, reason, actor)
    return [e.id for e in found]


# Helpers


def _plate(value: str) -> str:
    """Normalised as Parking stores an entry's plate (Directory's rule), so they compare."""
    return directory.normalize_plate(value)


def _request_time(found: list[WaitlistEntryRead], request_id: uuid.UUID) -> datetime | None:
    """When the request first joined the queue: a vehicle joining later keeps that place."""
    own = [e.queued_at for e in found if e.request_id == request_id]
    return min(own) if own else None


def _target(
    session: Session,
    tenant_id: uuid.UUID,
    company_id: uuid.UUID | None,
    vehicle_type: str,
    count: int,
    free: dict[str, int],
    start: date,
    request_id: uuid.UUID,
) -> int:
    """How many of the type's waiting vehicles should be queued: those beyond the free
    spaces, within what the company's lease still allows."""
    spare = free.get(vehicle_type, 0)
    target = max(count - spare, 0)
    if company_id is None or target == 0:
        return target
    use = parking.company_space_use(
        session, tenant_id, company_id, vehicle_type, start, ignore_request_id=request_id
    )
    if use is None:
        return target
    return min(target, max(use.room - min(spare, count), 0))


def _staff_decide(found: list[WaitlistEntryRead], request_id: uuid.UUID, vehicle_type: str) -> bool:
    """Staff took one of the request's entries of this type out of the queue, the customer
    turned an offer down, or an entry found from another request left it (that request was
    approved): the type does not join again by itself."""
    for entry in found:
        if entry.vehicle_type.value != vehicle_type or entry.position is not None:
            continue
        if entry.request_id != request_id:
            return True
        if entry.status in ("removed", "declined", "expired"):
            return True
        if entry.status == "withdrawn" and entry.status_reason not in _AUTOMATIC_REASONS:
            return True
    return False


def _join(
    session: Session,
    tenant_id: uuid.UUID,
    request_id: uuid.UUID,
    member_id: uuid.UUID | None,
    vehicle: Waiting,
    number: int,
    actor: str,
    *,
    place: datetime | None = None,
) -> WaitlistJoin | None:
    if member_id is None:
        return None
    try:
        with session.begin_nested():
            return parking.join_waitlist(
                session,
                tenant_id,
                member_id=member_id,
                vehicle_type=VehicleType(vehicle.vehicle_type),
                plate=vehicle.plate,
                request_id=request_id,
                actor=actor,
                request_vehicle=number,
                # The request's time, a microsecond per number: its vehicles keep their order.
                keep_place_from=place + timedelta(microseconds=number) if place else None,
            )
    except (BusinessRuleError, NotFoundError) as exc:
        # A member or company deactivated since the sender was matched.
        logger.warning("waitlist not joined request=%s reason=%s", request_id, exc)
        return None


def _leave(
    session: Session,
    tenant_id: uuid.UUID,
    request_id: uuid.UUID,
    entry: WaitlistEntryRead,
    reason: str,
    actor: str,
) -> None:
    parking.leave_waitlist(
        session, tenant_id, entry.id, status="withdrawn", reason=reason, actor=actor, commit=False
    )
    audit.record(
        tenant_id=tenant_id,
        actor=actor,
        action="leave_waitlist",
        entity="request",
        entity_id=request_id,
        changes={"entry_id": entry.id, "reason": reason},
    )
    logger.info("waitlist entry withdrawn request=%s entry=%s", request_id, entry.id)
