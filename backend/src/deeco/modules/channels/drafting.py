"""US-04 (#45): draft the reply in the customer's language, and let staff switch it.

After labelling (`RequestLabelled`) the AI drafts a reply in the language labelling found
for the latest customer email: Vietnamese stays Vietnamese, English stays English, any
other language gets English and a note to staff. The request moves to `ai_draft_ready`.

Staff can switch the language (or draft again): the draft is written again and the earlier
one is kept as `replaced`, so its text stays in the history. A failed call is stored as a
`failed` row and leaves the current draft as it was.

The AI only suggests text: these functions are the code that writes, and staff send.
Sending is US-17 (#58).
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
from deeco.modules.channels import events, llm, replies, service, statuses
from deeco.modules.channels.analysis import Extracted
from deeco.modules.channels.models import ReplyDraft, Request, RequestMessage
from deeco.modules.channels.replies import ReplyLanguage
from deeco.modules.channels.schemas import RequestRead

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
    (`replies.instruction_for`: a New space request without a vehicle type asks for it).
    Returns the new row (`current` or `failed`), or None when skipped.

    Commits. An automatic draft is skipped when the request cannot be drafted or already
    has a draft; a staff draft raises `BusinessRuleError` instead.
    """
    if instruction is not None and instruction not in replies.INSTRUCTIONS:
        raise BusinessRuleError(f"Unknown reply instruction: {instruction}")
    if language is not None and language not in replies.REPLY_LANGUAGES:
        raise BusinessRuleError("Drafts are written in Vietnamese or English.")
    request = _request(session, tenant_id, request_id)
    problem = _cannot_draft(session, request)
    if problem is None and trigger == "auto" and _current(session, request) is not None:
        problem = "The request already has a draft."
    if problem is not None:
        session.rollback()
        if trigger == "auto":
            return None
        raise BusinessRuleError(problem)
    message = _latest_customer_message(session, tenant_id, request_id)
    if message is None:
        session.rollback()
        if trigger == "auto":
            return None
        raise BusinessRuleError("The request has no customer message with text.")

    detected = request.language
    auto_language, note = replies.reply_language(detected)
    target: ReplyLanguage = language or auto_language  # type: ignore[assignment]
    if target != auto_language:
        # Staff chose the language; the note is about the automatic choice only.
        note = None
    extracted = Extracted.model_validate(request.extracted) if request.extracted else None
    if instruction is None:
        instruction = replies.instruction_for(request.type, extracted)
    facts = replies.facts_for(request.request_number, extracted, target)
    view = replies.view_for(request.type, request.summary_en, extracted, facts)  # type: ignore[arg-type]
    request_type = request.type
    # No lock is held during the call.
    try:
        result = llm.draft_reply(
            session,
            llm.LlmContext(tenant_id=tenant_id, request_id=request_id, message_id=message.id),
            view,
            facts=facts,
            language=target,
            instruction=replies.INSTRUCTIONS[instruction],
            settings=settings,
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
    current = _current(session, request)
    if current is not None:
        current.status = "replaced"
        current.replaced_at = now
        session.flush()
    row.status = "current"
    row.body = result.body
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
    return row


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


# Event wiring


def register(
    engine: Engine, settings: Settings, *, transport: llm.Transport | None = None
) -> Callable[[], None]:
    """Draft a reply for every request the AI labelled. Returns a function that
    unsubscribes. In process until the job queue (#21), like labelling."""

    def on_labelled(event: events.Event) -> None:
        assert isinstance(event, events.RequestLabelled)
        with Session(engine) as session:
            set_tenant(session, event.tenant_id)
            draft_request(
                session, event.tenant_id, event.request_id, settings=settings, transport=transport
            )

    events.subscribe(events.RequestLabelled, on_labelled)
    return lambda: events.unsubscribe(events.RequestLabelled, on_labelled)


# Helpers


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
