"""US-03 (#44): label each request and pull out its details, and let staff relabel it.

After ingest (`RequestCreated` with status `new`), or once an unknown sender is matched
(`SenderMatched` with status `new`, US-02), the latest customer message goes to
`llm.analyze_request`. The answer and its checked details are stored per message in
`request_ai_results` and copied to the request (`type`, `language`, `summary`, `extracted`).
When the call gives up the request moves to `not_labelled` with reason `ai_timeout` or
`ai_invalid`, `RequestNotLabelled` is raised for the staff notice (US-16), and nothing
downstream starts. Staff can retry, or set the type themselves.

A customer reply on a labelled request is read again for its type (trigger `reply`), so
the language follows the latest email (US-04); the type and status stay as they are.

A relabel is logged in `label_corrections` (the old label stays there), re-runs the
extraction for the new type, and is exported as a candidate AI test set case.

The AI only suggests: these functions are the code that writes, and every write is ours.
"""

import logging
import time
import uuid
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from deeco.core import audit
from deeco.core.config import Settings
from deeco.core.exceptions import BusinessRuleError, NotFoundError
from deeco.core.tenancy import set_tenant
from deeco.modules.channels import analysis, attachments, events, llm, owners, service, statuses
from deeco.modules.channels.analysis import Extracted, RequestAnalysis
from deeco.modules.channels.models import (
    LabelCorrection,
    Request,
    RequestAiResult,
    RequestMessage,
)
from deeco.modules.channels.schemas import RequestRead

logger = logging.getLogger("deeco.channels.labelling")

SYSTEM_ACTOR = service.SYSTEM_ACTOR
# Dates in emails are read against the day in Vietnam (no daylight saving time).
ICT = timezone(timedelta(hours=7))

# A request the AI may label: new and not labelled yet, or waiting after a failed call.
_LABELLABLE = (statuses.NEW, statuses.NOT_LABELLED)


# Labelling


def label_request(
    session: Session,
    tenant_id: uuid.UUID,
    request_id: uuid.UUID,
    *,
    settings: Settings,
    trigger: str = "ingest",
    actor: str = SYSTEM_ACTOR,
    transport: llm.Transport | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> str:
    """Label one request. Returns `labelled`, `not_labelled` or `skipped`.

    Skipped when the request is not `new` (ingest) or `not_labelled` (retry), already has a
    type, or has no customer message with text. Commits, then publishes the event.
    """
    request = _request(session, tenant_id, request_id)
    if not _may_label(request, trigger):
        session.rollback()
        return "skipped"
    message, prior = _input_messages(session, tenant_id, request_id)
    if message is None:
        session.rollback()
        return "skipped"
    # No lock is held during the call: a reply arriving meanwhile is not blocked.
    try:
        result = _analyze(session, request, message, prior, settings, None, transport, sleep)
        failure = None
    except llm.LlmError as exc:
        result, failure = None, exc

    request = _request(session, tenant_id, request_id, lock=True)
    row = _store_result(session, request, message, trigger, result, failure)
    if not _may_label(request, trigger):
        # Changed while the AI was reading (for example staff set the type): keep the
        # result for the record and leave the request alone.
        session.commit()
        return "skipped"
    if failure is not None:
        service.set_request_status(
            session,
            tenant_id,
            request_id,
            statuses.NOT_LABELLED,
            actor,
            status_reason=failure.reason,
        )
        session.commit()
        logger.info(
            "request not labelled request=%s reason=%s error=%s",
            request_id,
            failure.reason,
            failure.error_type,
        )
        events.publish(
            events.RequestNotLabelled(
                tenant_id=tenant_id, request_id=request_id, reason=failure.reason
            )
        )
        return "not_labelled"

    assert result is not None
    _apply(session, request, result, type_source="ai")
    # US-32: rows read from the email's attached files go in now that the type is known.
    # They may turn `other` into New space.
    attachments.apply_scans(session, request)
    assert request.type is not None
    if request.status == statuses.NOT_LABELLED:
        service.set_request_status(
            session,
            tenant_id,
            request_id,
            statuses.NEW,
            actor,
            reason=statuses.REASON_LABEL_RETRIED,
        )
    audit.record(
        tenant_id=tenant_id,
        actor=actor,
        action="label",
        entity="request",
        entity_id=request_id,
        changes={"type": request.type, "ai_result_id": row.id},
    )
    session.commit()
    events.publish(
        events.RequestLabelled(
            tenant_id=tenant_id, request_id=request_id, ai_result_id=row.id, type=request.type
        )
    )
    return "labelled"


def retry_labelling(
    session: Session,
    tenant_id: uuid.UUID,
    request_id: uuid.UUID,
    *,
    actor: str,
    settings: Settings,
    transport: llm.Transport | None = None,
) -> RequestRead:
    """Staff retry from the stall guide (#38): only for a request in `not_labelled`."""
    request = _request(session, tenant_id, request_id)
    if request.status != statuses.NOT_LABELLED:
        session.rollback()
        raise BusinessRuleError("Only a request that is not labelled can be retried.")
    label_request(
        session,
        tenant_id,
        request_id,
        settings=settings,
        trigger="retry",
        actor=actor,
        transport=transport,
    )
    return service.get_request(session, tenant_id, request_id)


def relabel_request(
    session: Session,
    tenant_id: uuid.UUID,
    request_id: uuid.UUID,
    *,
    to_type: str,
    reason: str | None = None,
    actor: str,
    settings: Settings,
    transport: llm.Transport | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> RequestRead:
    """Staff set the type; a reason is optional. The correction is logged with the old label,
    then the latest email is read again for the new type, and its files' rows go in again.
    What earlier emails and files gave stays (`_reextract`). A failing AI
    call keeps the new label and the details found before; only the missing fields follow the
    new type then."""
    if to_type not in analysis.REQUEST_TYPES:
        raise BusinessRuleError(f"Unknown request type: {to_type}")
    reason = (reason or "").strip() or None
    request = _request(session, tenant_id, request_id, lock=True)
    if request.type == to_type:
        session.rollback()
        raise BusinessRuleError("The request already has this type.")

    latest_ok = session.scalar(
        select(RequestAiResult.id)
        .where(
            RequestAiResult.tenant_id == tenant_id,
            RequestAiResult.request_id == request_id,
            RequestAiResult.status == "ok",
        )
        .order_by(RequestAiResult.created_at.desc())
        .limit(1)
    )
    correction = LabelCorrection(
        tenant_id=tenant_id,
        request_id=request_id,
        ai_result_id=latest_ok,
        from_type=request.type,
        from_source=request.type_source,
        to_type=to_type,
        reason=reason,
        created_by=actor,
        created_at=datetime.now(UTC),
    )
    session.add(correction)
    from_type = request.type
    request.type = to_type
    request.type_source = "staff"
    service.record_staff_action(request)
    if request.extracted:
        request.extracted = analysis.for_type(
            Extracted.model_validate(request.extracted), to_type
        ).model_dump(mode="json")
    if request.status == statuses.NOT_LABELLED:
        service.set_request_status(
            session,
            tenant_id,
            request_id,
            statuses.NEW,
            actor,
            reason=statuses.REASON_STAFF_LABELLED,
        )
    session.flush()
    audit.record(
        tenant_id=tenant_id,
        actor=actor,
        action="relabel",
        entity="request",
        entity_id=request_id,
        changes={"from_type": from_type, "to_type": to_type, "correction_id": correction.id},
    )
    session.commit()
    events.publish(
        events.RequestRelabelled(
            tenant_id=tenant_id,
            request_id=request_id,
            correction_id=correction.id,
            from_type=from_type,
            to_type=to_type,
        )
    )
    _reextract(session, tenant_id, request_id, to_type, settings, transport, sleep)
    return service.get_request(session, tenant_id, request_id)


def reread_reply(
    session: Session,
    tenant_id: uuid.UUID,
    request_id: uuid.UUID,
    message_id: uuid.UUID,
    *,
    settings: Settings,
    transport: llm.Transport | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> str:
    """A customer replied on a labelled request: read the latest email again for its type,
    so the language, summary and details follow it (US-04: a thread that switches language
    uses the language of the latest customer email). The type and status stay as they are.
    Returns `updated`, `failed` or `skipped`. Commits.
    """
    request = _request(session, tenant_id, request_id)
    message, prior = _input_messages(session, tenant_id, request_id)
    if request.type is None or message is None or message.id != message_id:
        # Not labelled yet (labelling reads it then), or not the latest customer text.
        session.rollback()
        return "skipped"
    request_type = request.type
    try:
        result = _analyze(
            session, request, message, prior, settings, request_type, transport, sleep
        )
        failure = None
    except llm.LlmError as exc:
        result, failure = None, exc
    request = _request(session, tenant_id, request_id, lock=True)
    row = _store_result(session, request, message, "reply", result, failure)
    if result is None or request.type != request_type:
        session.commit()
        return "failed" if result is None else "skipped"
    from_language = request.language
    before = dict(request.extracted or {})
    previous = Extracted.model_validate(request.extracted) if request.extracted else None
    _apply(session, request, result, type_source="keep")
    if previous is not None:
        # US-06: the reply fills details; what earlier emails gave stays unless the reply
        # gives it again.
        request.extracted = analysis.merge(
            previous, result.extracted, request_type, _today(message)
        ).model_dump(mode="json")
        _fill_owners(session, request)
        # US-32: the email's own files win over what the AI read in the thread.
        attachments.apply_again(session, request, message.id)
    after = request.extracted or {}
    # US-16: which details the reply changed, worked out by code for the staff email.
    changed = tuple(f for f in analysis.FIELDS if before.get(f) != after.get(f))
    audit.record(
        tenant_id=tenant_id,
        actor=SYSTEM_ACTOR,
        action="reread",
        entity="request",
        entity_id=request_id,
        changes={
            "message_id": message_id,
            "from_language": from_language,
            "language": request.language,
            "missing_fields": (request.extracted or {}).get("missing_fields", []),
        },
    )
    session.commit()
    events.publish(
        events.RequestDetailsUpdated(
            tenant_id=tenant_id,
            request_id=request_id,
            ai_result_id=row.id,
            source="reply",
            message_id=message_id,
            changed=changed,
        )
    )
    return "updated"


def _reextract(
    session: Session,
    tenant_id: uuid.UUID,
    request_id: uuid.UUID,
    to_type: str,
    settings: Settings,
    transport: llm.Transport | None,
    sleep: Callable[[float], None],
) -> None:
    message, prior = _input_messages(session, tenant_id, request_id)
    if message is None:
        session.rollback()
        return
    request = _request(session, tenant_id, request_id)
    try:
        result = _analyze(session, request, message, prior, settings, to_type, transport, sleep)
        failure = None
    except llm.LlmError as exc:
        result, failure = None, exc
    request = _request(session, tenant_id, request_id, lock=True)
    row = _store_result(session, request, message, "relabel", result, failure)
    # Only if no other relabel happened meanwhile.
    updated = result is not None and request.type == to_type
    if updated:
        # The AI reads the latest email's text only: details from earlier emails and from
        # attached files stay, as after a customer reply.
        previous = Extracted.model_validate(request.extracted) if request.extracted else None
        _apply(session, request, result, type_source="staff")
        if previous is not None:
            request.extracted = analysis.merge(
                previous, result.extracted, to_type, _today(message), same_email=True
            ).model_dump(mode="json")
            _fill_owners(session, request)
        attachments.apply_again(session, request, message.id)
    session.commit()
    if updated:
        events.publish(
            events.RequestDetailsUpdated(
                tenant_id=tenant_id, request_id=request_id, ai_result_id=row.id, source="relabel"
            )
        )


# Test set export


def export_label_corrections(session: Session, tenant_id: uuid.UUID) -> list[dict]:
    """Candidate AI test set cases from staff relabels, one per request (its latest
    correction), in the `tests/ai/cases.jsonl` format with `source = staff_correction`.

    The text is the customer's own: each case must be masked and reviewed by a second
    person before it is added to the repository (PDPL, #41 Masking).
    """
    corrections = session.scalars(
        select(LabelCorrection)
        .where(LabelCorrection.tenant_id == tenant_id)
        .order_by(LabelCorrection.created_at, LabelCorrection.id)
    ).all()
    latest = {c.request_id: c for c in corrections}
    cases = []
    for request_id, correction in latest.items():
        request = _request(session, tenant_id, request_id)
        message, prior = _input_messages(session, tenant_id, request_id)
        if message is None:
            continue
        extracted = Extracted.model_validate(request.extracted) if request.extracted else None
        language = request.language if request.language in ("vi", "en", "other") else "other"
        case = {
            "id": f"staff-correction-{request.request_number}",
            "source": "staff_correction",
            "language": language,
            "tags": ["staff_correction"],
            "received_at": service._utc(message.received_at).isoformat().replace("+00:00", "Z"),
            "subject": message.subject or "",
            "body": message.body_text,
            "expected": _expected(correction.to_type, language, extracted),
            "notes": (
                f"Staff relabel from {correction.from_type or 'none'} to {correction.to_type}: "
                f"{correction.reason or 'no reason given'}. "
                "Details are the AI's after the code checks; check them."
            ),
            "review": "Mask names, addresses, phone numbers, plates, card codes and notice "
            "numbers, and have a second person check the case, before adding it.",
        }
        if prior:
            case["thread"] = [{"direction": p.direction, "text": p.text} for p in prior]
        cases.append(case)
    return cases


def _expected(to_type: str, language: str, extracted: Extracted | None) -> dict:
    x = extracted
    start = x.start_date if x else None
    end = x.end_date if x else None
    return {
        "type": to_type,
        "vehicle_type": x.vehicle_type if x else None,
        "vehicle_owner": x.vehicle_owner if x else None,
        "vehicle_model": x.vehicle_model if x else None,
        # A bicycle's reference is made by code, never read from the email.
        "plate": x.plate.normalized if x and x.plate and not x.bicycle else None,
        "start_date": start.value.isoformat() if start and start.value else None,
        "end_date": end.value.isoformat() if end and end.value else None,
        "date_ambiguous": bool((start and start.ambiguous) or (end and end.ambiguous)),
        "notice_number": x.notice_number if x else None,
        "language": language,
        "missing_fields": list(x.missing_fields) if x else [],
    }


# Event wiring


def register(
    engine: Engine, settings: Settings, *, transport: llm.Transport | None = None
) -> Callable[[], None]:
    """Label every new request after ingest, and read customer replies again. Returns a
    function that unsubscribes.

    In process until the job queue (#21); then the same call runs as a job, and the queue's
    retry covers a failed call. Until then `llm.py` retries the call itself (3 attempts).
    """

    def on_created(event: events.Event) -> None:
        # `SenderMatched` (US-02): a request that waited for its sender continues here.
        assert isinstance(event, events.RequestCreated | events.SenderMatched)
        if event.status != statuses.NEW:
            return
        with Session(engine) as session:
            set_tenant(session, event.tenant_id)
            label_request(
                session, event.tenant_id, event.request_id, settings=settings, transport=transport
            )

    def on_message_added(event: events.Event) -> None:
        assert isinstance(event, events.RequestMessageAdded)
        if event.direction != "in":
            return
        with Session(engine) as session:
            set_tenant(session, event.tenant_id)
            reread_reply(
                session,
                event.tenant_id,
                event.request_id,
                event.message_id,
                settings=settings,
                transport=transport,
            )

    events.subscribe(events.RequestCreated, on_created)
    events.subscribe(events.SenderMatched, on_created)
    events.subscribe(events.RequestMessageAdded, on_message_added)

    def unsubscribe() -> None:
        events.unsubscribe(events.RequestCreated, on_created)
        events.unsubscribe(events.SenderMatched, on_created)
        events.unsubscribe(events.RequestMessageAdded, on_message_added)

    return unsubscribe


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


def _may_label(request: Request, trigger: str) -> bool:
    if trigger == "retry":
        return request.status == statuses.NOT_LABELLED
    return request.status in _LABELLABLE and request.type is None


def _input_messages(
    session: Session, tenant_id: uuid.UUID, request_id: uuid.UUID
) -> tuple[RequestMessage | None, list[llm.PriorMessage]]:
    """The latest customer message with text, and the earlier messages with text."""
    messages = session.scalars(
        select(RequestMessage)
        .where(RequestMessage.tenant_id == tenant_id, RequestMessage.request_id == request_id)
        .order_by(RequestMessage.received_at, RequestMessage.created_at)
    ).all()
    latest_index = next(
        (i for i in range(len(messages) - 1, -1, -1) if _customer_text(messages[i])), None
    )
    if latest_index is None:
        return None, []
    prior = [
        llm.PriorMessage(m.direction, m.body_text)  # type: ignore[arg-type]
        for m in messages[:latest_index]
        if m.has_text
    ]
    return messages[latest_index], prior


def _customer_text(message: RequestMessage) -> bool:
    return message.direction == "in" and message.has_text


def _today(message: RequestMessage) -> date:
    return service._utc(message.received_at).astimezone(ICT).date()


def _analyze(
    session: Session,
    request: Request,
    message: RequestMessage,
    prior: list[llm.PriorMessage],
    settings: Settings,
    fixed_type: str | None,
    transport: llm.Transport | None,
    sleep: Callable[[float], None],
) -> RequestAnalysis:
    return llm.analyze_request(
        session,
        llm.LlmContext(tenant_id=request.tenant_id, request_id=request.id, message_id=message.id),
        subject=message.subject,
        body=message.body_text,
        thread_context=prior,
        today=_today(message),
        settings=settings,
        fixed_type=fixed_type,  # type: ignore[arg-type]
        transport=transport,
        sleep=sleep,
    )


def _store_result(
    session: Session,
    request: Request,
    message: RequestMessage,
    trigger: str,
    result: RequestAnalysis | None,
    failure: llm.LlmError | None,
) -> RequestAiResult:
    row = RequestAiResult(
        tenant_id=request.tenant_id,
        request_id=request.id,
        message_id=message.id,
        task=llm.ANALYZE_TASK,
        trigger=trigger,
        prompt_version=llm.ANALYZE_PROMPT_VERSION,
        created_by=SYSTEM_ACTOR,
        created_at=datetime.now(UTC),
    )
    if result is not None:
        row.status = "ok"
        row.model = result.model
        row.type = result.type
        row.output = result.raw
        row.extracted = result.extracted.model_dump(mode="json")
    else:
        assert failure is not None
        row.status = "invalid" if isinstance(failure, llm.LlmInvalidOutput) else "error"
        row.reason = failure.reason
        row.error_type = failure.error_type
    session.add(row)
    session.flush()
    return row


def _apply(
    session: Session, request: Request, result: RequestAnalysis, *, type_source: str
) -> None:
    if type_source == "ai":
        request.type = result.type
        request.type_source = "ai"
    request.language = result.language
    request.summary = result.summary
    request.summary_en = result.summary_en
    request.extracted = result.extracted.model_dump(mode="json")
    _fill_owners(session, request)


def _fill_owners(session: Session, request: Request) -> None:
    """A named owner who is a member of the company: their email from Directory, so the
    draft does not ask for it (`owners.fill_from_directory`). Bicycles get their reference."""
    if not request.extracted:
        return
    filled = owners.fill_from_directory(
        session,
        request.tenant_id,
        request.company_id,
        Extracted.model_validate(request.extracted),
        request.type,
    )
    request.extracted = analysis.with_bicycle_references(
        filled, request.id, request.type
    ).model_dump(mode="json")
