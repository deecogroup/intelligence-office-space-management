"""Staff reply from the app, and close requests handled outside it (US-17 #58).

`send_staff_reply` sends the text staff wrote or edited, always to the customer who wrote the
latest email, in the same thread and from the account it came in on (`outbound.send_reply`:
one email per idempotency key, so a double click sends once). After a successful send the
request moves to the status staff chose:

- `waiting_for_reply` (the default): the reply expects an answer;
- `sent`: the reply is final;
- a reply started from a draft that asks for missing details (US-06) waits in `needs_info`
  instead of `waiting_for_reply`, so the customer's answer fills the details.

The draft it started from is marked `sent`; the message keeps the text actually sent, and
`outbound_messages.reply_draft_id` links the two for the history. A failed send changes
nothing on the request. A reply to an unknown sender (US-02) is allowed: staff decide.

`handle_manually` closes a request dealt with outside the app; the note is required.
`close_approved` (DC-41, one reply) closes a request staff approved without any email: the
customer was told by the first reply.
Staff actions call these; an automatic AI draft is sent through `send_staff_reply` too
(`auto_reply.py`, DC-41, actor `system`).
"""

import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from deeco.core import audit
from deeco.core.exceptions import BusinessRuleError, ConflictError, NotFoundError
from deeco.modules.channels import outbound, replies, service, statuses
from deeco.modules.channels.adapters import ChannelAdapter
from deeco.modules.channels.models import ChannelAccount, ReplyDraft, Request, RequestMessage
from deeco.modules.channels.schemas import ChannelAccountRead, RequestRead
from deeco.modules.parking import service as parking

# `needs_review`: approval only, while vehicles of the same request still wait for staff.
# `space_held` (US-24): the automatic reply told the customer spaces are held for them.
ReplyOutcome = Literal["waiting_for_reply", "sent", "needs_review", "space_held"]
MAX_NOTE = 1000

# Drafts whose reply asks the customer for details (US-06).
_ASKS = (*replies.ASK_INSTRUCTIONS, replies.ASK_VEHICLE_TYPE)


class MailboxNotConfigured(BusinessRuleError):
    """No client can send through this request's mailbox (for example Gmail is not set up)."""


def send_staff_reply(
    session: Session,
    tenant_id: uuid.UUID,
    request_id: uuid.UUID,
    *,
    body: str,
    outcome: ReplyOutcome,
    idempotency_key: str,
    actor: str,
    adapter_for: Callable[[ChannelAccountRead], ChannelAdapter | None],
    draft_id: uuid.UUID | None = None,
) -> RequestRead:
    """Send staff's reply and move the request on. Commits. The same `idempotency_key`
    again returns the request as it is, without a second email."""
    if outcome not in ("waiting_for_reply", "sent", "needs_review", "space_held"):
        raise BusinessRuleError("Choose whether the reply expects an answer.")
    if not body.strip():
        raise BusinessRuleError("The reply is empty.")
    request = _request(session, tenant_id, request_id)
    latest = session.scalar(
        select(RequestMessage)
        .where(
            RequestMessage.tenant_id == tenant_id,
            RequestMessage.request_id == request_id,
            RequestMessage.direction == "in",
        )
        .order_by(RequestMessage.received_at.desc(), RequestMessage.created_at.desc())
        .limit(1)
    )
    if latest is None:
        raise BusinessRuleError("There is no customer email to reply to.")
    draft = _draft(session, request, draft_id) if draft_id else None
    account = _account(session, latest.channel_account_id)
    adapter = adapter_for(account)
    if adapter is None:
        raise MailboxNotConfigured(
            "Replies cannot be sent from this mailbox yet: its sign-in is not set up."
        )
    session.rollback()  # the send path manages its own transactions

    result = outbound.send_reply(
        session,
        account,
        adapter,
        request_id=request_id,
        reply_to_message_id=latest.id,
        body=body,
        idempotency_key=idempotency_key,
        actor=actor,
        reply_draft_id=draft.id if draft else None,
    )
    if result.status == "sending":
        raise ConflictError("This reply is already being sent. Wait a moment and reload.")
    if result.status != "sent":
        raise BusinessRuleError(
            "The reply was not sent. Gmail did not accept it; try again."
            if result.status in ("failed", "rate_limited")
            else "It is not clear whether the reply went out. Try again: it will not be sent twice."
        )
    if result.sent_now:
        _after_send(session, tenant_id, request_id, draft, outcome, result, body, actor)
    return service.get_request(session, tenant_id, request_id)


def handle_manually(
    session: Session, tenant_id: uuid.UUID, request_id: uuid.UUID, *, note: str, actor: str
) -> RequestRead:
    """Close a request dealt with outside the app (phone, in person). Spaces still held
    for it (US-24), confirmed or not, are released in the same transaction: they go to the
    waitlist or are free again. Commits."""
    close_manually(session, tenant_id, request_id, note=note, actor=actor)
    session.commit()
    return service.get_request(session, tenant_id, request_id)


def close_manually(
    session: Session,
    tenant_id: uuid.UUID,
    request_id: uuid.UUID,
    *,
    note: str,
    actor: str,
    action: str = "handle_manually",
    status_reason: str | None = None,
) -> None:
    """`handle_manually` without the commit, for a caller that closes the request as part
    of its own change (blocking the sender, DC-82). `action` names the audit entry;
    `status_reason` says why it closed (`sender_blocked`), so it can be found again."""
    note = note.strip()
    if not note:
        raise BusinessRuleError("Write a short note on how it was handled.")
    if len(note) > MAX_NOTE:
        raise BusinessRuleError(f"Keep the note under {MAX_NOTE} characters.")
    request = _request(session, tenant_id, request_id, lock=True)
    if statuses.STATUS_GROUP[request.status] == statuses.GROUP_CLOSED:
        session.rollback()
        raise BusinessRuleError("This request is already closed.")
    request.handled_note = note
    service.record_staff_action(request)
    service.set_request_status(
        session,
        tenant_id,
        request_id,
        statuses.HANDLED_MANUALLY,
        actor,
        reason=statuses.REASON_HANDLED_MANUALLY,
        status_reason=status_reason,
    )
    released = parking.release_request_holds(
        session, tenant_id, request_id, "Request closed by staff.", actor
    )
    audit.record(
        tenant_id=tenant_id,
        actor=actor,
        action=action,
        entity="request",
        entity_id=request_id,
        changes={"note_length": len(note), "released_spaces": released},
    )


def close_approved(
    session: Session,
    tenant_id: uuid.UUID,
    request_id: uuid.UUID,
    *,
    done: bool,
    actor: str,
) -> RequestRead:
    """DC-41 (one reply): staff approved the change, and nothing is sent to the customer.
    `done`: every vehicle is approved, so the request closes (`closed`, reason `approved`);
    otherwise it stays with staff (`needs_review`) for the rest. A request closed already
    is left as it is. Commits."""
    request = _request(session, tenant_id, request_id, lock=True)
    to_status = statuses.CLOSED if done else statuses.NEEDS_REVIEW
    if request.status != to_status and statuses.STATUS_GROUP.get(request.status) != (
        statuses.GROUP_CLOSED
    ):
        service.set_request_status(
            session,
            tenant_id,
            request.id,
            to_status,
            actor,
            reason=statuses.REASON_APPROVED,
            status_reason=statuses.REASON_APPROVED if done else None,
        )
        audit.record(
            tenant_id=tenant_id,
            actor=actor,
            action="close_approved" if done else "approve_part",
            entity="request",
            entity_id=request.id,
            changes={"status": to_status},
        )
    session.commit()
    return service.get_request(session, tenant_id, request_id)


def _after_send(
    session: Session,
    tenant_id: uuid.UUID,
    request_id: uuid.UUID,
    draft: ReplyDraft | None,
    outcome: ReplyOutcome,
    result: outbound.SendResult,
    body: str,
    actor: str,
) -> None:
    request = _request(session, tenant_id, request_id, lock=True)
    asks = False
    if draft is not None:
        current = session.get(ReplyDraft, draft.id)
        asks = bool(current and current.instruction in _ASKS)
        if current is not None and current.status == "current":
            current.status = "sent"
            current.replaced_at = datetime.now(UTC)
    if outcome == "sent":
        to_status = statuses.SENT
    elif outcome == "needs_review":
        to_status = statuses.NEEDS_REVIEW
    elif outcome == "space_held":
        to_status = statuses.SPACE_HELD
    elif asks:
        to_status = statuses.NEEDS_INFO
    else:
        to_status = statuses.WAITING_FOR_REPLY
    service.set_request_status(
        session,
        tenant_id,
        request.id,
        to_status,
        actor,
        reason=statuses.REASON_DETAILS_REQUESTED
        if to_status == statuses.NEEDS_INFO
        else statuses.REASON_SPACE_HELD
        if to_status == statuses.SPACE_HELD
        else statuses.REASON_REPLY_SENT,
    )
    audit.record(
        tenant_id=tenant_id,
        actor=actor,
        action="send_reply",
        entity="request",
        entity_id=request.id,
        changes={
            "outbound_id": result.outbound_id,
            "message_id": result.message_id,
            "draft_id": draft.id if draft else None,
            "edited": bool(draft and (draft.body or "").strip() != body.strip()),
            "status": to_status,
        },
    )
    session.commit()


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


def _draft(session: Session, request: Request, draft_id: uuid.UUID) -> ReplyDraft:
    draft = session.scalar(
        select(ReplyDraft).where(
            ReplyDraft.tenant_id == request.tenant_id,
            ReplyDraft.request_id == request.id,
            ReplyDraft.id == draft_id,
        )
    )
    if draft is None:
        raise NotFoundError("Draft not found.")
    if draft.status not in ("current", "sent"):
        # `sent`: the same send again (idempotent); anything else is an older draft.
        raise ConflictError("A newer draft was written meanwhile. Reload before sending.")
    return draft


def _account(session: Session, account_id: uuid.UUID) -> ChannelAccountRead:
    account = session.get(ChannelAccount, account_id)
    if account is None or account.status != "active":
        raise BusinessRuleError("The mailbox this request came in on is not active.")
    return ChannelAccountRead.model_validate(account)
