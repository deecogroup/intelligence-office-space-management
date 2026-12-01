"""DC-41: send the AI's reply to the customer without waiting for staff.

An automatic draft (`drafting.draft_request` with trigger `auto` or `reply`) raises
`DraftWritten`; this module then sends it as a reply in the request's thread, through the
same path as a staff send (`replying.send_staff_reply`, actor `system`):

- a draft asking for details (US-06) moves the request to `needs_info`, waiting for the
  customer;
- a draft telling the customer that spaces are held for them (US-24 #70, `holds.py`) moves
  it to `space_held`, waiting for the customer's confirmation; it is sent only while the
  hold is still active;
- any other draft (acknowledge, with the free-space paragraph for New space) moves it to
  `needs_review`: the request stays with staff, and the reminder clock keeps running,
  until staff take the step that changes data (approve the allocation, the vehicle change,
  the fee check).

The AI still writes no data: code fills every value in the text (placeholders), the
instructions never let it promise, approve or refuse, and approving stays with staff. Drafts
staff ask for (draft again, switch language) are not sent; staff send them.

Every automatic reply ends with a fixed notice, written by code in the reply's language
(`templates.AI_NOTICE`), that the AI wrote and sent it and that staff confirm any change.

Sent at most once per draft (`key`), and only one automatic reply per customer email: a
draft whose email already has a sent reply is left for staff. A draft that did not go out
stays `current` in `ai_draft_ready` for staff to send; `run_once` tries it again for
`RETRY_WITHIN`. `AUTO_SEND_AI_REPLIES=false` turns all of this off.
"""

import logging
import threading
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from deeco.core.config import Settings
from deeco.core.exceptions import BusinessRuleError, NotFoundError
from deeco.core.tenancy import set_tenant
from deeco.modules.channels import events, replies, replying, service, statuses, templates
from deeco.modules.channels.adapters import ChannelAdapter
from deeco.modules.channels.models import OutboundMessage, ReplyDraft, Request, RequestMessage
from deeco.modules.channels.schemas import ChannelAccountRead
from deeco.modules.parking import service as parking

logger = logging.getLogger("deeco.channels.auto_reply")

SYSTEM_ACTOR = service.SYSTEM_ACTOR
# Draft triggers sent without staff; `staff` and `language_switch` drafts are staff's to send.
AUTOMATIC_TRIGGERS = ("auto", "reply")
RETRY_WITHIN = timedelta(days=2)
MAX_ATTEMPTS = 5
_ASKS = (*replies.ASK_INSTRUCTIONS, replies.ASK_VEHICLE_TYPE)

AdapterFor = Callable[[ChannelAccountRead], ChannelAdapter | None]


def key(draft_id: uuid.UUID) -> str:
    return f"ai-reply:{draft_id}"


def send_draft(
    session: Session,
    tenant_id: uuid.UUID,
    request_id: uuid.UUID,
    draft_id: uuid.UUID,
    adapter_for: AdapterFor,
) -> str | None:
    """Send an automatic draft to the customer. Returns `sent`, `failed`, or None when it
    is not one to send (no longer current, not automatic, the request moved on, a newer
    customer email, or that email already answered). Commits."""
    draft = _sendable(session, tenant_id, request_id, draft_id)
    if draft is None:
        session.rollback()
        return None
    outcome: replying.ReplyOutcome = (
        "waiting_for_reply"
        if draft.instruction in _ASKS
        else "space_held"
        if draft.instruction == replies.CONFIRM_HOLD
        else "needs_review"
    )
    body = templates.with_ai_notice(draft.body or "", draft.language)
    session.rollback()
    try:
        replying.send_staff_reply(
            session,
            tenant_id,
            request_id,
            body=body,
            outcome=outcome,
            idempotency_key=key(draft_id),
            actor=SYSTEM_ACTOR,
            adapter_for=adapter_for,
            draft_id=draft_id,
        )
    except (BusinessRuleError, NotFoundError) as exc:
        session.rollback()
        logger.warning(
            "ai reply not sent request=%s draft=%s error=%s",
            request_id,
            draft_id,
            type(exc).__name__,
        )
        return "failed"
    logger.info("ai reply sent request=%s draft=%s outcome=%s", request_id, draft_id, outcome)
    return "sent"


def register(engine: Engine, adapter_for: AdapterFor, settings: Settings) -> Callable[[], None]:
    """Send each automatic draft after `DraftWritten`. Returns a function that unsubscribes.
    Does nothing when `auto_send_ai_replies` is off."""
    if not settings.auto_send_ai_replies:
        return lambda: None

    def on_draft(event: events.Event) -> None:
        assert isinstance(event, events.DraftWritten)
        with Session(engine) as session:
            set_tenant(session, event.tenant_id)
            send_draft(session, event.tenant_id, event.request_id, event.draft_id, adapter_for)

    events.subscribe(events.DraftWritten, on_draft)
    return lambda: events.unsubscribe(events.DraftWritten, on_draft)


def run_once(engine: Engine, adapter_for: AdapterFor, *, now: datetime | None = None) -> int:
    """Try again the automatic replies that did not go out (recent drafts only). Returns
    how many were sent."""
    now = now or datetime.now(UTC)
    with Session(engine) as session:
        accounts = service.list_active_channel_accounts(session)
    sent = 0
    seen: set[uuid.UUID] = set()
    for account in accounts:
        if account.tenant_id in seen or adapter_for(account) is None:
            continue
        seen.add(account.tenant_id)
        with Session(engine) as session:
            set_tenant(session, account.tenant_id)
            for request_id, draft_id in _unsent(session, account.tenant_id, now):
                if send_draft(session, account.tenant_id, request_id, draft_id, adapter_for) == (
                    "sent"
                ):
                    sent += 1
    return sent


def run_worker(
    engine: Engine, adapter_for: AdapterFor, settings: Settings, *, stop: threading.Event
) -> None:
    """Retry every `reminder_check_interval_seconds` until `stop` is set."""
    while not stop.is_set():
        try:
            run_once(engine, adapter_for)
        except Exception as exc:
            logger.warning("ai reply retry pass failed error=%s", type(exc).__name__)
        stop.wait(settings.reminder_check_interval_seconds)


# Helpers


def _sendable(
    session: Session, tenant_id: uuid.UUID, request_id: uuid.UUID, draft_id: uuid.UUID
) -> ReplyDraft | None:
    draft = session.scalar(
        select(ReplyDraft).where(
            ReplyDraft.tenant_id == tenant_id,
            ReplyDraft.request_id == request_id,
            ReplyDraft.id == draft_id,
        )
    )
    if (
        draft is None
        or draft.status != "current"
        or draft.trigger not in AUTOMATIC_TRIGGERS
        or not (draft.body or "").strip()
    ):
        return None
    status = session.scalar(
        select(Request.status).where(Request.tenant_id == tenant_id, Request.id == request_id)
    )
    if status != statuses.AI_DRAFT_READY:
        return None
    latest = session.scalar(
        select(RequestMessage.id)
        .where(
            RequestMessage.tenant_id == tenant_id,
            RequestMessage.request_id == request_id,
            RequestMessage.direction == "in",
        )
        .order_by(RequestMessage.received_at.desc(), RequestMessage.created_at.desc())
        .limit(1)
    )
    if latest != draft.message_id:
        # A newer customer email came in: its own draft follows.
        return None
    answered = session.scalar(
        select(ReplyDraft.id)
        .where(
            ReplyDraft.tenant_id == tenant_id,
            ReplyDraft.request_id == request_id,
            ReplyDraft.message_id == draft.message_id,
            ReplyDraft.status == "sent",
        )
        .limit(1)
    )
    if answered is not None:
        # One automatic reply per customer email; a later draft for it is staff's.
        return None
    if draft.instruction == replies.CONFIRM_HOLD and not parking.get_request_holds(
        session, tenant_id, request_id
    ):
        # US-24: the hold ended before the email went out; it would promise spaces.
        return None
    return draft


def _unsent(
    session: Session, tenant_id: uuid.UUID, now: datetime
) -> list[tuple[uuid.UUID, uuid.UUID]]:
    """Current automatic drafts whose send was tried, did not go out, and is not given up."""
    rows = session.execute(
        select(ReplyDraft.request_id, ReplyDraft.id)
        .join(
            Request,
            (Request.tenant_id == ReplyDraft.tenant_id) & (Request.id == ReplyDraft.request_id),
        )
        .where(
            ReplyDraft.tenant_id == tenant_id,
            ReplyDraft.status == "current",
            ReplyDraft.trigger.in_(AUTOMATIC_TRIGGERS),
            ReplyDraft.created_at >= now - RETRY_WITHIN,
            Request.status == statuses.AI_DRAFT_READY,
        )
    ).all()
    if not rows:
        session.rollback()
        return []
    keys = {key(draft_id): (request_id, draft_id) for request_id, draft_id in rows}
    tried = session.execute(
        select(
            OutboundMessage.idempotency_key, OutboundMessage.status, OutboundMessage.attempts
        ).where(
            OutboundMessage.tenant_id == tenant_id,
            OutboundMessage.idempotency_key.in_(list(keys)),
        )
    ).all()
    session.rollback()
    return [
        keys[k] for k, status, attempts in tried if status != "sent" and attempts < MAX_ATTEMPTS
    ]
