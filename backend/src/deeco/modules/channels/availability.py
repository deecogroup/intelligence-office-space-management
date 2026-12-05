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
Parking's code only; the AI never states it. `AvailabilityChecked` is raised after commit;
a count of 0 puts the customer on the waitlist (US-08) in the same transaction, and
`WaitlistJoined` follows.

The queue holds one vehicle per entry, so a request for several vehicles never joins it. A
request already queued that now asks for several (a reply adds a vehicle) leaves the queue
in the same transaction (`withdrawn`, staff decide), unless a space is held for it (US-09):
then the entry and the space are kept, and `WaitlistSeveral` tells staff to approve the
vehicle on the held space and leave the others for later.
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
from deeco.modules.channels import analysis, events, service, statuses
from deeco.modules.channels.analysis import Extracted
from deeco.modules.channels.models import Request, RequestAvailabilityCheck
from deeco.modules.channels.schemas import RequestRead
from deeco.modules.parking import service as parking
from deeco.modules.parking.schemas import SpaceUse, VehicleType, WaitlistJoin

logger = logging.getLogger("deeco.channels.availability")

SYSTEM_ACTOR = service.SYSTEM_ACTOR
CHECKED_TYPE = "new_space"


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
    # US-08: no space, so the customer joins the queue in the same transaction. The queue
    # holds one vehicle per entry: a request for several vehicles is left to staff.
    single = len(wanted) == 1 and wanted[0][1] == 1
    joined = (
        _join_waitlist(session, request, extracted, actor)
        if single and rows[0].free_count == 0 and not _at_limit(session, request, rows[0])
        else None
    )
    kept = None if single else _leave_for_several(session, request, wanted, actor)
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
    if joined is not None:
        events.publish(
            events.WaitlistJoined(
                tenant_id=tenant_id,
                request_id=request_id,
                entry_id=joined.entry.id,
                outcome=joined.outcome,
            )
        )
    if kept is not None:
        events.publish(
            events.WaitlistSeveral(tenant_id=tenant_id, request_id=request_id, entry_id=kept)
        )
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
) -> int | None:
    """US-08 in the reply: the customer's place in the queue, for the draft's free-space
    paragraph, so the customer gets one email instead of the reply and the fixed waitlist
    email. `found` is `free_spaces`' answer. Only when the request asks for one vehicle,
    none is free and the lease has room (as `check_request` joins). With `join` (an
    automatic draft) the customer joins the queue now, as `check_request` would right after
    the draft, and that is committed before the AI call; `WaitlistJoined` still comes from
    the check (staff notice). None when there is no place to tell."""
    if len(found) != 1:
        return None
    vehicle_type, count, free, use = found[0]
    if count != 1 or free != 0 or (use is not None and use.room == 0):
        return None
    tenant_id = request.tenant_id
    entry = (
        parking.get_waitlist_entry(session, tenant_id, request.waitlist_entry_id)
        if request.waitlist_entry_id is not None
        else None
    )
    if (
        entry is not None
        and entry.position is not None
        and entry.vehicle_type.value == vehicle_type
    ):
        return entry.position
    if not join:
        return None
    joined = _join_waitlist(session, request, extracted, SYSTEM_ACTOR)
    if joined is None or joined.entry.position is None:
        return None
    position = joined.entry.position
    session.commit()
    return position


# Helpers


def _join_waitlist(
    session: Session, request: Request, extracted: Extracted, actor: str
) -> WaitlistJoin | None:
    """Queue the customer for the vehicle type (US-08), or find them already queued, and
    link the entry to the request. Skipped without a member, once a space was approved for
    the request, and when the request's entry has left the queue (staff removed it, or it
    was allocated): staff decide from there."""
    tenant_id = request.tenant_id
    if request.member_id is None:
        return None
    if request.waitlist_entry_id is not None:
        current = parking.get_waitlist_entry(session, tenant_id, request.waitlist_entry_id)
        if current is not None and current.position is None:
            return None
    if parking.list_request_allocations(session, tenant_id, request.id):
        return None
    [(vehicle_type, _)] = analysis.requested_vehicles(extracted)
    try:
        with session.begin_nested():
            joined = parking.join_waitlist(
                session,
                tenant_id,
                member_id=request.member_id,
                vehicle_type=VehicleType(vehicle_type),
                plate=extracted.plate.normalized if extracted.plate else None,
                request_id=request.id,
                actor=actor,
            )
    except (BusinessRuleError, NotFoundError) as exc:
        # A member or company deactivated since the sender was matched.
        logger.warning("waitlist not joined request=%s reason=%s", request.id, exc)
        return None
    request.waitlist_entry_id = joined.entry.id
    audit.record(
        tenant_id=tenant_id,
        actor=actor,
        action="join_waitlist",
        entity="request",
        entity_id=request.id,
        changes={
            "entry_id": joined.entry.id,
            "outcome": joined.outcome,
            "position": joined.entry.position,
        },
    )
    return joined


# Why the entry left the queue, shown on the Waitlist page (Vietnamese, as Parking's own).
SEVERAL_VEHICLES_REASON = "Yêu cầu đã đổi sang nhiều xe: nhân viên xử lý."


def _leave_for_several(
    session: Session, request: Request, wanted: list[tuple[str, int]], actor: str
) -> uuid.UUID | None:
    """The request asks for several vehicles now, but its entry is still in the queue (it
    joined for one). Without a held space the entry is withdrawn: staff handle the request,
    as any request for several. With a space held for it (US-09) the entry stays, so the
    customer keeps the space; returns the entry's id for the staff notice."""
    if request.waitlist_entry_id is None:
        return None
    tenant_id = request.tenant_id
    entry = parking.get_waitlist_entry(session, tenant_id, request.waitlist_entry_id)
    if entry is None or entry.position is None:
        return None
    vehicles = sum(count for _, count in wanted)
    if parking.get_entry_hold(session, tenant_id, entry.id) is not None:
        logger.info(
            "waitlist entry kept request=%s entry=%s vehicles=%s reason=space_held",
            request.id,
            entry.id,
            vehicles,
        )
        return entry.id
    parking.leave_waitlist(
        session,
        tenant_id,
        entry.id,
        status="withdrawn",
        reason=SEVERAL_VEHICLES_REASON,
        actor=actor,
        commit=False,
    )
    audit.record(
        tenant_id=tenant_id,
        actor=actor,
        action="leave_waitlist",
        entity="request",
        entity_id=request.id,
        changes={"entry_id": entry.id, "reason": "several_vehicles", "vehicles": vehicles},
    )
    logger.info(
        "waitlist entry withdrawn request=%s entry=%s vehicles=%s", request.id, entry.id, vehicles
    )
    return None


def _at_limit(session: Session, request: Request, row: RequestAvailabilityCheck) -> bool:
    """The company already uses every space of this type its lease allows: a free space
    would not help, so the customer is not queued for one (staff talk to the company)."""
    if request.company_id is None:
        return False
    use = parking.company_space_use(
        session,
        request.tenant_id,
        request.company_id,
        row.vehicle_type,
        row.start_date,
        ignore_request_id=request.id,
    )
    return use is not None and use.room == 0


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


def _start_date(extracted: Extracted, today: date) -> tuple[date, str]:
    """The start date the customer asked for, when code could read it; otherwise the
    earliest date a card can be ready."""
    value = extracted.start_date
    if value is not None and value.value is not None and not value.ambiguous:
        return value.value, "requested"
    return parking.earliest_start_date(today), "earliest"
