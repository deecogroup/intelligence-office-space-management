"""US-10 (#51): propose a vehicle change from a Change vehicle email.

The AI only reads the email (US-03): the new plate, its brand and model, and the date the
customer starts using it, each checked by code in `analysis.py`. This module turns that into
a proposal for staff, in code and without writing anything:

- the new plate is looked up in Directory (`find_vehicle_by_plate`); when it is not there,
  the proposal says which vehicle to create (same owner as the space);
- the space is the holder's current allocation: the new vehicle's owner; for a plate not in
  Directory, the owner the email names (#85), else the sender; with several, the one the
  emails name by its plate or space number (#87, `vehicle_questions.match_vehicles`), else
  staff choose (`allocation_id`);
- the sender's role is checked (`check_permission`, Change vehicle): against the new vehicle,
  or, for a colleague's plate not in Directory, against the vehicle now on their space;
- Parking's `preview_vehicle_change` gives the card, the stock and any reason the change
  is refused (other owner, other type, vehicle on another space, no card in stock...).

Staff approve from the request with `approve_and_send` (#94): Parking's `change_vehicle`
saves the change, then the confirmation staff checked is sent in the customer's thread, as
New space does (US-07). The same change in the admin portal sends nothing. A missing
effective date is a question to the customer (US-06 asks for `start_date`).
"""

import uuid
from collections.abc import Callable
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from deeco.core.exceptions import BusinessRuleError, ConflictError, NotFoundError
from deeco.modules.channels import greeting, replying, service, statuses
from deeco.modules.channels.adapters import ChannelAdapter
from deeco.modules.channels.analysis import Extracted
from deeco.modules.channels.models import Request
from deeco.modules.channels.schemas import (
    ChannelAccountRead,
    NewVehicleSuggestion,
    ProposalStep,
    RefusalReason,
    VehicleChangeApproval,
    VehicleChangeApproveInput,
    VehicleChangeProposal,
    VehicleChangeQuestion,
    VehicleChangeRefusal,
)
from deeco.modules.channels.vehicle_questions import (
    _customer_texts,
    _has_words,
    _plain,
    match_vehicles,
    written_vehicles,
)
from deeco.modules.channels.vehicle_refusal import refusal_drafts, same_vehicle_drafts
from deeco.modules.directory import service as directory
from deeco.modules.parking import service as parking
from deeco.modules.parking.schemas import (
    CardAction,
    ConfirmationDraft,
    VehicleChange,
    VehicleSummary,
)

PROPOSED_TYPE = "change_vehicle"


def propose(
    session: Session,
    tenant_id: uuid.UUID,
    request_id: uuid.UUID,
    *,
    allocation_id: uuid.UUID | None = None,
    card_action: CardAction = "keep",
    today: date | None = None,
) -> VehicleChangeProposal:
    """The proposal for one Change vehicle request. Reads only; never commits."""
    request = session.scalar(
        select(Request).where(Request.tenant_id == tenant_id, Request.id == request_id)
    )
    if request is None:
        raise NotFoundError("Request not found.")
    if request.type != PROPOSED_TYPE:
        raise BusinessRuleError("Chỉ yêu cầu Đổi xe mới có đề xuất đổi xe.")
    extracted = Extracted.model_validate(request.extracted) if request.extracted else None
    today = today or parking.tenant_today()
    steps: list[ProposalStep] = []

    plate = extracted.plate if extracted else None
    brand_model = extracted.vehicle_model if extracted else None
    effective, effective_text, candidates = _effective_date(extracted, steps)
    # #95: why code refuses the change, the first reason found; the customer is told it.
    refusals: list[RefusalReason] = []
    # #97: the space the customer named (or staff picked) that is not the holder's; the
    # refusal names it, as the customer wrote it.
    refused_space: str | None = None
    # #97: the space the "new" plate is already on; the reply asks for the new plate.
    same_space: str | None = None

    def proposal(**fields) -> VehicleChangeProposal:
        values = {
            "request_id": request.id,
            "plate": plate,
            "brand_model": brand_model,
            "effective_date": effective,
            "effective_date_text": effective_text,
            "effective_date_candidates": candidates,
            "new_vehicle": None,
            "vehicle_to_create": None,
            "permission": None,
            "allocations": [],
            "allocation_id": None,
            "review": None,
            "done_changes": parking.list_request_vehicle_changes(session, tenant_id, request.id),
            **fields,
        }
        refusal = (
            _refusal(session, tenant_id, request, refusals, values, space=refused_space)
            if refusals
            else None
        )
        question = None
        if same_space and refusal is None and not values["done_changes"]:
            # Not after this request's own change: then the plate is on the space because
            # staff approved it, and the request shows it as done (DC-88).
            question = _same_vehicle_question(
                session, tenant_id, request, plate.text if plate else "", same_space
            )
        return VehicleChangeProposal(
            **values, steps=steps, ready=not steps, refusal=refusal, question=question
        )

    if request.member_id is None:
        steps.insert(
            0, _step("unknown_sender", "Chưa biết người gửi: liên kết với thành viên trước.")
        )
        return proposal()

    new_vehicle = directory.find_vehicle_by_plate(session, tenant_id, plate.text) if plate else None
    if plate is None:
        steps.insert(0, _step("plate_missing", "Email chưa có biển số xe mới: hỏi lại khách."))
    elif not plate.verified:
        steps.append(
            _step(
                "plate_unverified",
                f"Biển số {plate.text} không đúng định dạng biển Việt Nam (chưa xác minh). "
                "Kiểm tra lại với khách rồi xác nhận.",
            )
        )

    permission = None
    if new_vehicle is not None:
        permission = directory.check_permission(
            session, tenant_id, request.member_id, "change_vehicle", new_vehicle.id
        )
        if not permission.allowed:
            steps.append(_step("not_authorised", permission.reason or "Không được phép."))
            refusals.append(
                "not_in_company" if permission.code == "vehicle_not_in_company" else "not_allowed"
            )

    # Whose space: the new vehicle's owner when the sender may ask for that vehicle (their
    # own, or any of the company's for an administrator); otherwise the sender's own, and
    # Parking refuses a vehicle of another member with the reason (it would be a transfer).
    holder_id = request.member_id
    if new_vehicle is not None and permission is not None and permission.allowed:
        holder_id = new_vehicle.member_id
    elif new_vehicle is None and plate is not None:
        # #85: a plate not in Directory yet is for the owner the email names, not
        # automatically the sender ("Bình's car changes to ..." from the administrator).
        named, problem = _named_owner(session, tenant_id, request.member_id, extracted)
        if problem:
            steps.append(_step("owner_unknown", problem))
            return proposal()
        holder_id = named or holder_id
    allocations = _held_by(session, tenant_id, holder_id, today)
    if new_vehicle is not None and holder_id != request.member_id and not allocations:
        # DC-84: an administrator names a colleague's vehicle and the colleague has no
        # space, so the sender means their own space: that is a transfer, not a change.
        steps.append(
            _step(
                "blocked",
                f"Xe {new_vehicle.plate_raw} thuộc {new_vehicle.member.full_name}, người này "
                "không có chỗ đậu nào đang dùng. Đổi sang xe của người khác là chuyển nhượng "
                "chỗ, chưa hỗ trợ.",
            )
        )
        refusals.append("not_holders_vehicle")
        return proposal(new_vehicle=_summary(new_vehicle), permission=permission)
    if new_vehicle is not None and not refusals:
        # #97: the vehicle is in Directory and its owner holds a space, but the email names
        # (or staff picked) a space of someone else: putting it there would be a transfer,
        # whoever asks, an administrator included. Refused; never "already on the space".
        elsewhere = _space_elsewhere(session, request, allocations, allocation_id, extracted)
        if elsewhere is not None:
            refused_space = elsewhere.space_number
            steps.append(
                _step(
                    "blocked",
                    f"Email nói chỗ {elsewhere.space_number}, nhưng xe {new_vehicle.plate_raw} "
                    f"thuộc {new_vehicle.member.full_name}, không phải người giữ chỗ này. Đổi "
                    "sang xe của người khác là chuyển nhượng chỗ, chưa hỗ trợ.",
                )
            )
            refusals.append("not_holders_vehicle")
            return proposal(
                new_vehicle=_summary(new_vehicle), permission=permission, allocations=allocations
            )
    if refusals:
        # The sender may not ask for this vehicle (a member, or another company's): that is
        # the answer, whichever space the email names or staff picked (#84 S8, staging
        # request 54). Choosing a space would only add "not the holder's space" or "no space".
        return proposal(
            new_vehicle=_summary(new_vehicle) if new_vehicle else None,
            permission=permission,
            allocations=allocations,
        )
    if allocation_id is None and len(allocations) > 1:
        named = match_vehicles(
            allocations, _customer_texts(session, request), extracted, new_plate_read=True
        )
        if len(named) == 1:
            allocation_id = named[0].allocation_id
    chosen = _choose(allocations, allocation_id, steps)
    if new_vehicle is None and holder_id != request.member_id and allocations:
        # The vehicle now on the colleague's space decides (CONFIRM #44): an administrator
        # may ask for it, a member may not. Their spaces are all theirs, so any one answers
        # until staff choose.
        on_space = chosen or allocations[0]
        permission = directory.check_permission(
            session, tenant_id, request.member_id, "change_vehicle", on_space.vehicle_id
        )
        if not permission.allowed:
            steps.append(_step("not_authorised", permission.reason or "Không được phép."))
            refusals.append("not_allowed")

    to_create = None
    if plate is not None and new_vehicle is None:
        to_create = NewVehicleSuggestion(
            member_id=chosen.member_id if chosen else holder_id,
            plate=plate.text,
            plate_verified=plate.verified,
            brand_model=brand_model,
            vehicle_type=chosen.vehicle_type.value if chosen else None,
        )
        steps.append(
            _step(
                "create_vehicle",
                f"Biển số {plate.text} chưa có trong Danh bạ: tạo xe cho chủ chỗ đậu trước.",
            )
        )

    review = None
    if chosen is not None and new_vehicle is not None and chosen.vehicle_id == new_vehicle.id:
        # DC-84: the "new" plate is the vehicle on the space now. Either the change was just
        # approved, or the email gave the plate in use: say which to check, not only that
        # Parking refuses it.
        same_space = chosen.space_number
        steps.append(
            _step(
                "same_vehicle",
                f"{plate.text} đã là xe đang dùng chỗ {chosen.space_number}. Nếu vừa duyệt đổi "
                "xe thì không cần làm gì thêm; nếu chưa, có thể email ghi biển số xe đang dùng: "
                "hỏi lại khách biển số xe mới.",
            )
        )
    elif chosen is not None and effective is not None:
        review = parking.preview_vehicle_change(
            session,
            tenant_id,
            chosen.allocation_id,
            new_vehicle.id if new_vehicle else None,
            effective,
            card_action,
        )
        if review.blocked_reason and new_vehicle is not None:
            steps.append(_step("blocked", review.blocked_reason))
            if review.blocked_code in _CUSTOMER_REFUSALS:
                refusals.append(_CUSTOMER_REFUSALS[review.blocked_code])
        for warning in review.warnings:
            if warning.code != "unverified_plate":  # already a step from the email's plate
                steps.append(_step("confirm", warning.message))

    return proposal(
        new_vehicle=_summary(new_vehicle) if new_vehicle else None,
        vehicle_to_create=to_create,
        permission=permission,
        allocations=allocations,
        allocation_id=chosen.allocation_id if chosen else None,
        review=review,
    )


def _named_owner(
    session: Session, tenant_id: uuid.UUID, sender_id: uuid.UUID, extracted: Extracted | None
) -> tuple[uuid.UUID | None, str | None]:
    """The member the email names as the vehicle's owner (#85): their email first, else their
    name, among the sender's company's active members. (None, None) when the email names no
    one else; (None, why) when it names someone who is not such a member, for staff to ask."""
    if extracted is None or extracted.owner_is_sender:
        return None, None
    email, name = extracted.owner_email, extracted.vehicle_owner
    sender = directory.get_member(session, tenant_id, sender_id)
    if sender is None or not (email or name):
        return None, None
    if email:
        written = email
        member = directory.find_member_by_email(session, tenant_id, email)
    else:
        written = name
        if _has_words(_plain(sender.full_name), _plain(name)):
            return None, None  # the sender's own name, or part of it
        member = directory.find_member_by_name(session, tenant_id, sender.company_id, name)
    if member is None or member.company_id != sender.company_id:
        return None, (
            f"Email nói đây là xe của {written}, nhưng không tìm thấy thành viên đang hoạt động "
            f"nào như vậy ở {sender.company.name}: hỏi lại khách xe của ai."
        )
    return (None if member.id == sender_id else member.id), None


def approve_and_send(
    session: Session,
    tenant_id: uuid.UUID,
    request_id: uuid.UUID,
    data: VehicleChangeApproveInput,
    *,
    actor: str,
    adapter_for: Callable[[ChannelAccountRead], ChannelAdapter | None],
) -> VehicleChangeApproval:
    """Save the vehicle change and send the confirmation (#94, staff action only). Commits.

    The space must be one this request's proposal offers. Parking checks the change again
    and refuses it with nothing saved. Approving again after a failed send changes nothing
    twice (Parking returns the saved change) and sends one email (`idempotency_key`)."""
    request = service.get_request(session, tenant_id, request_id)
    if request.type != PROPOSED_TYPE:
        raise BusinessRuleError("Chỉ yêu cầu Đổi xe mới duyệt đổi xe.")
    if request.status_group == statuses.GROUP_CLOSED:
        raise BusinessRuleError("This request is closed. A new customer message reopens it.")
    # Raises when the space is not one this request is about; a change code refuses (#95,
    # #97: a space of someone else) is never saved, whatever Parking would say.
    proposed = propose(session, tenant_id, request_id, allocation_id=data.allocation_id)
    if proposed.refusal is not None:
        raise BusinessRuleError(
            "Code refuses this change: send the refusal to the customer instead of approving."
        )
    change = parking.change_vehicle(
        session,
        tenant_id,
        data.allocation_id,
        VehicleChange(
            new_vehicle_id=data.new_vehicle_id,
            effective_date=data.effective_date,
            card_action=data.card_action,
            new_card_id=data.new_card_id,
            confirm_past_date=data.confirm_past_date,
            confirm_unverified_plate=data.confirm_unverified_plate,
            source_request_id=request.id,
        ),
        actor,
    )
    if not change.already_saved:
        service.mark_staff_action(session, tenant_id, request.id)
        session.commit()
    try:
        read = replying.send_staff_reply(
            session,
            tenant_id,
            request.id,
            body=data.reply_body,
            outcome=data.outcome,
            idempotency_key=data.idempotency_key,
            actor=actor,
            adapter_for=adapter_for,
        )
    except (BusinessRuleError, ConflictError) as exc:
        session.rollback()
        return VehicleChangeApproval(
            request=service.get_request(session, tenant_id, request.id),
            change=change,
            sent=False,
            send_error=str(exc),
        )
    return VehicleChangeApproval(request=read, change=change, sent=True)


def _effective_date(extracted: Extracted | None, steps: list[ProposalStep]):
    """The start date the email gives, as the effective date. Missing or ambiguous is a
    step for staff; a relative date ("thứ Hai tới") is a suggestion staff check."""
    value = extracted.start_date if extracted else None
    if value is None or (value.value is None and not value.ambiguous):
        steps.append(
            _step(
                "effective_date_missing",
                "Email chưa có ngày bắt đầu dùng xe mới: hỏi lại khách (ngày hiệu lực bắt buộc).",
            )
        )
        return None, value.text if value else None, []
    if value.ambiguous:
        steps.append(
            _step(
                "effective_date_ambiguous",
                f"Ngày “{value.text}” đọc được hai cách: chọn đúng ngày với khách.",
            )
        )
        return None, value.text, value.candidates
    if value.source == "relative":
        steps.append(
            _step(
                "effective_date_suggested",
                f"Ngày hiệu lực {value.value:%d/%m/%Y} được suy ra từ “{value.text}”: "
                "kiểm tra lại.",
            )
        )
    return value.value, value.text, []


def _held_by(session: Session, tenant_id: uuid.UUID, member_id: uuid.UUID, today: date):
    """The member's current and future spaces, from Parking's `list_vehicles` used as it is.
    Not filtered by company: an allocation keeps the company it was created with, and the
    member may have moved since. A tenant has hundreds of allocations, not millions."""
    rows = parking.list_vehicles(session, tenant_id, on_date=today, limit=10_000)
    return [r for r in rows if r.member_id == member_id]


def _space_elsewhere(
    session: Session,
    request: Request,
    allocations,
    allocation_id: uuid.UUID | None,
    extracted: Extracted | None,
):
    """#97: the space of the sender's company, not the holder's, that staff picked or the
    newest email that names spaces names (by number or by the plate on it), when it names
    none of the holder's. None when the change is about the holder's own space."""
    held = {a.allocation_id for a in allocations}
    if allocation_id is not None:
        if allocation_id in held:
            return None
        return next(
            (r for r in _company_rows(session, request) if r.allocation_id == allocation_id),
            None,
        )
    named = written_vehicles(
        _company_rows(session, request),
        _customer_texts(session, request),
        extracted,
        new_plate_read=True,
    )
    if not named or any(r.allocation_id in held for r in named):
        return None
    return named[0]


def _company_rows(session: Session, request: Request):
    """The spaces of the sender's company held now or later, from Parking's
    `list_vehicles`."""
    sender = directory.get_member(session, request.tenant_id, request.member_id)
    if sender is None:
        return []
    rows = parking.list_vehicles(
        session, request.tenant_id, on_date=parking.tenant_today(), limit=10_000
    )
    return [r for r in rows if r.company_id == sender.company_id]


def _choose(allocations, allocation_id: uuid.UUID | None, steps: list[ProposalStep]):
    if allocation_id is not None:
        chosen = next((a for a in allocations if a.allocation_id == allocation_id), None)
        if chosen is None:
            raise BusinessRuleError("Chỗ đậu đã chọn không phải của người giữ chỗ này.")
        return chosen
    if not allocations:
        steps.append(_step("no_allocation", "Người giữ chỗ không có chỗ đậu nào đang dùng."))
        return None
    if len(allocations) > 1:
        numbers = ", ".join(a.space_number for a in allocations)
        steps.append(
            _step(
                "choose_allocation",
                f"Khách có {len(allocations)} chỗ ({numbers}) và email không nói chỗ nào: "
                "chọn chỗ trước khi duyệt.",
            )
        )
        return None
    return allocations[0]


# Parking's reasons that are the customer's to hear (#95); the others (a date, the card
# stock, a vehicle already on another space) are staff's to sort out first.
_CUSTOMER_REFUSALS: dict[str, RefusalReason] = {
    "other_owner": "not_holders_vehicle",
    "other_type": "other_type",
}


def _refusal(
    session: Session,
    tenant_id: uuid.UUID,
    request: Request,
    refusals,
    values,
    *,
    space: str | None = None,
) -> VehicleChangeRefusal:
    """The first refusal, with the reply to the sender drafted by code (#95). `space`: the
    space the refusal is about when it is not one of the holder's (#97)."""
    reason = refusals[0]
    chosen = next(
        (a for a in values["allocations"] if a.allocation_id == values["allocation_id"]), None
    )
    if space is None and chosen is not None:
        space = chosen.space_number
    review = values["review"]
    new_vehicle = values["new_vehicle"]
    plate = values["plate"].text if values["plate"] else (new_vehicle.plate if new_vehicle else "")
    return VehicleChangeRefusal(
        reason=reason,
        drafts=_greeted(
            session,
            tenant_id,
            request,
            refusal_drafts(
                reason,
                language=request.language,
                plate=plate,
                space=space,
                space_type=_value(review.allocation.vehicle_type) if review else None,
                vehicle_type=_value(review.new_vehicle.vehicle_type)
                if review and review.new_vehicle
                else None,
            ),
        ),
    )


def _same_vehicle_question(
    session: Session, tenant_id: uuid.UUID, request: Request, plate: str, space: str
) -> VehicleChangeQuestion:
    """#97: the reply that asks for the new plate, drafted by code."""
    return VehicleChangeQuestion(
        reason="same_vehicle",
        drafts=_greeted(
            session,
            tenant_id,
            request,
            same_vehicle_drafts(language=request.language, plate=plate, space=space),
        ),
    )


def _greeted(
    session: Session, tenant_id: uuid.UUID, request: Request, drafts: list[ConfirmationDraft]
) -> list[ConfirmationDraft]:
    """The drafts greeting whoever wrote the request ("Dear <sender> - <company>,"), as the
    send will, so staff check the email that goes out."""
    return [
        d.model_copy(update={"body": greeting.for_request(session, tenant_id, request.id, d.body)})
        for d in drafts
    ]


def _value(kind) -> str:
    return getattr(kind, "value", kind)


def _summary(vehicle) -> VehicleSummary:
    return VehicleSummary(
        vehicle_id=vehicle.id,
        vehicle_type=vehicle.vehicle_type,
        plate=vehicle.plate_raw,
        plate_verified=vehicle.plate_verified,
        brand_model=vehicle.brand_model,
        member_id=vehicle.member_id,
        member_name=vehicle.member.full_name,
        active=vehicle.deactivated_at is None,
    )


def _step(code: str, message: str) -> ProposalStep:
    return ProposalStep(code=code, message=message)
