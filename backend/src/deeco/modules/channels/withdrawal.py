"""US-31 (#91): close a request the customer no longer wants.

The AI reads each customer reply for a withdrawal (`Extracted.withdrawn`,
`analyze_request.v6`, v7 for a cancellation's reply); a `decline` answer to spaces held for
the request (US-24) counts too. Both are suggestions: drafting writes no reply for such a request
(`drafting.draft_request`), so it waits with staff, and `RequestRead.withdrawn` tells them.

Staff confirm with `close_withdrawn` (`POST /requests/{id}/withdraw`): code sends the fixed
email `templates.request_withdrawn` (thank you, the request is closed, write to the
mailbox to ask again) in the customer's language, then releases the held spaces
(`declined`), takes the request off the waitlist and closes it (`closed`, reason
`customer_withdrew`). One email per customer email answered (key
`withdrawn:<request>:<message>`), so a retry never sends twice; a request already closed
is refused.
"""

import uuid
from collections.abc import Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from deeco.core import audit
from deeco.core.exceptions import BusinessRuleError, ConflictError, NotFoundError
from deeco.modules.channels import (
    greeting,
    outbound,
    replying,
    request_waitlist,
    service,
    statuses,
    templates,
)
from deeco.modules.channels.adapters import ChannelAdapter
from deeco.modules.channels.models import Request, RequestMessage
from deeco.modules.channels.schemas import ChannelAccountRead, RequestRead
from deeco.modules.parking import service as parking
from deeco.modules.parking.schemas import ConfirmationDraft

HOLD_REASON = "The customer withdrew the request."


def withdrawn_key(request_id: uuid.UUID, message_id: uuid.UUID) -> str:
    return f"withdrawn:{request_id}:{message_id}"


def close_withdrawn(
    session: Session,
    tenant_id: uuid.UUID,
    request_id: uuid.UUID,
    *,
    actor: str,
    adapter_for: Callable[[ChannelAccountRead], ChannelAdapter | None],
) -> RequestRead:
    """Tell the customer the request is closed, then close it. The email goes first: a
    failed send changes nothing. Commits."""
    request = _request(session, tenant_id, request_id)
    if statuses.STATUS_GROUP[request.status] == statuses.GROUP_CLOSED:
        session.rollback()
        raise BusinessRuleError("This request is already closed.")
    latest = _latest_in(session, tenant_id, request_id)
    account = replying._account(session, latest.channel_account_id)
    adapter = adapter_for(account)
    if adapter is None:
        raise replying.MailboxNotConfigured(
            "Replies cannot be sent from this mailbox yet: its sign-in is not set up."
        )
    email = templates.request_withdrawn(
        service.reply_language(request.language), mailbox=account.external_id
    )
    message_id = latest.id
    session.rollback()  # the send path manages its own transactions

    result = outbound.send_reply(
        session,
        account,
        adapter,
        request_id=request_id,
        reply_to_message_id=message_id,
        body=email.body,
        idempotency_key=withdrawn_key(request_id, message_id),
        actor=actor,
    )
    if result.status == "sending":
        raise ConflictError("This email is already being sent. Wait a moment and reload.")
    if result.status != "sent":
        raise BusinessRuleError(
            "The email was not sent. Gmail did not accept it; try again."
            if result.status in ("failed", "rate_limited")
            else "It is not clear whether the email went out. Try again: it will not be sent twice."
        )
    _close(session, tenant_id, request_id, actor, result.outbound_id)
    return service.get_request(session, tenant_id, request_id)


def preview_withdrawn(
    session: Session, tenant_id: uuid.UUID, request_id: uuid.UUID
) -> ConfirmationDraft:
    """The closing email as `close_withdrawn` will send it: the customer's language, the
    request's subject, and the greeting with the sender's name. Nothing is saved."""
    request = _request(session, tenant_id, request_id)
    latest = _latest_in(session, tenant_id, request_id)
    account = replying._account(session, latest.channel_account_id)
    language = service.reply_language(request.language)
    email = templates.request_withdrawn(language, mailbox=account.external_id)
    return ConfirmationDraft(
        language=language,
        subject=latest.subject or "",
        body=greeting.for_request(session, tenant_id, request_id, email.body),
    )


def _latest_in(session: Session, tenant_id: uuid.UUID, request_id: uuid.UUID) -> RequestMessage:
    """The customer email the closing email answers: the request's latest inbound one."""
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
    return latest


def _close(
    session: Session,
    tenant_id: uuid.UUID,
    request_id: uuid.UUID,
    actor: str,
    outbound_id: uuid.UUID | None,
) -> None:
    request = _request(session, tenant_id, request_id, lock=True)
    if statuses.STATUS_GROUP[request.status] == statuses.GROUP_CLOSED:
        # Closed meanwhile (a second click): the email went out once.
        session.rollback()
        return
    released = parking.release_request_holds(
        session, tenant_id, request_id, HOLD_REASON, actor, status="declined"
    )
    left = request_waitlist.leave_all(
        session, tenant_id, request_id, request_waitlist.CUSTOMER_WITHDREW_REASON, actor
    )
    service.record_staff_action(request)
    service.set_request_status(
        session,
        tenant_id,
        request_id,
        statuses.CLOSED,
        actor,
        reason=statuses.REASON_CUSTOMER_WITHDREW,
        status_reason=statuses.REASON_CUSTOMER_WITHDREW,
    )
    audit.record(
        tenant_id=tenant_id,
        actor=actor,
        action="close_withdrawn",
        entity="request",
        entity_id=request_id,
        changes={
            "outbound_id": outbound_id,
            "released_spaces": released,
            "left_waitlist": left,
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
