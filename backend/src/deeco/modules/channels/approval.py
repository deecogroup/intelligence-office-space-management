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

from sqlalchemy.orm import Session

from deeco.core import audit
from deeco.core.exceptions import BusinessRuleError, ConflictError
from deeco.modules.channels import replies, replying, service, statuses, templates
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
    RequestRead,
)
from deeco.modules.directory import service as directory
from deeco.modules.directory.schemas import RequestType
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
) -> ApprovalProposal:
    """The Approve allocation screen for the request, with staff's choices so far. Reads
    only."""
    request = _new_space_request(session, tenant_id, request_id)
    extracted = request.extracted
    latest = _latest_customer_message(request)
    today = parking.tenant_today()
    earliest = parking.earliest_start_date(today)
    if request.allocations:
        # Approved already (the reply may not have gone out): show what was saved, not a
        # new proposal, so a second send confirms the same space.
        return _approved(session, tenant_id, request, latest, earliest)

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
    if vehicle_id is not None:
        vehicle = next((v for v in vehicles if v.id == vehicle_id), None)
        if vehicle is None:
            raise BusinessRuleError("This vehicle is not one of the company's active vehicles.")
    else:
        vehicle = _match_plate(session, tenant_id, plate_text, vehicles)
    vehicle_type = (
        vehicle.vehicle_type if vehicle else (extracted.vehicle_type if extracted else None)
    )

    spaces, free_count, chosen_space, space_taken = [], 0, None, False
    if vehicle_type is not None:
        found = parking.check_availability(
            session, tenant_id, VehicleType(vehicle_type), start, limit=parking.MAX_CANDIDATES
        )
        spaces, free_count = found.candidates, found.free_count
        if space_id is not None:
            chosen_space = next((c for c in spaces if c.space_id == space_id), None)
            if chosen_space is None and not _is_free(
                session, tenant_id, vehicle_type, start, space_id
            ):
                space_taken = True
        if chosen_space is None and not space_taken and spaces:
            chosen_space = spaces[0]

    stock = parking.card_stock(session, tenant_id)
    typed = (card_code or "").strip().upper() or None
    code = typed or stock.next_code
    card_source = "staff" if typed else ("stock" if code else None)

    space_use = (
        parking.company_space_use(session, tenant_id, request.company_id, vehicle_type, start)
        if request.company_id and vehicle_type
        else None
    )
    checks = _checks(
        session,
        tenant_id,
        request,
        vehicle=vehicle,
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
    reply = None
    if vehicle and chosen_space and code and latest is not None:
        email = templates.allocation_confirmation(
            request.language or "en",
            subject=latest.subject,
            request_number=request.request_number,
            vehicle_type=vehicle.vehicle_type,
            plate=vehicle.plate,
            space=chosen_space.number,
            zone=chosen_space.zone_name,
            start_date=start,
            first_month=parking.first_month_basis(start),
            card_code=code,
        )
        reply = ApprovalReply(
            language=email.language,
            to=latest.sender_external_id,
            subject=email.subject,
            body=email.body,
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
    )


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
    if request.status_group == statuses.GROUP_CLOSED:
        raise BusinessRuleError("This request is closed. A new customer message reopens it.")
    if request.stall is not None:
        raise BusinessRuleError("This request is stopped. Follow the guide on the request first.")
    if request.member_id is None or request.company_id is None:
        raise BusinessRuleError("The sender is not matched to a member company.")

    allocation = next((a for a in request.allocations if a.vehicle_id == data.vehicle_id), None)
    if allocation is None:
        vehicle = directory.get_vehicle(session, tenant_id, data.vehicle_id)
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
                space_id=data.space_id,
                start_date=data.start_date,
                issue_card=True,
                card_code=data.card_code,
                confirm_short_notice=data.confirm_short_notice,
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
        if request.waitlist is not None and request.waitlist.position is not None:
            # US-08: the customer has a space now, so they leave the queue.
            parking.leave_waitlist(
                session,
                tenant_id,
                request.waitlist.id,
                status="allocated",
                reason=None,
                actor=actor,
                commit=False,
            )
        service.mark_staff_action(session, tenant_id, request.id)
        session.commit()

    try:
        read = replying.send_staff_reply(
            session,
            tenant_id,
            request.id,
            body=data.reply_body,
            outcome="sent",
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


def _approved(
    session: Session,
    tenant_id: uuid.UUID,
    request: RequestRead,
    latest,
    earliest: date,
) -> ApprovalProposal:
    allocation = request.allocations[0]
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
        )
        reply = ApprovalReply(
            language=email.language,
            to=latest.sender_external_id,
            subject=email.subject,
            body=email.body,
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
            member_name=v.member_name,
            has_space=parking.has_active_allocation(session, tenant_id, v.id),
        )
        for v in rows
    ]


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
    session: Session, tenant_id: uuid.UUID, vehicle_type: str, start: date, space_id: uuid.UUID
) -> bool:
    """Whether a space beyond the first candidates shown is still free."""
    found = parking.check_availability(
        session, tenant_id, VehicleType(vehicle_type), start, limit=500
    )
    return any(c.space_id == space_id for c in found.candidates)


def _checks(
    session: Session,
    tenant_id: uuid.UUID,
    request: RequestRead,
    *,
    vehicle: ApprovalVehicle | None,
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

    if vehicle is not None:
        add("vehicle", "ok", f"Vehicle {vehicle.plate} is registered to {company}")
        if vehicle.has_space:
            add("vehicle_free", "block", f"Vehicle {vehicle.plate} already has a space")
        else:
            add("vehicle_free", "ok", "Vehicle is not on another active allocation")
    elif plate_text:
        add(
            "vehicle",
            "block",
            f"Plate {plate_text} is not a vehicle of {company} in Admin. "
            "Add it under Vehicles, or pick the vehicle below.",
        )
    else:
        add("vehicle", "block", "No plate in the request. Pick the vehicle below.")

    day = replies.format_date(start)
    if vehicle_type is None:
        add("space", "block", "Car or scooter is not known. Pick the vehicle first.")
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
                "tell the customer, or ask BeBee to change the lease limit in Admin.",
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
