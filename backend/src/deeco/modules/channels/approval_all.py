"""Approve every vehicle of a request at once (DC-41).

A request for several vehicles (`Extracted.vehicles`) is approved on one screen: one start
date, a vehicle, space and card per vehicle, and one confirmation email that lists them all,
so the customer is not sent an email per vehicle. Each vehicle's line is worked out like the
one-vehicle screen (`approval.proposal` with `vehicle_index`), with the spaces and cards the
other lines take kept out of its defaults. Approving saves every allocation in one
transaction (all or none), then sends the one reply and closes the request as Sent.

When the customer names more vehicles than they describe ("3 cars", plates for two), the
lines with no plate in the email can be taken off (`removed`): they get no space or card,
are left out of the lease check and the confirmation, and do not keep the request open.

A vehicle with no space it could take now (no type yet, or every free space of its type is
on another line, `ApprovalLine.can_wait`) can be left for later (`later`): the others are
approved, the confirmation says the rest are not confirmed yet, and the request stays open
with staff. This is how a request that joined the waitlist for one vehicle and then asked
for more is approved on the space held for it (US-09).

After such an approval the first vehicle still waiting joins the waitlist (US-08) as the
request's own entry, so a freed space is offered to it like to anyone in the queue. It keeps
the place of the request's earlier entry of the same type (the customer asked then), not the
back of the queue. A request has one active entry, so the others follow one at a time, with
each later approval. Not for a vehicle with no type yet, or when the lease is full (staff
talk to the company).
"""

import logging
import uuid
from collections import Counter
from collections.abc import Callable
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from deeco.core import audit
from deeco.core.exceptions import BusinessRuleError, ConflictError, NotFoundError
from deeco.modules.channels import (
    approval,
    greeting,
    replies,
    replying,
    service,
    statuses,
    templates,
)
from deeco.modules.channels.adapters import ChannelAdapter
from deeco.modules.channels.models import Request
from deeco.modules.channels.schemas import (
    ApprovalAll,
    ApprovalAllChoices,
    ApprovalAllResult,
    ApprovalCheck,
    ApprovalLine,
    ApprovalReply,
    ApproveAllInput,
    ChannelAccountRead,
    EmailVehicle,
    RequestRead,
)
from deeco.modules.directory import service as directory
from deeco.modules.parking import service as parking
from deeco.modules.parking.schemas import VehicleType

logger = logging.getLogger("deeco.channels.approval_all")

# Checks about the whole approval, shown once above the lines.
_SHARED = ("sender", "start_date", "start_date_ambiguous", "details")


def proposal_all(
    session: Session,
    tenant_id: uuid.UUID,
    request_id: uuid.UUID,
    choices: ApprovalAllChoices,
) -> ApprovalAll:
    """The approve-all screen with staff's choices so far. Reads only."""
    request = approval._new_space_request(session, tenant_id, request_id)
    listed = approval._email_vehicles(request)
    if not listed:
        raise BusinessRuleError("This request is for one vehicle. Use Review and approve.")
    latest = approval._latest_customer_message(request)
    earliest = parking.earliest_start_date(parking.tenant_today())
    if any(c.index >= len(listed) for c in choices.lines):
        raise BusinessRuleError("A line names a vehicle the request does not have.")
    removed = _removed(listed, choices.removed)
    later = _later(listed, choices.later, removed)

    lines, waiting = _lines(session, tenant_id, request, listed, choices, removed, later)
    # A vehicle left for later that has a space now (one was freed) goes back on.
    back = {line.index for line in waiting if not _can_wait(line, lines)}
    if back:
        later -= back
        lines, waiting = _lines(session, tenant_id, request, listed, choices, removed, later)
    open_lines = [line for line in lines if line.already_approved is None]
    if later and not lines:
        raise BusinessRuleError("Approve one vehicle at least, or put a vehicle back.")
    # A line may wait while another one is approved now or already (then only the reply is
    # left to send, as after a failed send).
    others = len(lines) > 1
    for line in open_lines:
        line.can_wait = others and _can_wait(line, lines)

    first = (open_lines or lines)[0].proposal
    start, start_source = first.start_date, first.start_date_source
    checks = [c for c in first.checks if c.key in _SHARED]
    checks += _lease_checks(session, tenant_id, request, open_lines, start)
    for line in lines:
        line.proposal.checks = [
            c for c in line.proposal.checks if c.key not in (*_SHARED, "space_limit")
        ]

    reply = None
    spaces = _confirmed(lines)
    if latest is not None and spaces is not None:
        email = templates.allocations_confirmation(
            request.language or "en",
            subject=latest.subject,
            request_number=request.request_number,
            spaces=spaces,
            start_date=start,
            first_month=parking.first_month_basis(start),
            waiting=len(waiting),
        )
        reply = ApprovalReply(
            language=email.language,
            to=latest.sender_external_id,
            subject=email.subject,
            body=greeting.for_request(session, tenant_id, request.id, email.body),
        )
    return ApprovalAll(
        request_id=request.id,
        request_number=request.request_number,
        status=request.status,
        company_name=request.company_name,
        sender=latest.sender_external_id if latest else request.sender_external_id,
        asked_at=latest.received_at if latest else request.created_at,
        start_date=start,
        start_date_source=start_source,
        earliest_start_date=earliest,
        first_month=parking.first_month_basis(start),
        cards_in_stock=first.cards_in_stock,
        lines=lines,
        checks=checks,
        reply=reply,
        ai_draft=approval._ai_draft(request),
        approved=request.allocations,
        removed=[v for v in listed if v.index in removed],
        later=[v for v in listed if v.index in later],
    )


def _lines(
    session: Session,
    tenant_id: uuid.UUID,
    request: RequestRead,
    listed: list[EmailVehicle],
    choices: ApprovalAllChoices,
    removed: set[int],
    later: set[int],
) -> tuple[list[ApprovalLine], list[ApprovalLine]]:
    """Each vehicle's line, worked out like the one-vehicle screen: the lines on this
    approval, and the lines left for later. A line left for later takes no space or card,
    and staff's picks on it are ignored."""
    by_index = {c.index: c for c in choices.lines if c.index not in later}
    # Staff's own picks are kept out of every other line's defaults.
    picked_spaces = {i: c.space_id for i, c in by_index.items() if c.space_id}
    picked_cards = {
        i: c.card_code.strip().upper()
        for i, c in by_index.items()
        if c.card_code and c.card_code.strip()
    }
    taken_spaces: set[uuid.UUID] = set()
    taken_cards: set[str] = set()
    lines: list[ApprovalLine] = []
    waiting: list[ApprovalLine] = []
    for vehicle in listed:
        if vehicle.index in removed:
            continue
        choice = by_index.get(vehicle.index)
        line = approval.proposal(
            session,
            tenant_id,
            request.id,
            vehicle_index=vehicle.index,
            vehicle_id=choice.vehicle_id if choice else None,
            space_id=choice.space_id if choice else None,
            start_date=choices.start_date,
            card_code=choice.card_code if choice else None,
            new_vehicle_type=VehicleType(choice.new_vehicle_type)
            if choice and choice.new_vehicle_type
            else None,
            taken_spaces=frozenset(
                taken_spaces | {s for i, s in picked_spaces.items() if i != vehicle.index}
            ),
            taken_cards=frozenset(
                taken_cards | {c for i, c in picked_cards.items() if i != vehicle.index}
            ),
        )
        done = approval._allocation_for(request, vehicle)
        if done is None and vehicle.index not in later:
            if line.space_id:
                taken_spaces.add(line.space_id)
            if line.card_code:
                taken_cards.add(line.card_code)
        (waiting if vehicle.index in later else lines).append(
            ApprovalLine(
                index=vehicle.index,
                vehicle_owner=vehicle.vehicle_owner,
                owner_email=vehicle.owner_email,
                vehicle_model=vehicle.vehicle_model,
                plate_text=vehicle.plate_text,
                duplicate_plate=vehicle.duplicate_plate,
                already_approved=done,
                proposal=line,
                removable=_removable(vehicle),
            )
        )
    return lines, waiting


def _can_wait(line: ApprovalLine, lines: list[ApprovalLine]) -> bool:
    """No space this vehicle could take now: no type yet, or every free space of its type
    is on another line of this approval."""
    q = line.proposal
    if q.vehicle_type is None:
        return True
    others = {
        other.proposal.space_id
        for other in lines
        if other.index != line.index
        and other.already_approved is None
        and other.proposal.space_id is not None
        and other.proposal.vehicle_type == q.vehicle_type
    }
    return q.free_count - len(others) <= 0


def approve_all(
    session: Session,
    tenant_id: uuid.UUID,
    request_id: uuid.UUID,
    data: ApproveAllInput,
    *,
    actor: str,
    actor_name: str,
    adapter_for: Callable[[ChannelAccountRead], ChannelAdapter | None],
) -> ApprovalAllResult:
    """Allocate every line's space and card in one transaction, then send the one
    confirmation. Nothing is saved if any line is refused. Approving again after a failed
    send keeps the saved allocations and only sends the reply. Commits."""
    request = approval._new_space_request(session, tenant_id, request_id)
    listed = approval._email_vehicles(request)
    if not listed:
        raise BusinessRuleError("This request is for one vehicle. Use Review and approve.")
    if request.status_group == statuses.GROUP_CLOSED:
        raise BusinessRuleError("This request is closed. A new customer message reopens it.")
    if request.stall is not None:
        raise BusinessRuleError("This request is stopped. Follow the guide on the request first.")
    if request.member_id is None or request.company_id is None:
        raise BusinessRuleError("The sender is not matched to a member company.")
    approval.check_hold_confirmed(request)
    indexes = [line.index for line in data.lines]
    if len(set(indexes)) != len(indexes) or any(i >= len(listed) for i in indexes):
        raise BusinessRuleError("Each vehicle of the request is approved once.")
    removed = _removed(listed, data.removed)
    if removed & set(indexes):
        raise BusinessRuleError("A vehicle taken off is not approved.")
    for line in data.lines:
        if listed[line.index].duplicate_plate:
            raise BusinessRuleError(
                f"Vehicle {line.index + 1}'s plate is written for another vehicle too. Ask the "
                "customer which plate is right first."
            )
    for name, values in (
        ("space", [str(line.space_id) for line in data.lines]),
        ("card", [line.card_code.strip().upper() for line in data.lines]),
    ):
        twice = [v for v, n in Counter(values).items() if n > 1]
        if twice:
            raise BusinessRuleError(f"Each vehicle needs its own {name}.")

    allocations = []
    created_any = False
    try:
        for line in data.lines:
            allocation, created = approval._allocate(
                session,
                tenant_id,
                request,
                vehicle_id=line.vehicle_id,
                new_vehicle=line.new_vehicle,
                space_id=line.space_id,
                start_date=data.start_date,
                card_code=line.card_code,
                confirm_short_notice=data.confirm_short_notice,
                actor=actor,
                actor_name=actor_name,
                vehicle_index=line.index,
            )
            allocations.append(allocation)
            created_any = created_any or created
    except BusinessRuleError as exc:
        session.rollback()
        raise BusinessRuleError(f"Nothing was approved. {exc}") from exc
    held = {directory.normalize_plate(a.plate) for a in [*request.allocations, *allocations]}
    waiting = [
        v
        for v in listed
        if v.index not in indexes
        and v.index not in removed
        and (v.plate_text is None or directory.normalize_plate(v.plate_text) not in held)
    ]
    if created_any:
        if removed:
            audit.record(
                tenant_id=tenant_id,
                actor=actor,
                action="remove_vehicle_lines",
                entity="request",
                entity_id=request.id,
                changes={"removed_by": actor_name, "vehicles": sorted(i + 1 for i in removed)},
            )
        approval._leave_waitlist(session, tenant_id, request, actor)
        if waiting:
            _queue_next(session, tenant_id, request, waiting, data.start_date, actor)
        else:
            approval.release_unused_holds(session, tenant_id, request, actor)
        service.mark_staff_action(session, tenant_id, request.id)
        session.commit()
    try:
        read = replying.send_staff_reply(
            session,
            tenant_id,
            request.id,
            body=data.reply_body,
            # Vehicles left out stay with staff; with all approved the request is Sent.
            outcome="needs_review" if waiting else "sent",
            idempotency_key=data.idempotency_key,
            actor=actor,
            adapter_for=adapter_for,
            draft_id=data.draft_id,
        )
    except (BusinessRuleError, ConflictError) as exc:
        session.rollback()
        return ApprovalAllResult(
            request=service.get_request(session, tenant_id, request.id),
            allocations=allocations,
            sent=False,
            send_error=str(exc),
        )
    return ApprovalAllResult(request=read, allocations=allocations, sent=True)


def _queue_next(
    session: Session,
    tenant_id: uuid.UUID,
    request: RequestRead,
    waiting: list[EmailVehicle],
    start: date,
    actor: str,
) -> None:
    """Put the first vehicle still waiting on the waitlist as the request's entry (after its
    earlier entry left as `allocated`), in that entry's place when it was for the same type.
    Skipped without a type, or when the lease is full. Flushes; the caller commits."""
    if request.member_id is None or request.company_id is None:
        return
    vehicle = next((v for v in waiting if v.vehicle_type), None)
    if vehicle is None or vehicle.vehicle_type is None:
        return
    use = parking.company_space_use(
        session, tenant_id, request.company_id, vehicle.vehicle_type, start
    )
    if use is not None and use.room == 0:
        logger.info("waiting vehicle not queued request=%s reason=lease_full", request.id)
        return
    earlier = request.waitlist
    place = (
        earlier.queued_at
        if earlier is not None and earlier.vehicle_type.value == vehicle.vehicle_type
        else None
    )
    try:
        with session.begin_nested():
            joined = parking.join_waitlist(
                session,
                tenant_id,
                member_id=request.member_id,
                vehicle_type=VehicleType(vehicle.vehicle_type),
                plate=vehicle.plate_text,
                request_id=request.id,
                actor=actor,
                keep_place_from=place,
            )
    except (BusinessRuleError, NotFoundError) as exc:
        logger.warning("waiting vehicle not queued request=%s reason=%s", request.id, exc)
        return
    row = session.scalar(
        select(Request).where(Request.tenant_id == tenant_id, Request.id == request.id)
    )
    assert row is not None
    row.waitlist_entry_id = joined.entry.id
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
            "vehicle": vehicle.index + 1,
            "reason": "left_for_later",
            "kept_place": place is not None,
        },
    )
    logger.info(
        "waiting vehicle queued request=%s vehicle=%s position=%s",
        request.id,
        vehicle.index + 1,
        joined.entry.position,
    )


def _removable(vehicle: EmailVehicle) -> bool:
    """A line the email gave no plate for, not approved: staff may take it off."""
    return vehicle.plate_text is None and not vehicle.approved


def _removed(listed: list[EmailVehicle], wanted: list[int]) -> set[int]:
    """The lines staff took off, checked: each one removable, and one line left at least."""
    removed = set(wanted)
    if any(i >= len(listed) for i in removed):
        raise BusinessRuleError("A line names a vehicle the request does not have.")
    for i in sorted(removed):
        if not _removable(listed[i]):
            raise BusinessRuleError(
                f"Vehicle {i + 1} has a plate in the email, so it cannot be taken off."
            )
    if len(removed) >= len(listed):
        raise BusinessRuleError("Keep one vehicle at least.")
    return removed


def _later(listed: list[EmailVehicle], wanted: list[int], removed: set[int]) -> set[int]:
    """The lines staff leave for later, checked: on the request, not approved yet, and not
    taken off. Whether each may still wait is checked against the other lines."""
    later = set(wanted)
    if any(i >= len(listed) for i in later):
        raise BusinessRuleError("A line names a vehicle the request does not have.")
    if later & removed:
        raise BusinessRuleError("A vehicle taken off is not left for later.")
    if any(listed[i].approved for i in later):
        raise BusinessRuleError("An approved vehicle is not left for later.")
    return later


def _lease_checks(
    session: Session,
    tenant_id: uuid.UUID,
    request: RequestRead,
    lines: list[ApprovalLine],
    start: date,
) -> list[ApprovalCheck]:
    """The lease limit for all the vehicles approved together, per type: each line alone
    could fit while together they do not."""
    if request.company_id is None:
        return []
    company = request.company_name or "the company"
    wanted = Counter(line.proposal.vehicle_type for line in lines if line.proposal.vehicle_type)
    checks = []
    for vehicle_type, count in wanted.items():
        use = parking.company_space_use(
            session,
            tenant_id,
            request.company_id,
            vehicle_type,
            start,
            ignore_request_id=request.id,
        )
        if use is None:
            continue
        name = approval._VEHICLE[vehicle_type]
        lease = f"{use.used} of {use.limit} {name} spaces its lease allows"
        if use.room < count:
            checks.append(
                ApprovalCheck(
                    key="space_limit",
                    level="block",
                    text=f"{company} uses {lease} on {replies.format_date(use.day)}, so only "
                    f"{use.room} more fit, not {count}. Approve fewer {name}s, tell the "
                    "customer, or ask BeBee to change the lease limit in Ops Hub.",
                )
            )
        else:
            checks.append(
                ApprovalCheck(
                    key="space_limit",
                    level="ok",
                    text=f"{company} uses {lease}: {count} more fit",
                )
            )
    return checks


def _confirmed(lines: list[ApprovalLine]) -> list[templates.ConfirmedSpace] | None:
    """Every vehicle with its space and card, for the one confirmation; None while any line
    still lacks one."""
    out = []
    for line in lines:
        p = line.proposal
        done = line.already_approved
        if done is not None:
            if not done.card_code:
                return None
            out.append(
                templates.ConfirmedSpace(
                    vehicle_type=done.vehicle_type,
                    plate=done.plate,
                    space=done.space_number,
                    zone=done.zone_name,
                    card_code=done.card_code,
                    owner=templates.owner_text(p.owner_name, p.owner_email),
                )
            )
            continue
        plate = (
            p.vehicle.plate
            if p.vehicle
            else (p.vehicle_to_create.plate if p.vehicle_to_create else None)
        )
        space = next((s for s in p.spaces if s.space_id == p.space_id), None)
        if not (plate and p.vehicle_type and space and p.card_code):
            return None
        out.append(
            templates.ConfirmedSpace(
                vehicle_type=p.vehicle_type,
                plate=plate,
                space=space.number,
                zone=space.zone_name,
                card_code=p.card_code,
                # Before the owner is found: the name the email gives for a vehicle to add.
                owner=templates.owner_text(p.owner_name, p.owner_email)
                or (line.vehicle_owner if p.vehicle is None else None),
            )
        )
    return out
