"""US-05 (#46): check for a free space first.

When a New space request is labelled (`RequestLabelled`), or its details are read again
(`RequestDetailsUpdated`: a customer reply or a staff relabel), code asks Parking for the
spaces free for the vehicle type from the start date onwards and stores the answer on the
request: the free count, up to ten candidate spaces and the time of the check.

Without a vehicle type no check runs: the draft asks for it (`replies.instruction_for`)
and the check runs when the answer arrives. Without a start date code can read (missing,
ambiguous like 03/04, or not in the email) the check uses the first date a card can be
ready (`parking.service.earliest_start_date`), and says so.

The result is a snapshot: approval (US-07) checks again. Availability is decided in
Parking's code only; the AI never states it. `AvailabilityChecked` is raised after commit.
Vehicles beyond the free spaces of their type no longer join its waitlist (US-08) by
themselves (`AUTO_JOIN_WAITLIST`, DC-100). A request's existing entries are kept in step in the
same transaction (`request_waitlist.sync`, DC-81): an entry whose vehicle the request no longer
asks for leaves the queue.
"""

import logging
import uuid
from collections.abc import Callable
from datetime import date

from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from deeco.core import audit
from deeco.core.exceptions import BusinessRuleError, NotFoundError
from deeco.core.tenancy import set_tenant
from deeco.modules.channels import analysis, events, request_waitlist, service, statuses
from deeco.modules.channels.analysis import Extracted
from deeco.modules.channels.models import Request, RequestAvailabilityCheck
from deeco.modules.channels.schemas import RequestRead
from deeco.modules.parking import service as parking
from deeco.modules.parking.schemas import SpaceUse, VehicleType

logger = logging.getLogger("deeco.channels.availability")

SYSTEM_ACTOR = service.SYSTEM_ACTOR
CHECKED_TYPE = "new_space"
# DC-100: BeBee is removing the waiting list, so a request with no space no longer joins it by
# itself. Entries already in the queue stay in step with their request until it is removed.
AUTO_JOIN_WAITLIST = False


def check_request(
    session: Session,
    tenant_id: uuid.UUID,
    request_id: uuid.UUID,
    *,
    trigger: str = "labelled",
    actor: str = SYSTEM_ACTOR,
    today: date | None = None,
) -> RequestAvailabilityCheck | None:
    """Check for a free space and store the result: one row per vehicle type the request
    asks for (several when the email asks for, say, scooters and cars). Returns the first
    new row, or None when the request is not a New space request, is closed, or has no
    vehicle type yet (the check waits for it). A staff check raises `BusinessRuleError`
    instead of skipping. Commits, then publishes `AvailabilityChecked` per row."""
    request = session.scalar(
        select(Request)
        .where(Request.tenant_id == tenant_id, Request.id == request_id)
        .with_for_update()
    )
    if request is None:
        raise NotFoundError("Request not found.")
    extracted = Extracted.model_validate(request.extracted) if request.extracted else None
    problem = _cannot_check(request, extracted)
    if problem is not None:
        session.rollback()
        if trigger == "staff":
            raise BusinessRuleError(problem)
        return None
    assert extracted is not None
    wanted = analysis.requested_vehicles(extracted)
    assert wanted

    start_date, source = _start_date(extracted, today or parking.tenant_today())
    rows: list[RequestAvailabilityCheck] = []
    for vehicle_type, count in wanted:
        # US-24: spaces held for this request are its own, not taken.
        result = parking.check_availability(
            session, tenant_id, VehicleType(vehicle_type), start_date, for_request_id=request_id
        )
        row = RequestAvailabilityCheck(
            tenant_id=tenant_id,
            request_id=request_id,
            trigger=trigger,
            vehicle_type=result.vehicle_type.value,
            start_date=result.start_date,
            start_date_source=source,
            free_count=result.free_count,
            candidates=[c.model_dump(mode="json") for c in result.candidates],
            checked_at=result.checked_at,
            created_by=actor,
        )
        session.add(row)
        session.flush()
        audit.record(
            tenant_id=tenant_id,
            actor=actor,
            action="check_availability",
            entity="request",
            entity_id=request_id,
            changes={
                "check_id": row.id,
                "vehicle_type": row.vehicle_type,
                "requested_count": count,
                "start_date": row.start_date.isoformat(),
                "free_count": row.free_count,
            },
        )
        rows.append(row)
    # US-08: vehicles with no space join the queue of their type in the same transaction,
    # one entry each (DC-81).
    synced = _sync_waitlist(
        session, request, extracted, {r.vehicle_type: r.free_count for r in rows}, start_date, actor
    )
    session.commit()
    for row in rows:
        logger.info(
            "availability checked request=%s vehicle_type=%s free=%s",
            request_id,
            row.vehicle_type,
            row.free_count,
        )
        events.publish(
            events.AvailabilityChecked(
                tenant_id=tenant_id,
                request_id=request_id,
                check_id=row.id,
                vehicle_type=row.vehicle_type,
                free_count=row.free_count,
            )
        )
    # Also with no new entry (the automatic reply joined first, or another check): the
    # waitlist emails are keyed, so a repeat sends nothing twice.
    queued = (
        request_waitlist.active(request_waitlist.entries(session, tenant_id, request_id))
        if synced is not None
        else []
    )
    if queued:
        events.publish(
            events.WaitlistJoined(
                tenant_id=tenant_id,
                request_id=request_id,
                entry_id=(synced.joined[0].entry if synced and synced.joined else queued[-1]).id,
                outcome=synced.joined[0].outcome if synced and synced.joined else "same_request",
            )
        )
    session.rollback()
    return rows[0]


def check_again(
    session: Session, tenant_id: uuid.UUID, request_id: uuid.UUID, *, actor: str
) -> RequestRead:
    """Staff check again: the stored result is a snapshot, a space may be taken since."""
    check_request(session, tenant_id, request_id, trigger="staff", actor=actor)
    return service.get_request(session, tenant_id, request_id)


# Event wiring


def register(engine: Engine) -> Callable[[], None]:
    """Check every labelled New space request, and again when its details change. Returns
    a function that unsubscribes. In process until the job queue (#21), like labelling."""

    def run(tenant_id: uuid.UUID, request_id: uuid.UUID, trigger: str) -> None:
        with Session(engine) as session:
            set_tenant(session, tenant_id)
            check_request(session, tenant_id, request_id, trigger=trigger)

    def on_labelled(event: events.Event) -> None:
        assert isinstance(event, events.RequestLabelled)
        if event.type == CHECKED_TYPE:
            run(event.tenant_id, event.request_id, "labelled")

    def on_details_updated(event: events.Event) -> None:
        assert isinstance(event, events.RequestDetailsUpdated)
        run(event.tenant_id, event.request_id, "details_updated")

    events.subscribe(events.RequestLabelled, on_labelled)
    events.subscribe(events.RequestDetailsUpdated, on_details_updated)

    def unsubscribe() -> None:
        events.unsubscribe(events.RequestLabelled, on_labelled)
        events.unsubscribe(events.RequestDetailsUpdated, on_details_updated)

    return unsubscribe


def waitlist_for_draft(
    session: Session,
    request: Request,
    extracted: Extracted,
    found: list[tuple[str, int, int, SpaceUse | None]],
    *,
    join: bool,
) -> list[tuple[str, str | None, int]] | None:
    """US-08 in the reply: each waiting vehicle's (type, plate as the customer wrote it or
    None, place in the queue), for the draft's free-space paragraph, so the customer gets
    one email instead of the reply and the fixed waitlist email. `found` is `free_spaces`'
    answer. Only when some type has fewer free spaces than asked for and every type's lease
    has room for what was asked (as `check_request` joins); otherwise the fixed email tells
    the places. With `join` (an automatic draft) the vehicles join the queue now, as
    `check_request` would right after the draft, and that is committed before the AI call;
    `WaitlistJoined` still comes from the check (staff notice). None when there is no place
    to tell."""
    if not found or all(free >= count for _, count, free, _ in found):
        return None
    if any(use is not None and use.room < count for _, count, _, use in found):
        return None
    tenant_id = request.tenant_id
    queued = request_waitlist.active(request_waitlist.entries(session, tenant_id, request.id))
    if not queued and join and AUTO_JOIN_WAITLIST:
        start, _ = _start_date(extracted, parking.tenant_today())
        free = {vehicle_type: free for vehicle_type, _, free, _ in found}
        if _sync_waitlist(session, request, extracted, free, start, SYSTEM_ACTOR) is None:
            return None
        session.commit()
        queued = request_waitlist.active(request_waitlist.entries(session, tenant_id, request.id))
    if not queued:
        return None
    plates = {v.plate.normalized: v.plate.text for v in analysis.vehicle_list(extracted) if v.plate}
    return [
        (
            e.vehicle_type.value,
            plates.get(e.plate, e.plate) if e.plate else None,
            e.position or 1,
        )
        for e in queued
    ]


# Helpers


def _sync_waitlist(
    session: Session,
    request: Request,
    extracted: Extracted,
    free: dict[str, int],
    start: date,
    actor: str,
) -> request_waitlist.Synced | None:
    """Queue the request's vehicles with no space, one entry each, and take out entries
    whose vehicle it no longer asks for (`request_waitlist.sync`). Skipped without a member:
    staff match the sender first. Flushes; the caller commits."""
    if request.member_id is None:
        return None
    return request_waitlist.sync(
        session,
        request.tenant_id,
        request_id=request.id,
        member_id=request.member_id,
        company_id=request.company_id,
        extracted=extracted,
        free=free,
        start=start,
        actor=actor,
        reason="check",
        join=AUTO_JOIN_WAITLIST,
    )


def _cannot_check(request: Request, extracted: Extracted | None) -> str | None:
    if request.type != CHECKED_TYPE:
        return "Only New space requests are checked for a free space."
    if statuses.STATUS_GROUP[request.status] == statuses.GROUP_CLOSED:
        return "The request is closed."
    if service.availability_pending(request.type, extracted) is not None:
        return "The vehicle type is missing: ask the customer for it first."
    return None


def free_spaces(
    session: Session,
    tenant_id: uuid.UUID,
    extracted: Extracted,
    company_id: uuid.UUID | None = None,
    today: date | None = None,
    request_id: uuid.UUID | None = None,
) -> tuple[list[tuple[str, int, int, SpaceUse | None]], date | None]:
    """For the draft: (vehicle type, how many asked for, free count, the company's lease use
    or None without a limit) per requested type, and the start date asked for (None when
    none could be read). Reads only, nothing stored: the draft is written when the request
    is labelled, before or after the stored check."""
    start, source = _start_date(extracted, today or parking.tenant_today())
    found = [
        (
            vehicle_type,
            count,
            parking.check_availability(
                session, tenant_id, VehicleType(vehicle_type), start, for_request_id=request_id
            ).free_count,
            parking.company_space_use(
                session, tenant_id, company_id, vehicle_type, start, ignore_request_id=request_id
            )
            if company_id
            else None,
        )
        for vehicle_type, count in analysis.requested_vehicles(extracted)
    ]
    return found, start if source == "requested" else None


def lease_shortfall(
    session: Session, tenant_id: uuid.UUID, request: Request, extracted: Extracted
) -> list[tuple[str, int, int, bool]]:
    """For a reply that still asks for details (DC-100): (vehicle type, how many asked for,
    spaces left, type known) for each type the company's lease has too few spaces left for.
    Vehicles whose type is not known yet could be of any type: a type they may not fit in is
    listed with the total number of vehicles and `type known` False. Reads only."""
    if request.type != CHECKED_TYPE or request.company_id is None:
        return []
    if parking.list_request_allocations(session, tenant_id, request.id):
        # Partly approved: the approved vehicles are already in the company's use.
        return []
    today = parking.tenant_today()
    # The date may be one that has passed (the reply asks for it again).
    start = max(_start_date(extracted, today)[0], today)
    typed = dict(analysis.requested_vehicles(extracted))
    untyped = analysis.untyped_vehicles(extracted)
    total = sum(typed.values()) + untyped
    short = []
    for vehicle_type in VehicleType:
        count = typed.get(vehicle_type.value, 0)
        if count + untyped == 0:
            continue
        use = parking.company_space_use(
            session,
            tenant_id,
            request.company_id,
            vehicle_type,
            start,
            ignore_request_id=request.id,
        )
        if use is None or use.room >= count + untyped:
            continue
        known = use.room < count
        short.append((vehicle_type.value, count if known else total, use.room, known))
    return short


def _start_date(extracted: Extracted, today: date) -> tuple[date, str]:
    """The start date the customer asked for, when code could read it; otherwise the
    earliest date a card can be ready."""
    value = extracted.start_date
    if value is not None and value.value is not None and not value.ambiguous:
        return value.value, "requested"
    return parking.earliest_start_date(today), "earliest"
