"""US-04 (#45): draft the reply in the customer's language, and let staff switch it.

After labelling (`RequestLabelled`) the AI drafts a reply in the language labelling found
for the latest customer email: Vietnamese stays Vietnamese, English stays English, any
other language gets English and a note to staff. The request moves to `ai_draft_ready`.

Staff can switch the language (or draft again): the draft is written again and the earlier
one is kept as `replaced`, so its text stays in the history. A failed call is stored as a
`failed` row and leaves the current draft as it was.

US-06 (#47): a request missing template details gets a draft that asks for all of them in
one email; code writes the list (`{{missing_details}}`). When staff send it the request
waits in `needs_info` (`mark_details_requested`, called by sending in US-17). The customer's
reply reopens it, labelling merges the details, and the draft is written again: a shorter
follow-up while details are still missing, otherwise the next step.

The AI only writes text: these functions are the code that stores it. An automatic draft
(`auto`, `reply`) is sent to the customer without staff (`auto_reply.py`, DC-41); a draft
staff ask for is sent by staff (US-17 #58).
"""

import logging
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from deeco.core import audit
from deeco.core.config import Settings
from deeco.core.exceptions import BusinessRuleError, NotFoundError
from deeco.core.tenancy import set_tenant
from deeco.modules.channels import (
    analysis,
    attachment_files,
    availability,
    events,
    greeting,
    holds,
    llm,
    remaining,
    replies,
    service,
    statuses,
    vehicle_questions,
)
from deeco.modules.channels.analysis import Extracted
from deeco.modules.channels.models import (
    ReplyDraft,
    Request,
    RequestMessage,
    RequestStatusHistory,
)
from deeco.modules.channels.replies import ReplyLanguage
from deeco.modules.channels.schemas import RequestRead
from deeco.modules.parking import service as parking

logger = logging.getLogger("deeco.channels.drafting")

SYSTEM_ACTOR = service.SYSTEM_ACTOR

# A draft may be written while the request is with staff and nothing has stalled it.
# Unknown sender, not authorised, not labelled and no text get no AI draft (US-02, #38).
DRAFTABLE = (statuses.NEW, statuses.NEEDS_REVIEW, statuses.AI_DRAFT_READY)
# A successful draft moves these to `ai_draft_ready`.
_TO_DRAFT_READY = (statuses.NEW, statuses.NEEDS_REVIEW)


def draft_request(
    session: Session,
    tenant_id: uuid.UUID,
    request_id: uuid.UUID,
    *,
    settings: Settings,
    language: str | None = None,
    trigger: str = "auto",
    instruction: str | None = None,
    actor: str = SYSTEM_ACTOR,
    transport: llm.Transport | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> ReplyDraft | None:
    """Write a draft and make it the current one. `language` None means the customer's
    language; `instruction` None means the one the request's details call for
    (`replies.instruction_for`: a request missing template details asks for them, US-06).
    Returns the new row (`current` or `failed`), or None when skipped.

    Commits. An automatic draft is skipped when the request cannot be drafted or already
    has a draft; a draft after a customer reply (`reply`) replaces the current one, since
    that answered an older email. A staff draft raises `BusinessRuleError` instead.
    DC-41 (one reply): an automatic draft that would ask for nothing is skipped once the
    customer has the reply that confirms the request; staff read the new email.
    """
    if instruction is not None and instruction not in replies.INSTRUCTIONS:
        raise BusinessRuleError(f"Unknown reply instruction: {instruction}")
    if language is not None and language not in replies.REPLY_LANGUAGES:
        raise BusinessRuleError("Drafts are written in Vietnamese or English.")
    automatic = trigger in ("auto", "reply")
    if trigger == "reply":
        # US-24: a reply to spaces held for the customer is read first, so the draft
        # follows the answer (it is read once per email; the listener may have read it).
        holds.read_answer(
            session, tenant_id, request_id, settings=settings, transport=transport, sleep=sleep
        )
        # DC-100: likewise the answer to "register the spaces left first?".
        remaining.read_answer(
            session, tenant_id, request_id, settings=settings, transport=transport, sleep=sleep
        )
    request = _request(session, tenant_id, request_id)
    problem = _cannot_draft(session, request)
    if problem is None and trigger == "auto" and _current(session, request) is not None:
        problem = "The request already has a draft."
    if problem is not None:
        session.rollback()
        if automatic:
            return None
        raise BusinessRuleError(problem)
    if automatic and _withdrawn(session, request):
        # US-31: the customer no longer wants it. No ordinary reply goes out: staff close
        # the request, and code sends the closing email then (`withdrawal.py`).
        _hand_to_staff(session, request, statuses.REASON_CUSTOMER_WITHDREW)
        return None
    message = _latest_customer_message(session, tenant_id, request_id)
    if message is None:
        session.rollback()
        if automatic:
            return None
        raise BusinessRuleError("The request has no customer message with text.")
    if automatic and attachment_files.holds_reply(session, tenant_id, request_id):
        # US-32: a file is being read, or its rows wait for staff. The reply follows once
        # they settle (`draft_after_files`), so it does not ask for what the file gave.
        session.rollback()
        return None

    detected = request.language
    auto_language, note = replies.reply_language(detected)
    target: ReplyLanguage = language or auto_language  # type: ignore[assignment]
    if target != auto_language:
        # Staff chose the language; the note is about the automatic choice only.
        note = None
    extracted = Extracted.model_validate(request.extracted) if request.extracted else None
    asked_before = _asked_before(session, request)
    # DC-51: a change that names no vehicle, or a move to a type the holder has no vehicle
    # of, is asked about like a missing detail (code decides, from Parking and Directory).
    vehicle_lines = vehicle_questions.questions(session, request, extracted, target)
    # US-32: a row of the email's files with a plate or date code could not accept is still
    # in the details; the customer is asked to check it.
    vehicle_lines += [
        replies.file_row_line(name, number, row, target)
        for name, number, row in attachment_files.flagged_rows(session, tenant_id, message.id)
    ]
    to_ask = analysis.needs_asking(extracted, request.type) or bool(vehicle_lines)
    if (
        instruction is None
        or instruction == replies.OFFER_REMAINING
        or (instruction in replies.ASK_INSTRUCTIONS and not to_ask)
    ):
        # Nothing left to ask (for example a language switch after the reply came): the
        # instruction follows the details now.
        instruction = replies.instruction_for(
            request.type, extracted, asked_before=asked_before, more_to_ask=bool(vehicle_lines)
        )
    extra: dict[str, str] = {}
    if instruction in replies.ASK_INSTRUCTIONS:
        lines = [replies.questions(extracted, request.type, target), *vehicle_lines]
        extra["missing_details"] = replies.DETAIL_SEPARATOR.join(line for line in lines if line)
    # US-24: spaces held already, or to hold now (every detail in, free spaces, a fee).
    held = parking.get_request_holds(session, tenant_id, request_id)
    # Parking is asked once for the free spaces: for the hold and for the paragraph.
    checked = (
        availability.free_spaces(session, tenant_id, extracted, request.company_id)
        if not held
        and request.type == availability.CHECKED_TYPE
        and extracted is not None
        and analysis.requested_vehicles(extracted)
        else None
    )
    # DC-100: past the company's lease limit, the first reply says so and asks whether to
    # register the spaces left first. The price waits for the customer to agree.
    short = (
        availability.lease_shortfall(session, tenant_id, request, extracted)
        if extracted is not None and not held
        else []
    )
    wanted = analysis.requested_vehicles(extracted)
    answer = extracted.remaining_answer if extracted is not None else None
    found = checked[0] if checked else None
    priced = True
    if short and instruction in replies.ASK_INSTRUCTIONS:
        if answer is None:
            extra["free_spaces"] = remaining.note(short, wanted, target)
    elif short:
        fits = remaining.fitting(wanted, short)
        if answer == "accept" and fits:
            wanted = fits
            counts = dict(fits)
            found = [(t, counts[t], free, use) for t, _, free, use in found or [] if t in counts]
        else:
            priced = False
            instruction = replies.DEFAULT_INSTRUCTION
            if fits and answer is None and not remaining.offered_alone(session, request):
                instruction = replies.OFFER_REMAINING
            if instruction == replies.OFFER_REMAINING or not fits:
                extra["free_spaces"] = remaining.note(short, wanted, target)
    hold_plan = None
    if not priced:
        pass
    elif held:
        if instruction == replies.CONFIRM_HOLD:
            hold_plan = holds.plan_from_held(session, tenant_id, held)
            if hold_plan is None:
                instruction = replies.DEFAULT_INSTRUCTION
    elif automatic and settings.auto_send_ai_replies and instruction == replies.DEFAULT_INSTRUCTION:
        # The hold starts with the email that tells the customer, so only when it is sent
        # without staff (DC-41).
        hold_plan = holds.plan(session, tenant_id, request, extracted, found=found, wanted=wanted)
        if hold_plan is not None:
            instruction = replies.CONFIRM_HOLD
    elif instruction == replies.CONFIRM_HOLD:
        # Staff redraft a hold email after the hold ended: the price without the card time.
        instruction = replies.DEFAULT_INSTRUCTION
    if priced and instruction in (replies.DEFAULT_INSTRUCTION, replies.CONFIRM_PRICE):
        # DC-100: nothing is held, but the customer reads the price.
        hold_plan = holds.quote(session, tenant_id, request, extracted, wanted=wanted)
        instruction = replies.CONFIRM_PRICE if hold_plan else replies.DEFAULT_INSTRUCTION
    if (
        automatic
        and instruction not in replies.WAITING_INSTRUCTIONS
        and _told_before(session, request)
    ):
        # DC-41 (one reply): the customer already has the reply that confirms the request;
        # nothing is asked, so no second one. Staff read the new email.
        _hand_to_staff(session, request, statuses.REASON_TOLD_BEFORE, keep=True)
        return None
    if hold_plan is not None:
        extra["hold_details"] = holds.details(
            hold_plan, target, bicycles=analysis.has_bicycles(extracted)
        )
    # Spaces held for the customer are not checked again.
    hold_paragraph = instruction == replies.CONFIRM_HOLD or bool(held)
    waitlist_position: int | None = None
    if (
        not hold_paragraph
        and request.type == availability.CHECKED_TYPE
        and analysis.requested_vehicles(extracted)
    ):
        # US-05: code checks whether there are enough free spaces per type. DC-41 (one
        # reply): the customer is no longer told about BeBee's free spaces, only about the
        # company's lease limit (DC-100, above).
        assert extracted is not None
        found, _start = checked or availability.free_spaces(
            session, tenant_id, extracted, request.company_id
        )
        # US-08: no space, so the vehicles join the queue (no email about it, DC-41).
        waitlist = availability.waitlist_for_draft(
            session, request, extracted, found, join=automatic
        )
        if waitlist:
            waitlist_position = waitlist[0][2]
    free_spaces = "free_spaces" in extra
    if free_spaces and analysis.has_bicycles(extracted):
        extra["free_spaces"] = f"{replies.BICYCLE_NOTE[target]}\n\n{extra['free_spaces']}"
    facts = replies.facts_for(extracted, target, extra)
    summary_en = request.summary_en
    if attachment_files.used_files(session, tenant_id, request_id):
        # US-32: the details came from a file, so the reply is written from them, as for an
        # email that gives them in its text, not from the email's "see the attached list".
        summary_en = replies.details_summary(request.type, extracted)  # type: ignore[arg-type]
    view = replies.view_for(request.type, summary_en, extracted, facts)  # type: ignore[arg-type]
    request_type = request.type
    # No lock is held during the call.
    try:
        result = llm.draft_reply(
            session,
            llm.LlmContext(tenant_id=tenant_id, request_id=request_id, message_id=message.id),
            view,
            facts=facts,
            language=target,
            instruction=replies.task_for(instruction, free_spaces=free_spaces),
            settings=settings,
            required=replies.required_placeholders(instruction, free_spaces=free_spaces),
            transport=transport,
            sleep=sleep,
        )
        failure = None
    except llm.LlmError as exc:
        result, failure = None, exc

    request = _request(session, tenant_id, request_id, lock=True)
    now = datetime.now(UTC)
    row = ReplyDraft(
        tenant_id=tenant_id,
        request_id=request_id,
        message_id=message.id,
        language=target,
        detected_language=detected,
        language_note=note,
        trigger=trigger,
        instruction=instruction,
        subject=replies.reply_subject(message.subject, target),
        prompt_version=llm.DRAFT_PROMPT_VERSION,
        created_by=actor,
        created_at=now,
        waitlist_position=waitlist_position,
    )
    stale = request.type != request_type or _cannot_draft(session, request) is not None
    if failure is not None or stale:
        row.status = "failed"
        if failure is not None:
            row.reason, row.error_type = failure.reason, failure.error_type
        else:
            # Relabelled or stalled while the AI was writing: the text no longer fits.
            row.reason, row.error_type = "request_changed", "stale"
        session.add(row)
        session.commit()
        logger.info(
            "draft failed request=%s reason=%s error=%s", request_id, row.reason, row.error_type
        )
        return row

    assert result is not None
    if instruction == replies.CONFIRM_HOLD and hold_plan is not None and not held:
        try:
            with session.begin_nested():
                holds.place(session, request, hold_plan, actor=actor)
        except BusinessRuleError as exc:
            # A space was taken while the AI was writing: the text no longer fits.
            row.status, row.reason, row.error_type = "failed", "hold_failed", "hold_failed"
            session.add(row)
            session.commit()
            logger.info("draft failed request=%s reason=hold_failed error=%s", request_id, exc)
            return row
    current = _current(session, request)
    if current is not None:
        current.status = "replaced"
        current.replaced_at = now
        session.flush()
    row.status = "current"
    # "Dear Customer," becomes the member's name and company; the AI never sees them.
    row.body = greeting.for_request(session, tenant_id, request_id, result.body)
    row.model = result.model
    session.add(row)
    session.flush()
    if request.status in _TO_DRAFT_READY:
        service.set_request_status(session, tenant_id, request_id, statuses.AI_DRAFT_READY, actor)
    audit.record(
        tenant_id=tenant_id,
        actor=actor,
        action="draft",
        entity="request",
        entity_id=request_id,
        changes={
            "draft_id": row.id,
            "language": target,
            "trigger": trigger,
            "replaced_draft_id": current.id if current else None,
        },
    )
    session.commit()
    if automatic:
        # DC-41: the worker sends an automatic draft to the customer (`auto_reply.py`).
        events.publish(events.DraftWritten(tenant_id, request_id, row.id))
    return row


def draft_after_files(
    session: Session,
    tenant_id: uuid.UUID,
    request_id: uuid.UUID,
    *,
    settings: Settings,
    transport: llm.Transport | None = None,
) -> ReplyDraft | None:
    """The automatic draft a request's attached files held back (US-32 #99), once they
    were read (and their rows used). Only while the latest customer email has no
    draft yet: a reply that already went out (the scan took too long) is not written
    twice. `reply` replaces the draft of an earlier email; `auto` is the first one."""
    if not awaits_draft_after_files(session, tenant_id, request_id):
        session.rollback()
        return None
    request = _request(session, tenant_id, request_id)
    trigger = "reply" if _current(session, request) is not None else "auto"
    session.rollback()
    return draft_request(
        session, tenant_id, request_id, settings=settings, trigger=trigger, transport=transport
    )


def awaits_draft_after_files(session: Session, tenant_id: uuid.UUID, request_id: uuid.UUID) -> bool:
    """The request can be drafted, its files no longer hold the reply, and its latest
    customer email has no draft yet, not even a failed one (catch-up never repeats a failed
    call). Reads only."""
    request = _request(session, tenant_id, request_id)
    if _cannot_draft(session, request) is not None:
        return False
    if attachment_files.holds_reply(session, tenant_id, request_id):
        return False
    message = _latest_customer_message(session, tenant_id, request_id)
    if message is None:
        return False
    drafted = session.scalar(
        select(ReplyDraft.id)
        .where(
            ReplyDraft.tenant_id == tenant_id,
            ReplyDraft.request_id == request_id,
            ReplyDraft.message_id == message.id,
        )
        .limit(1)
    )
    return drafted is None


def switch_language(
    session: Session,
    tenant_id: uuid.UUID,
    request_id: uuid.UUID,
    *,
    language: str,
    actor: str,
    settings: Settings,
    transport: llm.Transport | None = None,
) -> RequestRead:
    """Staff switch the draft to the other language: it is written again, and the earlier
    text stays in the history. Asking for the language it is already in is an error."""
    request = _request(session, tenant_id, request_id)
    current = _current(session, request)
    if current is not None and current.language == language:
        session.rollback()
        raise BusinessRuleError("The draft is already in this language.")
    instruction = current.instruction if current is not None else None
    draft_request(
        session,
        tenant_id,
        request_id,
        settings=settings,
        language=language,
        trigger="language_switch",
        instruction=instruction,
        actor=actor,
        transport=transport,
    )
    return service.get_request(session, tenant_id, request_id)


def redraft(
    session: Session,
    tenant_id: uuid.UUID,
    request_id: uuid.UUID,
    *,
    actor: str,
    settings: Settings,
    transport: llm.Transport | None = None,
) -> RequestRead:
    """Staff draft again, in the language of the latest customer email (a thread that
    switches language follows its latest email), with the instruction the details call for
    now. The earlier draft stays in the history."""
    # The instruction follows the details now: once the vehicle type is known, the draft
    # no longer asks for it (US-05).
    draft_request(
        session,
        tenant_id,
        request_id,
        settings=settings,
        trigger="staff",
        actor=actor,
        transport=transport,
    )
    return service.get_request(session, tenant_id, request_id)


def mark_details_requested(
    session: Session, tenant_id: uuid.UUID, request_id: uuid.UUID, *, actor: str
) -> RequestRead:
    """Staff sent the question for missing details (US-06): the request waits in
    `needs_info` until the customer replies (a reply reopens it, `service.ingest`). Sending
    (US-17) calls this; until then staff mark it from the request. Commits."""
    request = _request(session, tenant_id, request_id, lock=True)
    current = _current(session, request)
    if request.status != statuses.AI_DRAFT_READY or current is None:
        session.rollback()
        raise BusinessRuleError("Only a request with a draft ready can wait for details.")
    if current.instruction not in replies.WAITING_INSTRUCTIONS:
        session.rollback()
        raise BusinessRuleError("The current draft does not ask the customer for details.")
    extracted = Extracted.model_validate(request.extracted) if request.extracted else None
    missing = analysis.missing_required(extracted, request.type)
    service.set_request_status(
        session,
        tenant_id,
        request_id,
        statuses.NEEDS_INFO,
        actor,
        reason=statuses.REASON_DETAILS_REQUESTED,
    )
    audit.record(
        tenant_id=tenant_id,
        actor=actor,
        action="request_details",
        entity="request",
        entity_id=request_id,
        changes={"draft_id": current.id, "missing_fields": missing},
    )
    session.commit()
    return service.get_request(session, tenant_id, request_id)


# Event wiring


def register(
    engine: Engine, settings: Settings, *, transport: llm.Transport | None = None
) -> Callable[[], None]:
    """Draft a reply for every request the AI labelled, and again when a customer reply
    changed its details (US-06). Returns a function that unsubscribes. In process until the
    job queue (#21), like labelling."""

    def on_labelled(event: events.Event) -> None:
        assert isinstance(event, events.RequestLabelled)
        with Session(engine) as session:
            set_tenant(session, event.tenant_id)
            draft_request(
                session, event.tenant_id, event.request_id, settings=settings, transport=transport
            )

    def on_details_updated(event: events.Event) -> None:
        assert isinstance(event, events.RequestDetailsUpdated)
        if event.source == "attachment":
            on_files_settled(event)
            return
        if event.source != "reply":
            return
        with Session(engine) as session:
            set_tenant(session, event.tenant_id)
            draft_request(
                session,
                event.tenant_id,
                event.request_id,
                settings=settings,
                trigger="reply",
                transport=transport,
            )

    def on_files_settled(event: events.Event) -> None:
        # US-32: the files no longer hold the reply (read, and their rows used if any).
        assert isinstance(event, events.AttachmentsSettled | events.RequestDetailsUpdated)
        with Session(engine) as session:
            set_tenant(session, event.tenant_id)
            draft_after_files(
                session, event.tenant_id, event.request_id, settings=settings, transport=transport
            )

    events.subscribe(events.RequestLabelled, on_labelled)
    events.subscribe(events.RequestDetailsUpdated, on_details_updated)
    events.subscribe(events.AttachmentsSettled, on_files_settled)

    def unsubscribe() -> None:
        events.unsubscribe(events.RequestLabelled, on_labelled)
        events.unsubscribe(events.RequestDetailsUpdated, on_details_updated)
        events.unsubscribe(events.AttachmentsSettled, on_files_settled)

    return unsubscribe


# Helpers


def _withdrawn(session: Session, request: Request) -> bool:
    extracted = Extracted.model_validate(request.extracted) if request.extracted else None
    held = bool(parking.get_request_holds(session, request.tenant_id, request.id))
    return service.customer_withdrew(request, extracted, held=held)


def _hand_to_staff(session: Session, request: Request, reason: str, *, keep: bool = False) -> None:
    """No automatic draft: the request waits with staff (`needs_review`). `keep`: the
    reason stays on the request (`status_reason`) for the staff app. Commits."""
    if request.status != statuses.NEEDS_REVIEW or keep:
        service.set_request_status(
            session,
            request.tenant_id,
            request.id,
            statuses.NEEDS_REVIEW,
            SYSTEM_ACTOR,
            reason=reason,
            status_reason=reason if keep else None,
        )
    session.commit()
    logger.info("draft skipped request=%s reason=%s", request.id, reason)


def _told_before(session: Session, request: Request) -> bool:
    """DC-41: a reply that asked for nothing (the confirmation) was sent for the request."""
    return (
        session.scalar(
            select(ReplyDraft.id)
            .where(
                ReplyDraft.tenant_id == request.tenant_id,
                ReplyDraft.request_id == request.id,
                ReplyDraft.status == "sent",
                ReplyDraft.instruction.not_in(replies.WAITING_INSTRUCTIONS),
            )
            .limit(1)
        )
        is not None
    )


def _request(
    session: Session, tenant_id: uuid.UUID, request_id: uuid.UUID, *, lock: bool = False
) -> Request:
    query = select(Request).where(Request.tenant_id == tenant_id, Request.id == request_id)
    if lock:
        query = query.with_for_update()
    request = session.scalar(query)
    if request is None:
        raise NotFoundError("Request not found.")
    return request


def _cannot_draft(session: Session, request: Request) -> str | None:
    if request.type is None:
        return "The request has no type yet."
    if request.status not in DRAFTABLE:
        return "A draft can only be written while the request is with staff."
    return None


def _asked_before(session: Session, request: Request) -> bool:
    """The customer has been asked for details before: the request has waited in
    `needs_info` (US-06). The next question is the shorter follow-up."""
    return (
        session.scalar(
            select(RequestStatusHistory.id)
            .where(
                RequestStatusHistory.tenant_id == request.tenant_id,
                RequestStatusHistory.request_id == request.id,
                RequestStatusHistory.to_status == statuses.NEEDS_INFO,
            )
            .limit(1)
        )
        is not None
    )


def _current(session: Session, request: Request) -> ReplyDraft | None:
    return session.scalar(
        select(ReplyDraft).where(
            ReplyDraft.tenant_id == request.tenant_id,
            ReplyDraft.request_id == request.id,
            ReplyDraft.status == "current",
        )
    )


def _latest_customer_message(
    session: Session, tenant_id: uuid.UUID, request_id: uuid.UUID
) -> RequestMessage | None:
    return session.scalar(
        select(RequestMessage)
        .where(
            RequestMessage.tenant_id == tenant_id,
            RequestMessage.request_id == request_id,
            RequestMessage.direction == "in",
            RequestMessage.has_text.is_(True),
        )
        .order_by(RequestMessage.received_at.desc(), RequestMessage.created_at.desc())
        .limit(1)
    )
