"""Approve an allocation from a New space request (US-07 #48).

The workflow starts on Service requests: an AI draft ready New space request opens the
Approve allocation screen (`frontend/ui-ux-design/ui-guide.md`, Approve allocation). Code
proposes everything on it, never the AI: the requester's vehicle matched by plate in
Directory, the start date read from the email (or the earliest a card can be ready), the
first free space from Parking and the next card in stock. Staff may pick another vehicle,
space, date or card code and edit the confirmation before approving.

`approve` saves the allocation (Parking checks the space again; the database refuses a
double allocation), issues the card and records the approval in one transaction, then
sends the confirmation in the customer's thread (`replying.send_staff_reply`, one email per
idempotency key) and closes the request as Sent. Nothing is allocated without this staff
action. If the send fails the allocation stays saved and the screen offers to send again.
"""

import uuid
from collections.abc import Callable
from datetime import date
from typing import NamedTuple

from sqlalchemy.orm import Session

from deeco.core import audit
from deeco.core.exceptions import BusinessRuleError, ConflictError
from deeco.modules.channels import (
    analysis,
    greeting,
    replies,
    replying,
    request_waitlist,
    service,
    statuses,
    templates,
)
from deeco.modules.channels.adapters import ChannelAdapter
from deeco.modules.channels.schemas import (
    ApprovalCheck,
    ApprovalDraft,
    ApprovalProposal,
    ApprovalReply,
    ApprovalResult,
    ApprovalVehicle,
    ApproveInput,
    ChannelAccountRead,
    EmailVehicle,
    NewVehicleSuggestion,
    RegisteredPlate,
    RequestRead,
)
from deeco.modules.directory import service as directory
from deeco.modules.directory.schemas import RequestType, VehicleCreate
from deeco.modules.parking import service as parking
from deeco.modules.parking.schemas import (
    AllocationCreate,
    SpaceCandidate,
    SpaceUse,
    VehicleType,
)

NEW_SPACE = "new_space"
_VEHICLE = {"car": "car", "scooter": "scooter"}

# Staff text for Directory's permission codes: its `reason` is written for the customer
# (Vietnamese), and this screen is in English.
_PERMISSION_TEXT = {
    "member_not_active": "The sender is not an active member.",
    "role_not_allowed": "Only a company administrator may ask for this.",
    "vehicle_required": "Choose which vehicle the request is for.",
    "vehicle_not_in_company": "This vehicle is not one of the member's company vehicles.",
    "not_vehicle_owner": (
        "A member may only ask for their own vehicle; a company administrator may ask for "
        "any company vehicle."
    ),
}


def _permission_text(code: str) -> str:
    return _PERMISSION_TEXT.get(code, "The sender may not ask for this.")


def _ai_draft(request: RequestRead) -> ApprovalDraft | None:
    """The current AI draft with text, if any (none once it was sent or replaced)."""
    draft = next((d for d in request.drafts if d.status == "current" and d.body), None)
    if draft is None:
        return None
    return ApprovalDraft(
        id=draft.id,
        language="vi" if draft.language == "vi" else "en",
        subject=draft.subject,
        body=draft.body,
    )


def proposal(
    session: Session,
    tenant_id: uuid.UUID,
    request_id: uuid.UUID,
    *,
    vehicle_id: uuid.UUID | None = None,
    space_id: uuid.UUID | None = None,
    start_date: date | None = None,
    card_code: str | None = None,
    new_vehicle_type: VehicleType | None = None,
    vehicle_index: int | None = None,
    taken_spaces: frozenset[uuid.UUID] = frozenset(),
    taken_cards: frozenset[str] = frozenset(),
) -> ApprovalProposal:
    """The Approve allocation screen for the request, with staff's choices so far. Reads
    only. A plate that is in no company's vehicles yet is proposed as a new vehicle for the
    vehicle's owner (`owner_of`: the member with the owner's email in the request, or the
    sender when the email says the vehicle is theirs; `new_vehicle_type`: staff's car or
    scooter for it). `vehicle_index` is one
    vehicle of a request for several (default the first not approved yet);
    `taken_spaces` and `taken_cards` are what other vehicles of the same approval take."""
    request = _new_space_request(session, tenant_id, request_id)
    latest = _latest_customer_message(request)
    today = parking.tenant_today()
    earliest = parking.earliest_start_date(today)
    listed = _email_vehicles(request)
    whole = request
    index: int | None = None
    if listed:
        index = _vehicle_index(listed, vehicle_index)
        done = _allocation_for(request, listed[index]) if index is not None else None
        if index is None or done is not None:
            # Every vehicle is approved, or this one is: show what was saved for it.
            return _approved(
                session,
                tenant_id,
                request,
                latest,
                earliest,
                done or request.allocations[-1],
                listed,
                index,
            )
        request = _for_vehicle(request, index)
    elif request.allocations:
        # Approved already (the reply may not have gone out): show what was saved, not a
        # new proposal, so a second send confirms the same space.
        return _approved(session, tenant_id, request, latest, earliest)
    extracted = request.extracted

    if start_date is not None:
        start, start_source = start_date, "staff"
    elif (
        extracted is not None
        and extracted.start_date is not None
        and extracted.start_date.value is not None
        and not extracted.start_date.ambiguous
    ):
        start, start_source = extracted.start_date.value, "requested"
    else:
        start, start_source = earliest, "earliest"

    vehicles = _company_vehicles(session, tenant_id, request.company_id)
    plate_text = extracted.plate.text if extracted and extracted.plate else None
    registered = _registered(session, tenant_id, request, plate_text)
    if vehicle_id is not None:
        vehicle = next((v for v in vehicles if v.id == vehicle_id), None)
        if vehicle is None:
            raise BusinessRuleError("This vehicle is not one of the company's active vehicles.")
    else:
        vehicle = _match_plate(session, tenant_id, plate_text, vehicles)
    owner = owner_of(session, tenant_id, request)
    to_create = None
    if vehicle is None and vehicle_id is None and registered is None:
        to_create = _vehicle_to_create(request, new_vehicle_type, owner)
    if vehicle is not None:
        vehicle_type = vehicle.vehicle_type
    elif to_create is not None:
        vehicle_type = to_create.vehicle_type
    else:
        vehicle_type = extracted.vehicle_type if extracted else None

    # US-09: a space held for this vehicle's waitlist entry is theirs to approve (each
    # vehicle of a request for several has its own entry, DC-81).
    entry = request_waitlist.entry_for_vehicle(
        whole.extracted, whole.allocations, whole.waitlist, index
    )
    hold = parking.get_entry_hold(session, tenant_id, entry.id) if entry else None
    entry_id = hold.waitlist_entry_id if hold else None
    # US-24: spaces held for this request until the customer confirms are theirs too.
    request_holds = request.hold.spaces if request.hold else []
    for_request_id = request.id if request_holds else None

    spaces, free_count, chosen_space, space_taken = [], 0, None, False
    if vehicle_type is not None:
        found = parking.check_availability(
            session,
            tenant_id,
            VehicleType(vehicle_type),
            start,
            limit=parking.MAX_CANDIDATES,
            for_entry_id=entry_id,
            for_request_id=for_request_id,
        )
        spaces, free_count = found.candidates, found.free_count
        if space_id is not None:
            chosen_space = next((c for c in spaces if c.space_id == space_id), None)
            if chosen_space is None and not _is_free(
                session, tenant_id, vehicle_type, start, space_id, entry_id, for_request_id
            ):
                space_taken = True
        open_spaces = [c for c in spaces if c.space_id not in taken_spaces]
        if chosen_space is None and not space_taken and open_spaces:
            preferred = {h.space_id for h in request_holds if h.vehicle_type == vehicle_type}
            if hold:
                preferred.add(hold.space_id)
            chosen_space = next((c for c in open_spaces if c.space_id in preferred), open_spaces[0])

    # Whose the vehicle is: Directory's owner of the vehicle picked, or the owner the
    # request names for a new one (None while unknown).
    if vehicle is not None:
        owner_name, owner_email = _member_owner(
            session, tenant_id, vehicle.member_id, vehicle.member_name
        )
    elif to_create is not None and to_create.member_id is not None:
        # Only a known member: an email no member has is the owner check's to explain.
        owner_name, owner_email = to_create.owner_name, to_create.owner_email
    else:
        owner_name, owner_email = None, None
    # The confirmation names the owner even before they are found: the name the email gives
    # for a vehicle to add (never an email no member has). Approval still waits for them.
    named = request.extracted.vehicle_owner if request.extracted else None
    reply_owner = templates.owner_text(owner_name, owner_email) or (
        named if vehicle is None else None
    )

    stock = parking.card_stock(session, tenant_id)
    typed = (card_code or "").strip().upper() or None
    if typed:
        code = typed
    elif taken_cards:
        codes = parking.next_card_codes(session, tenant_id, len(taken_cards) + 1)
        code = next((c for c in codes if c not in taken_cards), None)
    else:
        code = stock.next_code
    card_source = "staff" if typed else ("stock" if code else None)

    space_use = (
        parking.company_space_use(
            session,
            tenant_id,
            request.company_id,
            vehicle_type,
            start,
            ignore_request_id=request.id,
        )
        if request.company_id and vehicle_type
        else None
    )
    checks = _checks(
        session,
        tenant_id,
        request,
        vehicle=vehicle,
        to_create=to_create,
        owner=owner,
        registered=registered,
        plate_text=plate_text,
        vehicle_type=vehicle_type,
        space_use=space_use,
        start=start,
        earliest=earliest,
        free_count=free_count,
        chosen_space=chosen_space,
        space_taken=space_taken,
        code=code,
        stock=stock.in_stock,
    )
    if code is None and taken_cards:
        checks = [
            c.model_copy(
                update={
                    "text": f"No card left: the {stock.in_stock} in stock go to the other "
                    "vehicles. Type the code the building issued, or add cards in Parking cards."
                }
            )
            if c.key == "card"
            else c
            for c in checks
        ]
    unsure = analysis.ambiguous_start(extracted)
    if unsure is not None and start_source != "staff":
        readings = " or ".join(replies.format_date(d) for d in unsure.candidates[:2])
        checks.append(
            ApprovalCheck(
                key="start_date_ambiguous",
                level="block",
                text=f'The email\'s start date "{unsure.text}" could be {readings}. Wait for '
                "the customer's answer to the draft, or pick the date they told you below.",
            )
        )
    if chosen_space is not None and chosen_space.space_id in taken_spaces:
        checks.append(
            ApprovalCheck(
                key="space_shared",
                level="block",
                text=f"Space {chosen_space.number} is picked for another vehicle too.",
            )
        )
    if typed and typed in taken_cards:
        checks.append(
            ApprovalCheck(
                key="card_shared",
                level="block",
                text=f"Card {typed} is picked for another vehicle too.",
            )
        )
    if index is not None and listed[index].duplicate_plate:
        others = [
            str(v.index + 1)
            for v in listed
            if v.index != index
            and v.duplicate_plate
            and v.plate_text
            and directory.normalize_plate(v.plate_text)
            == directory.normalize_plate(listed[index].plate_text or "")
        ]
        checks.append(
            ApprovalCheck(
                key="duplicate_plate",
                level="block",
                text=f"The email gives this plate for vehicle {', '.join(others)} too. Ask the "
                "customer which plate is right before approving.",
            )
        )
    if hold is not None:
        until = hold.expires_at.astimezone(parking.TENANT_TIME_ZONE)
        checks.append(
            ApprovalCheck(
                key="held",
                level="ok" if chosen_space and chosen_space.space_id == hold.space_id else "note",
                text=f"Space {hold.space_number} is held for this customer from the waitlist "
                + (
                    "(they accepted)."
                    if hold.status == "confirmed"
                    else f"until the end of {until:%d/%m/%Y}."
                ),
            )
        )
    held_check = hold_check(request)
    if held_check is not None:
        checks.append(held_check)
    reply = None
    plate = vehicle.plate if vehicle else (to_create.plate if to_create else None)
    if plate and vehicle_type and chosen_space and code and latest is not None:
        email = templates.allocation_confirmation(
            request.language or "en",
            subject=latest.subject,
            request_number=request.request_number,
            vehicle_type=vehicle_type,
            plate=plate,
            space=chosen_space.number,
            zone=chosen_space.zone_name,
            start_date=start,
            first_month=parking.first_month_basis(start),
            card_code=code,
            owner=reply_owner,
        )
        reply = ApprovalReply(
            language=email.language,
            to=latest.sender_external_id,
            subject=email.subject,
            body=greeting.for_request(session, tenant_id, request.id, email.body),
        )
    return ApprovalProposal(
        request_id=request.id,
        request_number=request.request_number,
        status=request.status,
        company_id=request.company_id,
        company_name=request.company_name,
        sender=latest.sender_external_id if latest else request.sender_external_id,
        asked_at=latest.received_at if latest else request.created_at,
        plate_text=plate_text,
        vehicle_type=vehicle_type,
        vehicle=vehicle,
        vehicles=vehicles,
        vehicle_to_create=to_create,
        plate_registered=registered,
        owner_name=owner_name,
        owner_email=owner_email,
        start_date=start,
        start_date_source=start_source,
        earliest_start_date=earliest,
        first_month=parking.first_month_basis(start),
        free_count=free_count,
        spaces=spaces,
        space_id=space_id if space_taken else (chosen_space.space_id if chosen_space else None),
        space_taken=space_taken,
        cards_in_stock=stock.in_stock,
        card_code=code,
        card_source=card_source,  # type: ignore[arg-type]
        checks=checks,
        reply=reply,
        ai_draft=_ai_draft(request),
        approved=request.allocations,
        email_vehicles=listed,
        vehicle_index=index,
    )


def _email_vehicles(request: RequestRead) -> list[EmailVehicle]:
    """The vehicles of a request for several, each marked approved when an allocation from
    this request holds its plate. Empty for one vehicle."""
    extracted = request.extracted
    if extracted is None or not extracted.vehicles:
        return []
    held = {directory.normalize_plate(a.plate) for a in request.allocations}
    return [
        EmailVehicle(
            index=i,
            vehicle_type=v.vehicle_type,
            vehicle_owner=v.vehicle_owner,
            owner_email=v.owner_email,
            owner_is_sender=v.owner_is_sender,
            vehicle_model=v.vehicle_model,
            plate_text=v.plate.text if v.plate else None,
            approved=bool(v.plate and v.plate.normalized in held),
            duplicate_plate=bool(v.plate and v.plate.normalized in extracted.duplicate_plates),
        )
        for i, v in enumerate(extracted.vehicles)
    ]


def _vehicle_index(listed: list[EmailVehicle], wanted: int | None) -> int | None:
    if wanted is not None:
        if not 0 <= wanted < len(listed):
            raise BusinessRuleError(f"The request has no vehicle {wanted + 1}.")
        return wanted
    return next((v.index for v in listed if not v.approved), None)


def _allocation_for(request: RequestRead, vehicle: EmailVehicle):
    if vehicle.plate_text is None:
        return None
    plate = directory.normalize_plate(vehicle.plate_text)
    return next(
        (a for a in request.allocations if directory.normalize_plate(a.plate) == plate), None
    )


def _for_vehicle(request: RequestRead, index: int) -> RequestRead:
    """The request as if it asked for this vehicle only."""
    return request.model_copy(update={"extracted": analysis.for_vehicle(request.extracted, index)})


def approve(
    session: Session,
    tenant_id: uuid.UUID,
    request_id: uuid.UUID,
    data: ApproveInput,
    *,
    actor: str,
    actor_name: str,
    adapter_for: Callable[[ChannelAccountRead], ChannelAdapter | None],
) -> ApprovalResult:
    """Allocate the space, issue the card and send the confirmation (staff action only).

    Approving again with the same vehicle after a failed send does not allocate twice: the
    saved allocation is kept and only the reply is sent. Commits.
    """
    request = _new_space_request(session, tenant_id, request_id)
    listed = _email_vehicles(request)
    if data.vehicle_index is not None and not 0 <= data.vehicle_index < len(listed):
        raise BusinessRuleError(f"The request has no vehicle {data.vehicle_index + 1}.")
    if request.status_group == statuses.GROUP_CLOSED:
        raise BusinessRuleError("This request is closed. A new customer message reopens it.")
    if request.stall is not None:
        raise BusinessRuleError("This request is stopped. Follow the guide on the request first.")
    if request.member_id is None or request.company_id is None:
        raise BusinessRuleError("The sender is not matched to a member company.")
    check_hold_confirmed(request)

    allocation, created = _allocate(
        session,
        tenant_id,
        request,
        vehicle_id=data.vehicle_id,
        new_vehicle=data.new_vehicle,
        space_id=data.space_id,
        start_date=data.start_date,
        card_code=data.card_code,
        confirm_short_notice=data.confirm_short_notice,
        actor=actor,
        actor_name=actor_name,
        vehicle_index=_vehicle_index(listed, data.vehicle_index) if listed else None,
    )
    outcome = _outcome(request, listed, allocation, data.vehicle_index)
    if created:
        index = _vehicle_index(listed, data.vehicle_index) if listed else None
        leave_waitlist(session, tenant_id, request, None if index is None else [index], actor)
        if outcome == "sent":
            release_unused_holds(session, tenant_id, request, actor)
        service.mark_staff_action(session, tenant_id, request.id)
        session.commit()

    try:
        read = replying.send_staff_reply(
            session,
            tenant_id,
            request.id,
            body=data.reply_body,
            outcome=outcome,
            idempotency_key=data.idempotency_key,
            actor=actor,
            adapter_for=adapter_for,
            draft_id=data.draft_id,
        )
    except (BusinessRuleError, ConflictError) as exc:
        session.rollback()
        return ApprovalResult(
            request=service.get_request(session, tenant_id, request.id),
            allocation=allocation,
            sent=False,
            send_error=str(exc),
        )
    return ApprovalResult(request=read, allocation=allocation, sent=True)


def _allocate(
    session: Session,
    tenant_id: uuid.UUID,
    request: RequestRead,
    *,
    vehicle_id: uuid.UUID | None,
    new_vehicle,
    space_id: uuid.UUID,
    start_date: date,
    card_code: str,
    confirm_short_notice: bool,
    actor: str,
    actor_name: str,
    vehicle_index: int | None = None,
):
    """One vehicle's allocation and card, with the audit entry, in the caller's transaction
    (flushes). Returns (allocation, created): an allocation this request already holds for
    the vehicle is returned as it is (an approve whose reply failed). A new vehicle is added
    for its owner (`owner_of` vehicle `vehicle_index` of a request for several), worked out
    here again, never taken from the screen."""
    assert request.member_id is not None
    if new_vehicle is not None:
        # Added already (an approve whose reply failed, or staff added it meanwhile): reuse it.
        found = directory.find_vehicle_by_plate(session, tenant_id, new_vehicle.plate)
        if found is not None:
            if found.company.id != request.company_id:
                raise BusinessRuleError(
                    f"Plate {new_vehicle.plate} is a vehicle of {found.company.name}."
                )
            vehicle_id = found.id
    allocation = next(
        (a for a in request.allocations if vehicle_id and a.vehicle_id == vehicle_id), None
    )
    if allocation is not None:
        return allocation, False
    if vehicle_id is None:
        assert new_vehicle is not None
        listed = request.extracted is not None and bool(request.extracted.vehicles)
        owner = owner_of(
            session,
            tenant_id,
            _for_vehicle(request, vehicle_index)
            if listed and vehicle_index is not None
            else request,
        )
        if owner.member_id is None:
            raise BusinessRuleError(owner.check.text)
        # Staff approve the vehicle the email names; it is saved with the allocation, for
        # the owner the request names (the sender only when it is their own vehicle).
        created = directory.create_vehicle(
            session,
            tenant_id,
            VehicleCreate(
                member_id=owner.member_id,
                plate=new_vehicle.plate,
                vehicle_type=new_vehicle.vehicle_type,
                brand_model=(new_vehicle.brand_model or "").strip() or None,
                plate_confirmed=new_vehicle.plate_confirmed,
            ),
            actor,
            commit=False,
        )
        vehicle_id = created.id
    vehicle = directory.get_vehicle(session, tenant_id, vehicle_id)
    if vehicle is None or vehicle.deactivated_at or vehicle.company.id != request.company_id:
        raise BusinessRuleError(
            f"The vehicle is not an active vehicle of {request.company_name or 'the company'}."
        )
    permission = directory.check_permission(
        session, tenant_id, request.member_id, RequestType.NEW_SPACE, vehicle.id
    )
    if not permission.allowed:
        raise BusinessRuleError(_permission_text(permission.code))
    allocation = parking.create_allocation(
        session,
        tenant_id,
        AllocationCreate(
            vehicle_id=vehicle.id,
            space_id=space_id,
            start_date=start_date,
            issue_card=True,
            card_code=card_code,
            confirm_short_notice=confirm_short_notice,
            source_request_id=request.id,
        ),
        actor,
        commit=False,
    )
    audit.record(
        tenant_id=tenant_id,
        actor=actor,
        action="approve_allocation",
        entity="request",
        entity_id=request.id,
        changes={
            "approved_by": actor_name,
            "allocation_id": allocation.allocation_id,
            "space": allocation.space_number,
            "vehicle_id": allocation.vehicle_id,
            "start_date": allocation.start_date,
            "card_code": allocation.card_code,
        },
    )
    return allocation, True


def hold_check(request: RequestRead) -> ApprovalCheck | None:
    """US-24: the spaces held for the request block approval until the customer confirms
    (read by the AI from their reply, or marked by staff)."""
    held = request.hold
    if held is None:
        return None
    numbers = ", ".join(h.space_number for h in held.spaces)
    if held.confirmed:
        return ApprovalCheck(
            key="hold_confirmed",
            level="ok",
            text=f"Space {numbers} is held for this request and the customer confirmed",
        )
    until = held.expires_at.astimezone(parking.TENANT_TIME_ZONE)
    answers = {
        "decline": " Their reply reads as a no: release the spaces on the request.",
        "unclear": " Their reply does not clearly confirm: read it on the request.",
    }
    return ApprovalCheck(
        key="hold_not_confirmed",
        level="block",
        text=f"Space {numbers} is held for this request until {until:%H:%M %d/%m/%Y}, waiting "
        "for the customer to confirm by email."
        + answers.get(held.answer or "", "")
        + " If they confirmed another way, mark it on the request.",
    )


def check_hold_confirmed(request: RequestRead) -> None:
    """Refuse an approval while the customer has not confirmed the held spaces (US-24)."""
    check = hold_check(request)
    if check is not None and check.level == "block":
        raise BusinessRuleError(
            "The customer has not confirmed the spaces held for them yet. Wait for their "
            "confirmation, or mark it on the request if they confirmed another way."
        )


def release_unused_holds(
    session: Session, tenant_id: uuid.UUID, request: RequestRead, actor: str
) -> None:
    """Every vehicle is approved: spaces still held for the request (staff picked other
    ones) are free again (US-24). Flushes; the caller commits."""
    if request.hold is not None:
        parking.release_request_holds(
            session, tenant_id, request.id, "Approved on other spaces.", actor
        )


def leave_waitlist(
    session: Session,
    tenant_id: uuid.UUID,
    request: RequestRead,
    indexes: list[int] | None,
    actor: str,
) -> None:
    """US-08: the vehicles just approved have a space, so their own entries leave the queue
    (`allocated`); the request's other vehicles keep their places. `request` as read before
    the approval; `indexes`: the vehicles approved (None for a request for one vehicle).
    Flushes; the caller commits."""
    request_waitlist.leave_approved(
        session, tenant_id, request.id, request.extracted, request.allocations, indexes, actor
    )


def _outcome(
    request: RequestRead,
    listed: list[EmailVehicle],
    allocation,
    vehicle_index: int | None,
) -> replying.ReplyOutcome:
    """Closed as Sent with the last vehicle; until then the request stays with staff for the
    vehicles still to approve."""
    if not listed:
        return "sent"
    held = {directory.normalize_plate(a.plate) for a in request.allocations}
    held.add(directory.normalize_plate(allocation.plate))
    waiting = [
        v
        for v in listed
        if v.index != vehicle_index
        and (v.plate_text is None or directory.normalize_plate(v.plate_text) not in held)
    ]
    return "needs_review" if waiting else "sent"


def _approved(
    session: Session,
    tenant_id: uuid.UUID,
    request: RequestRead,
    latest,
    earliest: date,
    allocation=None,
    listed: list[EmailVehicle] | None = None,
    index: int | None = None,
) -> ApprovalProposal:
    allocation = allocation or request.allocations[0]
    vehicle = ApprovalVehicle(
        id=allocation.vehicle_id,
        plate=allocation.plate,
        vehicle_type=allocation.vehicle_type,
        brand_model=allocation.brand_model,
        member_name=allocation.member_name,
        has_space=True,
    )
    space = SpaceCandidate(
        space_id=allocation.space_id,
        zone_id=allocation.space_id,  # not shown; the zone is named below
        zone_name=allocation.zone_name,
        number=allocation.space_number,
    )
    stock = parking.card_stock(session, tenant_id)
    owner_name, owner_email = _member_owner(
        session, tenant_id, allocation.member_id, allocation.member_name
    )
    reply = None
    if latest is not None and allocation.card_code:
        email = templates.allocation_confirmation(
            request.language or "en",
            subject=latest.subject,
            request_number=request.request_number,
            vehicle_type=allocation.vehicle_type,
            plate=allocation.plate,
            space=allocation.space_number,
            zone=allocation.zone_name,
            start_date=allocation.start_date,
            first_month=parking.first_month_basis(allocation.start_date),
            card_code=allocation.card_code,
            owner=templates.owner_text(owner_name, owner_email),
        )
        reply = ApprovalReply(
            language=email.language,
            to=latest.sender_external_id,
            subject=email.subject,
            body=greeting.for_request(session, tenant_id, request.id, email.body),
        )
    day = replies.format_date(allocation.start_date)
    return ApprovalProposal(
        request_id=request.id,
        request_number=request.request_number,
        status=request.status,
        company_id=request.company_id,
        company_name=request.company_name,
        sender=latest.sender_external_id if latest else request.sender_external_id,
        asked_at=latest.received_at if latest else request.created_at,
        plate_text=request.extracted.plate.text
        if request.extracted and request.extracted.plate
        else None,
        vehicle_type=allocation.vehicle_type,
        vehicle=vehicle,
        vehicles=[vehicle],
        owner_name=owner_name,
        owner_email=owner_email,
        start_date=allocation.start_date,
        start_date_source="staff",
        earliest_start_date=earliest,
        first_month=parking.first_month_basis(allocation.start_date),
        free_count=0,
        spaces=[space],
        space_id=allocation.space_id,
        space_taken=False,
        cards_in_stock=stock.in_stock,
        card_code=allocation.card_code,
        card_source="stock",
        checks=[
            ApprovalCheck(
                key="approved",
                level="ok",
                text=f"Approved: space {allocation.space_number} for {allocation.plate} from "
                f"{day}, card {allocation.card_code or 'none'}",
            )
        ],
        reply=reply,
        ai_draft=_ai_draft(request),
        approved=request.allocations,
        email_vehicles=listed or [],
        vehicle_index=index,
    )


def _new_space_request(
    session: Session, tenant_id: uuid.UUID, request_id: uuid.UUID
) -> RequestRead:
    request = service.get_request(session, tenant_id, request_id)
    if request.type != NEW_SPACE:
        raise BusinessRuleError("Only a New space request is approved as an allocation.")
    return request


def _latest_customer_message(request: RequestRead):
    return next((m for m in reversed(request.messages) if m.direction == "in"), None)


def _company_vehicles(
    session: Session, tenant_id: uuid.UUID, company_id: uuid.UUID | None
) -> list[ApprovalVehicle]:
    if company_id is None:
        return []
    rows = directory.list_vehicles(
        session, tenant_id, company_id=company_id, include_inactive=False
    )
    return [
        ApprovalVehicle(
            id=v.id,
            plate=v.plate_raw,
            vehicle_type=v.vehicle_type,
            brand_model=v.brand_model,
            member_id=v.member_id,
            member_name=v.member_name,
            has_space=parking.has_active_allocation(session, tenant_id, v.id),
        )
        for v in rows
    ]


def _registered(
    session: Session, tenant_id: uuid.UUID, request: RequestRead, plate_text: str | None
) -> RegisteredPlate | None:
    """Whose vehicle the email's plate is in Directory, if anyone's."""
    if not plate_text:
        return None
    found = directory.find_vehicle_by_plate(session, tenant_id, plate_text)
    if found is None:
        return None
    return RegisteredPlate(
        plate=found.plate_raw,
        vehicle_type=found.vehicle_type,  # type: ignore[arg-type]
        brand_model=found.brand_model,
        member_name=found.member.full_name,
        company_name=found.company.name,
        same_company=found.company.id == request.company_id,
    )


class Owner(NamedTuple):
    """Whose the vehicle is, for adding it to Directory: the member, or None with the check
    saying why approval waits."""

    member_id: uuid.UUID | None
    name: str | None
    email: str | None
    check: ApprovalCheck


def owner_of(session: Session, tenant_id: uuid.UUID, request: RequestRead) -> Owner:
    """The vehicle's owner, from what the request says (one vehicle's details): the active
    member of the requesting company with the owner's email written in the request, else the
    one active member of that company with the owner's name the request gives, else the
    sender when the email says the vehicle is theirs ("for me") and names no other owner.
    Without any, approval waits for the owner's email (the draft asks for it)."""
    extracted = request.extracted
    company = request.company_name or "the company"
    email = extracted.owner_email if extracted else None
    # The owner's name as the email writes it, to say who is meant while the owner is not
    # found yet. Every text starts with "Owner:": the screens show it as the Owner line.
    named = extracted.vehicle_owner if extracted else None
    who = f"{named} ({email})" if named and email else (named or email)

    def owner(level: str, text: str, member=None) -> Owner:
        check = ApprovalCheck(key="owner", level=level, text=text)  # type: ignore[arg-type]
        if member is None:
            return Owner(None, None, email, check)
        return Owner(member.id, member.full_name, email or member.email, check)

    if email:
        member = directory.find_member_by_identity(session, tenant_id, "email", email)
        if member is None:
            return owner(
                "block",
                f"Owner: {who}, but no active member of {company} has this email. Add the "
                "owner as a member of the company in Directory, then check again.",
            )
        if member.company.id != request.company_id:
            return owner(
                "block",
                f"Owner: {who}, but this email is {member.full_name}'s at "
                f"{member.company.name}, not {company}. Check the owner with the customer.",
            )
        return owner("ok", f"Owner: {member.full_name} ({email}), a member of {company}", member)
    if named and request.company_id is not None:
        # The owner the email names, without their email: the one active member of the
        # company with that full name (a member staff added after the email was read too).
        member = directory.find_member_by_name(session, tenant_id, request.company_id, named)
        if member is not None:
            return owner(
                "ok",
                f"Owner: {member.full_name} ({member.email or 'no email'}), a member of "
                f"{company}, found by the name the email gives",
                member,
            )
    if extracted is not None and extracted.owner_is_sender and request.member_id is not None:
        member = directory.get_member(session, tenant_id, request.member_id)
        if member is not None:
            return owner(
                "ok", f"Owner: the sender, {member.full_name} (the email says it is theirs)", member
            )
    wait = (
        "Wait for the customer's answer (the draft asks for it), or pick one of the company's "
        "vehicles below."
    )
    if named:
        return owner("block", f"Owner: {named}, but the owner's email is missing. {wait}")
    return owner(
        "block",
        f"Owner: not known. The email gives neither the owner's name nor their email. {wait}",
    )


def _member_owner(
    session: Session, tenant_id: uuid.UUID, member_id: uuid.UUID | None, name: str | None
) -> tuple[str | None, str | None]:
    """A vehicle's owner in Directory: (name, email)."""
    member = directory.get_member(session, tenant_id, member_id) if member_id else None
    if member is None:
        return name, None
    return member.full_name, member.email


def _vehicle_to_create(
    request: RequestRead, vehicle_type: VehicleType | None, owner: Owner
) -> NewVehicleSuggestion | None:
    """The vehicle to add for its owner when the email's plate is in no company's vehicles:
    plate, brand and model as written, car or scooter from staff or the email."""
    extracted = request.extracted
    if request.member_id is None or extracted is None or extracted.plate is None:
        return None
    return NewVehicleSuggestion(
        member_id=owner.member_id,
        owner_name=owner.name,
        owner_email=owner.email,
        plate=extracted.plate.text,
        plate_verified=extracted.plate.verified,
        brand_model=extracted.vehicle_model,
        vehicle_type=vehicle_type.value if vehicle_type else extracted.vehicle_type,
    )


def _match_plate(
    session: Session,
    tenant_id: uuid.UUID,
    plate_text: str | None,
    vehicles: list[ApprovalVehicle],
) -> ApprovalVehicle | None:
    """The company's vehicle with the plate the customer wrote, however it is typed."""
    if not plate_text:
        return None
    found = directory.find_vehicle_by_plate(session, tenant_id, plate_text)
    if found is None:
        return None
    return next((v for v in vehicles if v.id == found.id), None)


def _is_free(
    session: Session,
    tenant_id: uuid.UUID,
    vehicle_type: str,
    start: date,
    space_id: uuid.UUID,
    entry_id: uuid.UUID | None = None,
    request_id: uuid.UUID | None = None,
) -> bool:
    """Whether a space beyond the first candidates shown is still free (a space held for
    the request's waitlist entry, or for the request itself, counts as free for it)."""
    found = parking.check_availability(
        session,
        tenant_id,
        VehicleType(vehicle_type),
        start,
        limit=500,
        for_entry_id=entry_id,
        for_request_id=request_id,
    )
    return any(c.space_id == space_id for c in found.candidates)


def _checks(
    session: Session,
    tenant_id: uuid.UUID,
    request: RequestRead,
    *,
    vehicle: ApprovalVehicle | None,
    to_create: NewVehicleSuggestion | None,
    owner: Owner,
    registered: RegisteredPlate | None,
    plate_text: str | None,
    vehicle_type: str | None,
    space_use: SpaceUse | None,
    start: date,
    earliest: date,
    free_count: int,
    chosen_space: SpaceCandidate | None,
    space_taken: bool,
    code: str | None,
    stock: int,
) -> list[ApprovalCheck]:
    """ "Checks before approving", in the order of the mockup. Fixed text, never AI text."""
    company = request.company_name or "the company"
    checks: list[ApprovalCheck] = []

    def add(key: str, level: str, text: str) -> None:
        checks.append(ApprovalCheck(key=key, level=level, text=text))  # type: ignore[arg-type]

    if request.member_id is None:
        add("sender", "block", "The sender is not matched to a member company.")
    else:
        permission = directory.check_permission(
            session,
            tenant_id,
            request.member_id,
            RequestType.NEW_SPACE,
            vehicle.id if vehicle else None,
        )
        # Without a vehicle yet, only the role is checked here; the vehicle check follows.
        if permission.allowed or permission.code == "vehicle_required":
            add("sender", "ok", f"Sender is allowed to request for {company}")
        else:
            add("sender", "block", _permission_text(permission.code))

    email_model = request.extracted.vehicle_model if request.extracted else None
    if vehicle is not None:
        add("vehicle", "ok", f"Vehicle {vehicle.plate} is registered to {company}")
        if owner.member_id is not None and vehicle.member_id not in (None, owner.member_id):
            add(
                "owner",
                "note",
                f"The email names {owner.name} as the owner; Ops Hub has {vehicle.plate} "
                f"under {vehicle.member_name}. Check the owner with the customer.",
            )
        if (
            registered is not None
            and registered.same_company
            and registered.plate == vehicle.plate
            and email_model
            and registered.brand_model
            and email_model.strip().casefold() != registered.brand_model.strip().casefold()
        ):
            add(
                "vehicle_model",
                "note",
                f"The email says {email_model}; Ops Hub has {registered.brand_model} for "
                f"{vehicle.plate}. Check it is the same vehicle.",
            )
        if vehicle.has_space:
            add("vehicle_free", "block", f"Vehicle {vehicle.plate} already has a space")
        else:
            add("vehicle_free", "ok", "Vehicle is not on another active allocation")
    elif to_create is not None:
        add(
            "vehicle",
            "note",
            f"Plate {to_create.plate} is new: approving adds it to {company} in Ops Hub, for "
            f"{to_create.owner_name or 'its owner'}. Check the vehicle below, or pick another "
            "one.",
        )
        checks.append(owner.check)
        if not to_create.plate_verified:
            add(
                "plate",
                "note",
                f"{to_create.plate} does not look like a Vietnamese plate. Check it with the "
                "customer before approving.",
            )
        add("vehicle_free", "ok", "New vehicle: not on any allocation")
    elif registered is not None and not registered.same_company:
        brand = f", {registered.brand_model}" if registered.brand_model else ""
        add(
            "vehicle",
            "block",
            f"Plate {registered.plate} is already registered to {registered.member_name} at "
            f"{registered.company_name} ({_VEHICLE[registered.vehicle_type]}{brand}), not "
            f"{company}. Check the plate with the customer, or pick one of {company}'s "
            "vehicles below.",
        )
    elif plate_text:
        add(
            "vehicle",
            "block",
            f"Plate {plate_text} is not a vehicle of {company} in Ops Hub. "
            "Pick one of this company's vehicles below.",
        )
    else:
        add("vehicle", "block", "No plate in the request. Pick the vehicle below.")

    day = replies.format_date(start)
    if vehicle_type is None:
        add(
            "space",
            "block",
            "Car or scooter is not known. Choose it for the new vehicle below."
            if to_create is not None
            else "Car or scooter is not known. Pick the vehicle first.",
        )
    elif space_taken:
        add(
            "space",
            "block",
            f"The space you picked is no longer free on {day}. Pick another free space.",
        )
    elif chosen_space is None or free_count == 0:
        add(
            "space",
            "block",
            f"No {_VEHICLE[vehicle_type]} space is free from {day}. Offer the waitlist instead.",
        )
    else:
        add("space", "ok", f"Space {chosen_space.number} is free from {day}")

    if space_use is not None and vehicle_type is not None:
        # Parking refuses the allocation past the lease limit; say so before staff approve.
        name = _VEHICLE[vehicle_type]
        lease = f"{space_use.used} of {space_use.limit} {name} spaces its lease allows"
        if space_use.room == 0:
            add(
                "space_limit",
                "block",
                f"{company} already uses {lease} on "
                f"{replies.format_date(space_use.day)}. Approving another is refused: "
                "tell the customer, or ask BeBee to change the lease limit in Ops Hub.",
            )
        else:
            add("space_limit", "ok", f"{company} uses {lease}")

    if code:
        add("card", "ok", f"Parking card {code} ({stock} in stock)")
    else:
        add(
            "card",
            "block",
            "No card in stock. Type the code the building issued, or add cards in Parking cards.",
        )

    if start < earliest:
        add(
            "start_date",
            "confirm",
            f"Starts {day}: the building needs a day to register the card, so the earliest "
            f"start is {replies.format_date(earliest)}. Pick a later date or confirm the "
            "short notice.",
        )
    else:
        add("start_date", "ok", f"Start date {day} leaves a day to register the card")

    if request.details_missing:
        names = ", ".join(f.replace("_", " ") for f in request.details_missing)
        add("details", "note", f"Still missing from the email: {names}. Check before approving.")
    return checks
