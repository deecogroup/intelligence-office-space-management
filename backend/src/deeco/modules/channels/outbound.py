"""Idempotent sending (#41): one email per idempotency key, whatever happens.

A double click, a retry or a worker restart delivers one email:

1. The key is claimed in `outbound_messages` (status `sending`) and committed before the
   provider is called, so a second call with the same key never sends while the first one
   is in flight.
2. After the provider answers, the row becomes `sent` and a reply is stored in
   `request_messages` as `out`, with the provider's message id. When the poller later sees
   the same message, the dedupe key discards it.
3. A refused send becomes `failed` and may be sent again. A lost answer (for example a
   timeout after the request left) becomes `unknown`: the retry first looks in sent mail
   for a message carrying the key, and only sends when there is none.

The caller owns what a send means for the request (US-17 sets `waiting_for_reply` or
`sent`); this module only sends and records. Logs hold ids and short codes, never
addresses or text (PDPL).
"""

import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from deeco.core import audit
from deeco.core.exceptions import BusinessRuleError, NotFoundError
from deeco.modules.channels import greeting
from deeco.modules.channels.adapters import (
    ChannelAdapter,
    SendError,
    SendOutcomeUnknown,
    SendRateLimited,
)
from deeco.modules.channels.adapters.gmail import message_ids
from deeco.modules.channels.models import OutboundMessage, Request, RequestMessage
from deeco.modules.channels.schemas import (
    ChannelAccountRead,
    EmailAttachment,
    OutgoingNew,
    OutgoingReply,
    SentMessage,
)
from deeco.modules.channels.service import EXTERNAL_REF_KEY, record_staff_action

logger = logging.getLogger("deeco.channels.outbound")

# A `sending` row older than this is treated as `unknown`: the process stopped while the
# provider call was in flight. Longer than the provider timeout.
STALE_SENDING = timedelta(minutes=2)
# How far before the last attempt `find_sent` looks, for clock differences.
_FIND_MARGIN = timedelta(minutes=1)

SendStatus = Literal["sent", "sending", "failed", "rate_limited", "unknown"]


@dataclass(frozen=True)
class SendResult:
    outbound_id: uuid.UUID
    status: SendStatus
    # The `request_messages` row of a sent reply (none for a new message without request).
    message_id: uuid.UUID | None = None
    external_message_id: str | None = None
    # True when this call delivered (or found) the message; false for a repeat call.
    sent_now: bool = False


def send_reply(
    session: Session,
    account: ChannelAccountRead,
    adapter: ChannelAdapter,
    *,
    request_id: uuid.UUID,
    reply_to_message_id: uuid.UUID,
    body: str,
    idempotency_key: str,
    actor: str,
    reply_draft_id: uuid.UUID | None = None,
) -> SendResult:
    """Reply to one customer message, in its thread, to its sender only (US-17). Commits.
    `reply_draft_id` is the AI draft the text started from, if any."""
    if not body.strip():
        raise BusinessRuleError("The reply is empty.")
    original = session.scalar(
        select(RequestMessage).where(
            RequestMessage.tenant_id == account.tenant_id,
            RequestMessage.request_id == request_id,
            RequestMessage.id == reply_to_message_id,
        )
    )
    if original is None:
        raise NotFoundError("Message not found.")
    if original.direction != "in":
        raise BusinessRuleError("Only a customer message can be answered.")
    if original.channel_account_id != account.id:
        raise BusinessRuleError("A reply goes out through the account the message came in.")
    in_reply_to, references = _thread_refs(original.channel_data or {})
    reply = OutgoingReply(
        to=original.sender_external_id,
        subject=original.subject or "",
        # "Dear Customer," becomes the member's name and company (fixed templates too).
        body=greeting.for_request(session, account.tenant_id, request_id, body),
        thread_id=original.external_thread_id,
        in_reply_to=in_reply_to,
        references=references,
        idempotency_key=idempotency_key,
    )
    return _deliver(
        session,
        account,
        adapter,
        kind="reply",
        request_id=request_id,
        idempotency_key=idempotency_key,
        actor=actor,
        reply_draft_id=reply_draft_id,
        send=lambda: adapter.send_reply(account, reply),
        # The thread keeps what was sent: the personal greeting, not "Dear Customer,".
        stored=lambda sent: _StoredReply(original.subject, reply.body, sent),
    )


def send_new(
    session: Session,
    account: ChannelAccountRead,
    adapter: ChannelAdapter,
    *,
    to: list[str],
    subject: str,
    body: str,
    idempotency_key: str,
    actor: str,
    request_id: uuid.UUID | None = None,
    attachments: list[EmailAttachment] | None = None,
) -> SendResult:
    """A new message: staff notices (US-16) and monthly notices (US-20). The adapter marks
    it as our own notice, so the poller never turns it into a request. Commits.

    `attachments` are files sent with the email (US-20: the company's monthly vehicle list
    as a PDF). They are not persisted; a resend rebuilds them from the current data."""
    if not to:
        raise BusinessRuleError("Give at least one recipient.")
    message = OutgoingNew(
        to=to,
        subject=subject,
        body=body,
        idempotency_key=idempotency_key,
        attachments=attachments or [],
    )
    return _deliver(
        session,
        account,
        adapter,
        kind="new",
        request_id=request_id,
        idempotency_key=idempotency_key,
        actor=actor,
        send=lambda: adapter.send_new(account, message),
        stored=None,
    )


@dataclass(frozen=True)
class _StoredReply:
    subject: str | None
    body: str
    sent: SentMessage


def _deliver(
    session: Session,
    account: ChannelAccountRead,
    adapter: ChannelAdapter,
    *,
    kind: str,
    request_id: uuid.UUID | None,
    idempotency_key: str,
    actor: str,
    send: Callable[[], SentMessage],
    stored: Callable[[SentMessage], _StoredReply] | None,
    reply_draft_id: uuid.UUID | None = None,
) -> SendResult:
    tenant_id = account.tenant_id
    now = datetime.now(UTC)
    row, claimed = _claim(
        session, account, kind, request_id, idempotency_key, actor, now, reply_draft_id
    )
    if row.kind != kind or row.request_id != request_id:
        session.rollback()
        raise BusinessRuleError("This idempotency key was used for another message.")

    if not claimed:
        # The key exists; the row is locked until this transaction ends.
        if row.status == "sent":
            session.rollback()
            return _result(session, row)
        if row.status == "sending" and _utc(row.last_attempt_at) > now - STALE_SENDING:
            # Another call is sending this message right now.
            session.rollback()
            return SendResult(outbound_id=row.id, status="sending")
        if row.status in ("unknown", "sending"):
            # The last attempt may have gone out: look before sending again.
            since = _utc(row.last_attempt_at) - _FIND_MARGIN
            found = adapter.find_sent(account, idempotency_key, since)
            if found is not None:
                return _record_sent(session, account, row, found, stored, actor)
        row.status = "sending"
        row.attempts += 1
        row.last_attempt_at = now
        row.last_error = None
        session.commit()

    try:
        sent = send()
    except SendRateLimited as exc:
        return _record_failure(session, row, "failed", exc.code, result="rate_limited")
    except SendError as exc:
        return _record_failure(session, row, "failed", exc.code)
    except SendOutcomeUnknown as exc:
        return _record_failure(session, row, "unknown", exc.code)
    except Exception as exc:
        # We cannot tell whether it went out; the retry looks first.
        _record_failure(session, row, "unknown", type(exc).__name__)
        raise
    logger.info("sent outbound=%s tenant=%s kind=%s", row.id, tenant_id, kind)
    return _record_sent(session, account, row, sent, stored, actor)


def _claim(
    session: Session,
    account: ChannelAccountRead,
    kind: str,
    request_id: uuid.UUID | None,
    idempotency_key: str,
    actor: str,
    now: datetime,
    reply_draft_id: uuid.UUID | None = None,
) -> tuple[OutboundMessage, bool]:
    """The row for this key, and whether this call created it. A new row is committed as
    an attempt in flight (`sending`, one attempt) before the provider is called, so a call
    that loses the race on the unique key sees `sending` and never sends. An existing row
    comes back locked."""
    row = _locked(session, account.tenant_id, idempotency_key)
    if row is not None:
        return row, False
    row = OutboundMessage(
        tenant_id=account.tenant_id,
        request_id=request_id,
        channel_account_id=account.id,
        kind=kind,
        idempotency_key=idempotency_key,
        status="sending",
        attempts=1,
        last_attempt_at=now,
        created_by=actor,
        reply_draft_id=reply_draft_id,
    )
    session.add(row)
    try:
        session.commit()
    except IntegrityError:
        # The same key was claimed at the same moment by another call.
        session.rollback()
        existing = _locked(session, account.tenant_id, idempotency_key)
        assert existing is not None
        return existing, False
    return row, True


def _locked(session: Session, tenant_id: uuid.UUID, key: str) -> OutboundMessage | None:
    return session.scalar(
        select(OutboundMessage)
        .where(OutboundMessage.tenant_id == tenant_id, OutboundMessage.idempotency_key == key)
        .with_for_update()
    )


def _record_sent(
    session: Session,
    account: ChannelAccountRead,
    row: OutboundMessage,
    sent: SentMessage,
    stored: Callable[[SentMessage], _StoredReply] | None,
    actor: str,
) -> SendResult:
    row = _locked(session, row.tenant_id, row.idempotency_key) or row
    row.status = "sent"
    row.last_error = None
    row.external_message_id = sent.external_message_id
    row.external_thread_id = sent.external_thread_id
    row.sent_at = sent.sent_at
    message_id = None
    if stored is not None and row.request_id is not None:
        message_id = _store_reply(session, account, row, stored(sent), actor)
    audit.record(
        tenant_id=row.tenant_id,
        actor=actor,
        action="send",
        entity="outbound_message",
        entity_id=row.id,
        changes={"kind": row.kind, "request_id": row.request_id, "attempts": row.attempts},
    )
    session.commit()
    return SendResult(
        outbound_id=row.id,
        status="sent",
        message_id=message_id,
        external_message_id=sent.external_message_id,
        sent_now=True,
    )


def _store_reply(
    session: Session,
    account: ChannelAccountRead,
    row: OutboundMessage,
    reply: _StoredReply,
    actor: str,
) -> uuid.UUID:
    """The sent reply in the request's thread, as `out`. If the poller stored it first
    (same provider id), that row gets the sender and the outbound link instead."""
    sent = reply.sent
    existing = session.scalar(
        select(RequestMessage).where(
            RequestMessage.tenant_id == row.tenant_id,
            RequestMessage.channel_account_id == row.channel_account_id,
            RequestMessage.external_message_id == sent.external_message_id,
        )
    )
    if existing is not None:
        existing.sent_by = actor
        existing.outbound_message_id = row.id
        return existing.id
    request = session.scalar(
        select(Request).where(Request.tenant_id == row.tenant_id, Request.id == row.request_id)
    )
    assert request is not None
    message = RequestMessage(
        tenant_id=row.tenant_id,
        request_id=row.request_id,
        channel=account.channel,
        channel_account_id=row.channel_account_id,
        direction="out",
        external_message_id=sent.external_message_id,
        external_thread_id=sent.external_thread_id,
        sender_external_id=account.external_id.strip().lower(),
        received_at=sent.sent_at,
        subject=reply.subject,
        body_text=reply.body,
        body_raw=reply.body,
        has_text=True,
        attachments=[],
        channel_data={EXTERNAL_REF_KEY: sent.external_ref} if sent.external_ref else {},
        sent_by=actor,
        outbound_message_id=row.id,
        created_by=actor,
    )
    session.add(message)
    record_staff_action(request, sent.sent_at)
    session.flush()
    return message.id


def _record_failure(
    session: Session,
    row: OutboundMessage,
    status: str,
    code: str,
    *,
    result: SendStatus | None = None,
) -> SendResult:
    row = _locked(session, row.tenant_id, row.idempotency_key) or row
    row.status = status
    row.last_error = code
    session.commit()
    logger.warning("send %s outbound=%s tenant=%s error=%s", status, row.id, row.tenant_id, code)
    return SendResult(outbound_id=row.id, status=result or status)  # type: ignore[arg-type]


def _result(session: Session, row: OutboundMessage) -> SendResult:
    message_id = session.scalar(
        select(RequestMessage.id).where(
            RequestMessage.tenant_id == row.tenant_id,
            RequestMessage.outbound_message_id == row.id,
        )
    )
    return SendResult(
        outbound_id=row.id,
        status="sent",
        message_id=message_id,
        external_message_id=row.external_message_id,
    )


def _thread_refs(channel_data: dict) -> tuple[str | None, list[str]]:
    """The answered message's own id and its References chain, so the reply stays in the
    customer's thread (email: `In-Reply-To` and `References`)."""
    own = channel_data.get(EXTERNAL_REF_KEY)
    chain = message_ids(channel_data.get("headers", {}).get("references", ""))
    return own, chain


def _utc(value: datetime | None) -> datetime:
    """SQLite returns naive datetimes; they are stored as UTC."""
    if value is None:
        return datetime.min.replace(tzinfo=UTC)
    return value if value.tzinfo else value.replace(tzinfo=UTC)
