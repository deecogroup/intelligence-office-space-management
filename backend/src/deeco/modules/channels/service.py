"""Public Channels functions (#38, #41), the US-01 ingest rules (#42) and the US-02
sender match (#43).

The poller and other modules call these; they never query Channels tables.
"""

import uuid
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime

from sqlalchemy import and_, exists, func, or_, select
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from deeco.core import audit
from deeco.core.exceptions import BusinessRuleError, ConflictError, NotFoundError
from deeco.core.tenancy import set_tenant
from deeco.modules.channels import (
    analysis,
    attachment_files,
    blocked_senders,
    events,
    greeting,
    quoting,
    replies,
    request_waitlist,
    stall_guide,
    statuses,
    templates,
    working_hours,
)
from deeco.modules.channels.analysis import Extracted
from deeco.modules.channels.models import (
    ASSIGNED_GROUPS,
    AttachmentScan,
    ChannelAccount,
    ChannelPollState,
    InboundIgnored,
    LabelCorrection,
    OutboundMessage,
    ReplyDraft,
    Request,
    RequestAiResult,
    RequestAvailabilityCheck,
    RequestMessage,
    RequestStatusHistory,
)
from deeco.modules.channels.schemas import (
    AiPending,
    AiResultRead,
    AttachmentScanRead,
    AvailabilityCheckRead,
    ChannelAccountRead,
    ChannelMessage,
    DeactivatedSender,
    IngestResult,
    LabelCorrectionRead,
    MessageRead,
    ReplyDraftRead,
    RequestCount,
    RequestHoldRead,
    RequestListItem,
    RequestRead,
    StatusChange,
)
from deeco.modules.directory import service as directory_service
from deeco.modules.directory.schemas import MemberDetail
from deeco.modules.parking import service as parking

SYSTEM_ACTOR = "system"
CHANNELS = ("email",)

# Where a stored message keeps the ref replies use to point at it (`external_ref`).
EXTERNAL_REF_KEY = "external_ref"

# Ignored without a request: mail sent by the mailbox itself outside any request thread.
OWN_MAIL_WITHOUT_REQUEST = "own_mail_without_request"
# Ignored: a reply in the thread of a staff email (US-16), for example staff answering a
# notification. It is about a request that exists already, never a new one.
REPLY_TO_STAFF_EMAIL = "reply_to_staff_email"
# Ignored: mail from an address or domain staff blocked (DC-82), new or in a request's
# thread. No request, no AI call, no staff email.
BLOCKED_SENDER = "blocked_sender"
# The idempotency keys of staff emails (`notifications`, `waitlist`, `reminders`). Customer
# notices sent the same way (monthly notices, US-20) are not here: a reply to one is a
# customer writing in, so it becomes a request.
STAFF_EMAIL_KEYS = (
    "staff-new-request:",
    "staff-follow-up:",
    "waitlist-staff:",
    "stale-reminder:",
    "assigned:",
)


# Customer language and automatic emails (US-04 #45)

RenderedEmail = templates.RenderedEmail


def reply_language(detected: str | None) -> str:
    """The language to write to a customer in: `vi` or `en` (any other language gets
    English). Pass a request's `language`."""
    return replies.reply_language(detected)[0]


def waitlist_email(language: str, *, position: int, vehicle_type: str) -> RenderedEmail:
    """US-08 (#49): the automatic "no space, you are #N" email, fixed text, in `vi` or `en`."""
    return templates.waitlist_position(language, position=position, vehicle_type=vehicle_type)


def space_held_email(language: str, *, vehicle_type: str, hold_until: date) -> RenderedEmail:
    """US-09 (#50): the automatic "space held for you" email, fixed text, in `vi` or `en`."""
    return templates.space_held(language, vehicle_type=vehicle_type, hold_until=hold_until)


# Channel accounts


def create_channel_account(
    session: Session,
    tenant_id: uuid.UUID,
    *,
    channel: str,
    external_id: str,
    display_name: str,
    secret_ref: str | None,
    actor: str,
) -> ChannelAccountRead:
    if channel not in CHANNELS:
        raise BusinessRuleError(f"Unknown channel: {channel}")
    account = ChannelAccount(
        tenant_id=tenant_id,
        channel=channel,
        external_id=external_id.strip().lower(),
        display_name=display_name,
        secret_ref=secret_ref,
        created_by=actor,
    )
    session.add(account)
    try:
        session.flush()
    except IntegrityError as exc:
        session.rollback()
        raise ConflictError("This channel account already exists.") from exc
    audit.record(
        tenant_id=tenant_id,
        actor=actor,
        action="create",
        entity="channel_account",
        entity_id=account.id,
        changes={"channel": channel},
    )
    session.commit()
    return ChannelAccountRead.model_validate(account)


def find_channel_account(
    session: Session, channel: str, external_id: str
) -> ChannelAccountRead | None:
    account = session.scalar(
        select(ChannelAccount).where(
            ChannelAccount.channel == channel,
            ChannelAccount.external_id == external_id.strip().lower(),
        )
    )
    return ChannelAccountRead.model_validate(account) if account else None


def get_tenant_channel_account(
    session: Session, tenant_id: uuid.UUID, channel: str = "email"
) -> ChannelAccountRead | None:
    """The tenant's active account on `channel` (its parking mailbox for email), or none.

    A tenant has one endpoint per channel (#23), so this is the account other modules send
    new messages from, for example the monthly payment notices (US-20).
    """
    account = session.scalar(
        select(ChannelAccount)
        .where(
            ChannelAccount.tenant_id == tenant_id,
            ChannelAccount.channel == channel,
            ChannelAccount.status == "active",
        )
        .order_by(ChannelAccount.created_at)
        .limit(1)
    )
    return ChannelAccountRead.model_validate(account) if account else None


def list_active_channel_accounts(session: Session) -> list[ChannelAccountRead]:
    """Across tenants, for the poller (system role). The caller sets the tenant per account."""
    rows = session.scalars(
        select(ChannelAccount).where(ChannelAccount.status == "active").order_by(ChannelAccount.id)
    )
    return [ChannelAccountRead.model_validate(row) for row in rows]


# Poll state (cursor and health)


def get_poll_cursor(session: Session, account: ChannelAccountRead) -> datetime | None:
    state = session.get(ChannelPollState, account.id)
    return _utc(state.cursor) if state and state.cursor else None


def save_poll_progress(session: Session, account: ChannelAccountRead, cursor: datetime) -> None:
    """Store the cursor after a batch is saved. It never moves backwards."""
    state = _poll_state(session, account)
    now = datetime.now(UTC)
    if state.cursor is None or _utc(state.cursor) < cursor:
        state.cursor = cursor
    state.last_polled_at = now
    state.last_success_at = now
    state.last_error = None
    state.error_count = 0
    session.commit()


def record_poll_success(session: Session, account: ChannelAccountRead) -> None:
    state = _poll_state(session, account)
    state.last_polled_at = state.last_success_at = datetime.now(UTC)
    state.last_error = None
    state.error_count = 0
    session.commit()


def record_poll_error(session: Session, account: ChannelAccountRead, error_code: str) -> int:
    """Record a failed poll (a short code, never message text); returns the error count."""
    session.rollback()
    state = _poll_state(session, account)
    state.last_polled_at = datetime.now(UTC)
    state.last_error = error_code
    state.error_count = (state.error_count or 0) + 1
    session.commit()
    return state.error_count


def _poll_state(session: Session, account: ChannelAccountRead) -> ChannelPollState:
    state = session.get(ChannelPollState, account.id)
    if state is None:
        state = ChannelPollState(
            channel_account_id=account.id, tenant_id=account.tenant_id, error_count=0
        )
        session.add(state)
    return state


# Ingest (US-01)


def ingest(session: Session, account: ChannelAccountRead, message: ChannelMessage) -> IngestResult:
    """Store one message in its own transaction and create or extend a request.

    Safe to run twice for the same message: the dedupe key
    `(channel_account_id, external_message_id)` makes the second run a no-op, so a poll
    that restarts mid-batch, or before its cursor was saved, creates no duplicate.
    Events for the next steps are published after the commit.
    """
    if _already_seen(session, account.id, message.external_message_id):
        session.rollback()
        return IngestResult(outcome="duplicate")

    if message.ignored_reason:
        return _ignore(session, account, message, message.ignored_reason)
    if message.direction == "in" and blocked_senders.is_blocked(
        session, account.tenant_id, account.channel, message.sender_external_id
    ):
        return _ignore(session, account, message, BLOCKED_SENDER)

    owner = _thread_owner(session, account, message)
    if owner is None and message.direction == "out":
        # Mail BeBee's own mailbox sent is stored only in a request's thread.
        return _ignore(session, account, message, OWN_MAIL_WITHOUT_REQUEST)
    if owner is None and _in_staff_email_thread(session, account, message.external_thread_id):
        return _ignore(session, account, message, REPLY_TO_STAFF_EMAIL)

    try:
        if owner is None:
            result, raised = _create_request(session, account, message)
        else:
            result, event = _add_to_request(session, account, owner, message)
            raised = [event]
        session.commit()
    except IntegrityError:
        session.rollback()
        # Another worker stored the same message between our check and insert.
        if _already_seen(session, account.id, message.external_message_id):
            session.rollback()
            return IngestResult(outcome="duplicate")
        raise
    for event in raised:
        events.publish(event)
    return result


def _in_staff_email_thread(
    session: Session, account: ChannelAccountRead, external_thread_id: str | None
) -> bool:
    """Whether the thread started with a staff email this mailbox sent (US-16)."""
    if not external_thread_id:
        return False
    return bool(
        session.scalar(
            select(
                exists().where(
                    OutboundMessage.tenant_id == account.tenant_id,
                    OutboundMessage.channel_account_id == account.id,
                    OutboundMessage.kind == "new",
                    OutboundMessage.external_thread_id == external_thread_id,
                    or_(*(OutboundMessage.idempotency_key.startswith(k) for k in STAFF_EMAIL_KEYS)),
                )
            )
        )
    )


def _already_seen(session: Session, account_id: uuid.UUID, external_message_id: str) -> bool:
    stored = exists().where(
        RequestMessage.channel_account_id == account_id,
        RequestMessage.external_message_id == external_message_id,
    )
    ignored = exists().where(
        InboundIgnored.channel_account_id == account_id,
        InboundIgnored.external_message_id == external_message_id,
    )
    return bool(session.scalar(select(stored | ignored)))


def _ignore(
    session: Session, account: ChannelAccountRead, message: ChannelMessage, reason: str
) -> IngestResult:
    session.add(
        InboundIgnored(
            tenant_id=account.tenant_id,
            channel_account_id=account.id,
            external_message_id=message.external_message_id,
            reason=reason,
            received_at=message.received_at,
        )
    )
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        return IngestResult(outcome="duplicate")
    return IngestResult(outcome="ignored")


def find_request_for_thread(
    session: Session,
    account: ChannelAccountRead,
    external_thread_id: str,
    reply_to_refs: Sequence[str] = (),
) -> uuid.UUID | None:
    """The request a message in this thread belongs to.

    A thread can hold several requests (a new email the provider grouped with an older
    one of the same subject). The request holding the exact message being answered wins,
    checked closest reference first; without a match, the request holding the thread's
    latest stored message.
    """
    rows = session.execute(
        select(RequestMessage.request_id, RequestMessage.channel_data)
        .where(
            RequestMessage.tenant_id == account.tenant_id,
            RequestMessage.channel_account_id == account.id,
            RequestMessage.external_thread_id == external_thread_id,
        )
        .order_by(RequestMessage.received_at.desc(), RequestMessage.created_at.desc())
    ).all()
    if not rows:
        return None
    by_ref: dict[str, uuid.UUID] = {}
    for request_id, channel_data in rows:
        ref = (channel_data or {}).get(EXTERNAL_REF_KEY)
        if ref:
            by_ref.setdefault(ref, request_id)
    for ref in reply_to_refs:
        if ref in by_ref:
            return by_ref[ref]
    return rows[0].request_id


def _thread_owner(
    session: Session, account: ChannelAccountRead, message: ChannelMessage
) -> Request | None:
    """A customer message joins a thread only when it is a reply; otherwise it is a new
    request even if the provider groups it with an older conversation of the same subject.
    Mail from the mailbox itself always joins its thread."""
    if not message.external_thread_id:
        return None
    if message.direction == "in" and not message.is_reply:
        return None
    request_id = find_request_for_thread(
        session, account, message.external_thread_id, message.reply_to_refs
    )
    if request_id is None:
        return None
    return session.scalar(
        select(Request)
        .where(Request.tenant_id == account.tenant_id, Request.id == request_id)
        .with_for_update()
    )


def _create_request(
    session: Session, account: ChannelAccountRead, message: ChannelMessage
) -> tuple[IngestResult, list[events.Event]]:
    tenant_id = account.tenant_id
    number = (
        session.scalar(
            select(func.max(Request.request_number)).where(Request.tenant_id == tenant_id)
        )
        or 0
    ) + 1
    # One request per email, even with several topics: staff split it by hand (v1).
    request = Request(
        tenant_id=tenant_id,
        request_number=number,
        status=statuses.NEW,
        sender_external_id=message.sender_external_id,
        last_customer_message_at=message.received_at,
        # US-18: the reminder clock starts when the email arrived.
        waiting_on_staff_since=message.received_at,
        created_by=SYSTEM_ACTOR,
    )
    session.add(request)
    session.flush()
    _history(session, request, None, statuses.NEW, None, SYSTEM_ACTOR)
    stored = _store_message(session, account, request, message)
    member = _match_sender(session, tenant_id, account.channel, message.sender_external_id)
    raised: list[events.Event] = []
    if member is None:
        # The AI acts only for real customers: no labelling or draft until staff link the
        # sender. Checked before "No text", which only matters once the sender is known.
        deactivated = _deactivated_sender(
            session, tenant_id, account.channel, message.sender_external_id
        )
        reason = (
            statuses.REASON_MEMBER_DEACTIVATED if deactivated else statuses.REASON_NO_MEMBER_MATCH
        )
        set_request_status(
            session,
            tenant_id,
            request.id,
            statuses.UNKNOWN_SENDER,
            SYSTEM_ACTOR,
            status_reason=reason,
        )
        raised.append(
            events.SenderUnknown(tenant_id=tenant_id, request_id=request.id, reason=reason)
        )
    else:
        _link_member(request, member)
        _resume(session, request, message.has_text, reason=None)
    audit.record(
        tenant_id=tenant_id,
        actor=SYSTEM_ACTOR,
        action="create",
        entity="request",
        entity_id=request.id,
        changes={"message_id": stored.id, "status": request.status},
    )
    created = events.RequestCreated(
        tenant_id=tenant_id, request_id=request.id, message_id=stored.id, status=request.status
    )
    return (
        IngestResult(outcome="created", request_id=request.id, message_id=stored.id),
        [created, *raised],
    )


def _add_to_request(
    session: Session, account: ChannelAccountRead, request: Request, message: ChannelMessage
) -> tuple[IngestResult, events.RequestMessageAdded]:
    tenant_id = account.tenant_id
    from_status = request.status
    stored = _store_message(session, account, request, message)
    reopened = False
    if message.direction == "in":
        request.last_customer_message_at = _latest(request.last_customer_message_at, message)
        if request.status in statuses.REOPEN_ON_CUSTOMER_MESSAGE:
            set_request_status(
                session,
                tenant_id,
                request.id,
                statuses.NEEDS_REVIEW,
                SYSTEM_ACTOR,
                reason=statuses.REASON_CUSTOMER_REPLIED,
            )
            reopened = True
    else:
        # A staff reply typed directly in Gmail: stored in the thread, status unchanged
        # (the reply editor, US-17, sets waiting_for_reply or sent).
        record_staff_action(request, _latest(request.last_staff_action_at, message))
    audit.record(
        tenant_id=tenant_id,
        actor=SYSTEM_ACTOR,
        action="add_message",
        entity="request",
        entity_id=request.id,
        changes={"message_id": stored.id, "direction": message.direction},
    )
    return (
        IngestResult(
            outcome="added", request_id=request.id, message_id=stored.id, reopened=reopened
        ),
        events.RequestMessageAdded(
            tenant_id=tenant_id,
            request_id=request.id,
            message_id=stored.id,
            direction=message.direction,
            reopened=reopened,
            from_status=from_status,
            status=request.status,
        ),
    )


def _store_message(
    session: Session, account: ChannelAccountRead, request: Request, message: ChannelMessage
) -> RequestMessage:
    stored = RequestMessage(
        tenant_id=account.tenant_id,
        request_id=request.id,
        channel=account.channel,
        channel_account_id=account.id,
        direction=message.direction,
        external_message_id=message.external_message_id,
        external_thread_id=message.external_thread_id,
        sender_external_id=message.sender_external_id,
        sender_name=message.sender_name,
        received_at=message.received_at,
        subject=message.subject,
        body_text=message.body_text,
        body_raw=message.body_raw,
        has_text=message.has_text,
        attachments=[a.model_dump() for a in message.attachments],
        channel_data=(
            {**message.channel_data, EXTERNAL_REF_KEY: message.external_ref}
            if message.external_ref
            else message.channel_data
        ),
        created_by=SYSTEM_ACTOR,
    )
    session.add(stored)
    session.flush()
    # US-32: a pending scan per attached image, list or PDF, before any handler runs.
    attachment_files.add_pending(session, stored)
    return stored


def _latest(current: datetime | None, message: ChannelMessage) -> datetime:
    if current is None or _utc(current) < message.received_at:
        return message.received_at
    return current


# Sender match (US-02)


def match_sender(
    session: Session, tenant_id: uuid.UUID, request_id: uuid.UUID, actor: str
) -> RequestRead:
    """Re-run the sender match for one request, for example after staff linked the address
    to a member. Only a request waiting in `unknown_sender` changes; on a match it resumes
    and `SenderMatched` is raised. Without a match nothing changes."""
    request = session.scalar(
        select(Request)
        .where(Request.tenant_id == tenant_id, Request.id == request_id)
        .with_for_update()
    )
    if request is None:
        raise NotFoundError("Request not found.")
    event = _rematch(session, request, actor)
    if event:
        # Staff linked the sender (US-18: a staff action).
        record_staff_action(request)
    session.commit()
    if event:
        events.publish(event)
    return get_request(session, tenant_id, request_id)


def match_senders(
    session: Session, tenant_id: uuid.UUID, channel: str, external_id: str, actor: str
) -> list[uuid.UUID]:
    """Re-run the match for every request waiting on this sender; returns the ones that
    resumed. For Directory changes that can make a sender known: a member created, an
    address added, a member reactivated (events from #23)."""
    channel = channel.strip().lower()
    external_id = external_id.strip()
    if channel == "email":
        external_id = external_id.lower()
    from_channel = exists().where(
        RequestMessage.tenant_id == Request.tenant_id,
        RequestMessage.request_id == Request.id,
        RequestMessage.channel == channel,
    )
    waiting = session.scalars(
        select(Request)
        .where(
            Request.tenant_id == tenant_id,
            Request.status == statuses.UNKNOWN_SENDER,
            Request.sender_external_id == external_id,
            from_channel,
        )
        .order_by(Request.request_number)
        .with_for_update()
    ).all()
    raised = [event for request in waiting if (event := _rematch(session, request, actor))]
    session.commit()
    for event in raised:
        events.publish(event)
    return [event.request_id for event in raised]


def count_waiting_on_senders(
    session: Session, tenant_id: uuid.UUID, channel: str, external_ids: Iterable[str]
) -> int:
    """How many requests wait in `unknown_sender` on one of these senders: those
    `match_senders` re-checks once Directory knows them. Reads only (#79: the data import
    shows the count before staff load new member emails)."""
    channel = channel.strip().lower()
    ids = {i.strip().lower() if channel == "email" else i.strip() for i in external_ids}
    ids.discard("")
    if not ids:
        return 0
    from_channel = exists().where(
        RequestMessage.tenant_id == Request.tenant_id,
        RequestMessage.request_id == Request.id,
        RequestMessage.channel == channel,
    )
    return session.scalar(
        select(func.count()).where(
            Request.tenant_id == tenant_id,
            Request.status == statuses.UNKNOWN_SENDER,
            Request.sender_external_id.in_(ids),
            from_channel,
        )
    )


def match_senders_on_directory_changes() -> Callable[[], None]:
    """Re-check waiting requests whenever Directory may have made a sender known (a member
    created or given an email, an address added, a member reactivated). Registered
    in the API, where Directory is changed. A matched request is labelled by the worker's
    catch-up pass (`catch_up.py`). Returns a function that unsubscribes."""

    def on_known(
        bind: Engine | Connection, tenant_id: uuid.UUID, channel: str, external_id: str, actor: str
    ) -> None:
        with Session(bind) as session:
            set_tenant(session, tenant_id)
            match_senders(session, tenant_id, channel, external_id, actor)

    return directory_service.on_sender_known(on_known)


def reopen_blocked_requests(
    session: Session,
    tenant_id: uuid.UUID,
    sender_matches: Callable[[str], bool],
    actor: str,
    *,
    since: datetime,
) -> tuple[list[uuid.UUID], list[events.SenderMatched]]:
    """DC-82, unblock: requests closed by blocking whose sender `sender_matches` and last
    wrote at or after `since` go back to `unknown_sender` (reason worked out again from
    Directory), or continue at once when the sender is an active member by now. Older ones
    stay closed. Flush-only; the caller commits, then publishes the events. Returns the
    requests reopened."""
    closed = session.scalars(
        select(Request)
        .where(
            Request.tenant_id == tenant_id,
            Request.status == statuses.HANDLED_MANUALLY,
            Request.status_reason == statuses.REASON_SENDER_BLOCKED,
            func.coalesce(Request.last_customer_message_at, Request.created_at) >= since,
        )
        .order_by(Request.request_number)
        .with_for_update()
    ).all()
    reopened: list[uuid.UUID] = []
    matched: list[events.SenderMatched] = []
    for request in closed:
        if not sender_matches(request.sender_external_id):
            continue
        request.handled_note = None
        deactivated = _deactivated_sender(session, tenant_id, "email", request.sender_external_id)
        set_request_status(
            session,
            tenant_id,
            request.id,
            statuses.UNKNOWN_SENDER,
            actor,
            reason=statuses.REASON_SENDER_UNBLOCKED,
            status_reason=(
                statuses.REASON_MEMBER_DEACTIVATED
                if deactivated
                else statuses.REASON_NO_MEMBER_MATCH
            ),
        )
        event = _rematch(session, request, actor)
        if event:
            matched.append(event)
        reopened.append(request.id)
    return reopened, matched


def _rematch(session: Session, request: Request, actor: str) -> events.SenderMatched | None:
    if request.status != statuses.UNKNOWN_SENDER:
        return None
    first = session.scalar(
        select(RequestMessage)
        .where(
            RequestMessage.tenant_id == request.tenant_id,
            RequestMessage.request_id == request.id,
            RequestMessage.direction == "in",
        )
        .order_by(RequestMessage.received_at, RequestMessage.created_at)
        .limit(1)
    )
    if first is None:
        return None
    member = _match_sender(session, request.tenant_id, first.channel, request.sender_external_id)
    if member is None:
        return None
    _link_member(request, member)
    _resume(session, request, first.has_text, reason=statuses.REASON_SENDER_MATCHED, actor=actor)
    audit.record(
        tenant_id=request.tenant_id,
        actor=actor,
        action="match_sender",
        entity="request",
        entity_id=request.id,
        changes={"member_id": member.id, "company_id": member.company_id},
    )
    session.flush()
    return events.SenderMatched(
        tenant_id=request.tenant_id,
        request_id=request.id,
        member_id=member.id,
        company_id=member.company_id,
        status=request.status,
    )


def _match_sender(
    session: Session, tenant_id: uuid.UUID, channel: str, sender_external_id: str
) -> MemberDetail | None:
    """An exact match on the sender's own id (email: the `From` address, so a forwarded
    email belongs to the forwarder), never on a name or an address inside the body.
    Directory returns no member when the member or their company is deactivated.

    Directory returns no member when the member or their company is deactivated;
    `_deactivated_sender` finds that one. Directory does not return the matched identity's
    id, so `request_messages.member_identity_id` stays empty.
    """
    return directory_service.find_member_by_identity(
        session, tenant_id, channel, sender_external_id
    )


def _deactivated_sender(
    session: Session, tenant_id: uuid.UUID, channel: str, sender_external_id: str
) -> DeactivatedSender | None:
    member = directory_service.find_deactivated_member_by_identity(
        session, tenant_id, channel, sender_external_id
    )
    if member is None:
        return None
    return DeactivatedSender(
        member_id=member.id,
        full_name=member.full_name,
        company_id=member.company_id,
        company_name=member.company.name,
        member_deactivated=member.deactivated_at is not None,
        company_deactivated=member.company.deactivated_at is not None,
    )


def _unknown_sender_now(
    session: Session, request: Request, messages: list[RequestMessage]
) -> tuple[str | None, DeactivatedSender | None]:
    """An unknown sender's reason and deactivated member as Directory has them now, so a
    member deactivated (or reactivated) since the email arrived shows the right button."""
    first = next((m for m in messages if m.direction == "in"), None)
    if request.status != statuses.UNKNOWN_SENDER or first is None:
        return request.status_reason, None
    sender = _deactivated_sender(
        session, request.tenant_id, first.channel, request.sender_external_id
    )
    reason = statuses.REASON_MEMBER_DEACTIVATED if sender else statuses.REASON_NO_MEMBER_MATCH
    return reason, sender


def _link_member(request: Request, member: MemberDetail) -> None:
    request.member_id = member.id
    request.company_id = member.company_id


def _resume(
    session: Session,
    request: Request,
    has_text: bool,
    *,
    reason: str | None,
    actor: str = SYSTEM_ACTOR,
) -> None:
    """Move a request with a known sender to its next step: `new` for labelling, or
    `no_text` when there is nothing to label."""
    if has_text:
        set_request_status(
            session, request.tenant_id, request.id, statuses.NEW, actor, reason=reason
        )
    else:
        # Attachments-only or empty mail is kept and shown as "No text"; it is not sent
        # to the AI.
        set_request_status(
            session,
            request.tenant_id,
            request.id,
            statuses.NO_TEXT,
            actor,
            reason=reason,
            status_reason=statuses.REASON_EMPTY_BODY,
        )


# Status


def set_request_status(
    session: Session,
    tenant_id: uuid.UUID,
    request_id: uuid.UUID,
    to_status: str,
    actor: str,
    *,
    reason: str | None = None,
    status_reason: str | None = None,
) -> None:
    """The only way a request's status changes: writes the history row and the audit
    entry. Flush-only; the caller commits, so all three land in one transaction."""
    if to_status not in statuses.STATUSES:
        raise BusinessRuleError(f"Unknown request status: {to_status}")
    request = session.scalar(
        select(Request).where(Request.tenant_id == tenant_id, Request.id == request_id)
    )
    if request is None:
        raise NotFoundError("Request not found.")
    from_status = request.status
    if from_status == to_status and request.status_reason == status_reason:
        return
    request.status = to_status
    request.status_reason = status_reason
    _follow_staff_clock(request, from_status, to_status)
    if statuses.STATUS_GROUP[to_status] == statuses.GROUP_CLOSED:
        request.closed_at = request.closed_at or datetime.now(UTC)
    else:
        request.closed_at = None
    _history(session, request, from_status, to_status, reason or status_reason, actor)
    audit.record(
        tenant_id=tenant_id,
        actor=actor,
        action="status_change",
        entity="request",
        entity_id=request.id,
        changes={"from_status": from_status, "to_status": to_status},
    )
    session.flush()


def record_staff_action(request: Request, at: datetime | None = None) -> None:
    """Staff acted on the request (reply, approve, relabel, note): the reminder clock
    starts again and the Overdue flag goes (US-18). Customer messages never call this."""
    at = at or datetime.now(UTC)
    request.last_staff_action_at = at
    if statuses.STATUS_GROUP[request.status] == statuses.GROUP_NEEDS_STAFF:
        request.waiting_on_staff_since = at
    request.reminder_count = 0
    request.last_reminder_at = None


def mark_staff_action(session: Session, tenant_id: uuid.UUID, request_id: uuid.UUID) -> None:
    """`record_staff_action` by id, for flows that hold the read model. Flush-only."""
    request = session.scalar(
        select(Request).where(Request.tenant_id == tenant_id, Request.id == request_id)
    )
    if request is None:
        raise NotFoundError("Request not found.")
    record_staff_action(request)
    session.flush()


def _follow_staff_clock(request: Request, from_status: str, to_status: str) -> None:
    """US-18: the clock runs only while the request is with staff. It starts when the
    request comes back to staff (a customer reply on a waiting or closed request) and stops,
    with its reminders, when it leaves. Moves within the staff group keep it running, so a
    stalled request is still reminded."""
    was_staff = statuses.STATUS_GROUP[from_status] == statuses.GROUP_NEEDS_STAFF
    is_staff = statuses.STATUS_GROUP[to_status] == statuses.GROUP_NEEDS_STAFF
    if was_staff == is_staff:
        return
    request.waiting_on_staff_since = datetime.now(UTC) if is_staff else None
    request.reminder_count = 0
    request.last_reminder_at = None


def _history(
    session: Session,
    request: Request,
    from_status: str | None,
    to_status: str,
    reason: str | None,
    actor: str,
) -> None:
    session.add(
        RequestStatusHistory(
            tenant_id=request.tenant_id,
            request_id=request.id,
            from_status=from_status,
            to_status=to_status,
            reason=reason,
            created_by=actor,
            # Set here, not by the database: now() is the same for a whole transaction,
            # and a request's first two changes often share one.
            created_at=datetime.now(UTC),
        )
    )


# Staff reads


# The `type` filter value for a request the AI has not labelled yet ("No type yet").
NO_TYPE = "none"
# The `assigned` filter value for a request with staff only (US-15).
NOT_ASSIGNED = "none"


def list_requests(
    session: Session,
    tenant_id: uuid.UUID,
    *,
    group: str | None = None,
    status: str | Sequence[str] | None = None,
    types: Sequence[str] | None = None,
    search: str | None = None,
    overdue: bool | None = None,
    assigned: str | None = None,
    offset: int = 0,
    limit: int = 50,
) -> list[RequestListItem]:
    """Newest customer message first, with status, type, sender (from the first message),
    company and the AI summary. `status` and `types` take several values; `types` may hold
    `NO_TYPE`. `search` matches the request number, the sender or the company name.
    `assigned` is a group (`accounting`, US-15) or `NOT_ASSIGNED`."""
    activity = _activity(tenant_id)
    query = (
        select(Request, activity.c.received_at, activity.c.last_message_at, activity.c.count)
        .join(activity, activity.c.request_id == Request.id)
        .where(*_filters(session, tenant_id, group, status, types, search, overdue, assigned))
    )
    rows = session.execute(
        query.order_by(activity.c.last_message_at.desc(), Request.request_number.desc())
        .offset(offset)
        .limit(limit)
    ).all()
    firsts = _first_messages(session, tenant_id, [row[0].id for row in rows])
    drafted = _with_drafts(session, tenant_id, [row[0].id for row in rows])
    files = attachment_files.holding(session, tenant_id, [row[0].id for row in rows])
    companies = directory_service.get_companies(
        session, tenant_id, {row[0].company_id for row in rows if row[0].company_id}
    )
    items = []
    for request, received_at, last_message_at, count in rows:
        message = firsts[request.id]
        company = companies.get(request.company_id) if request.company_id else None
        items.append(
            RequestListItem(
                id=request.id,
                request_number=request.request_number,
                status=request.status,
                status_group=statuses.STATUS_GROUP[request.status],
                status_reason=request.status_reason,
                sender_external_id=request.sender_external_id,
                sender_name=message.sender_name,
                member_id=request.member_id,
                company_id=request.company_id,
                company_name=company.name if company else None,
                subject=message.subject,
                has_text=message.has_text,
                received_at=_utc(received_at),
                last_message_at=_utc(last_message_at),
                message_count=count,
                type=request.type,
                type_source=request.type_source,
                summary=request.summary,
                summary_en=request.summary_en,
                overdue=is_overdue(request),
                reminder_count=request.reminder_count,
                waiting_on_staff_since=request.waiting_on_staff_since,
                ai_pending=ai_pending(
                    request, has_draft=request.id in drafted, files=files.get(request.id)
                ),
                assigned_group=request.assigned_group,
                assigned_at=request.assigned_at,
            )
        )
    return items


def ai_pending(
    request: Request, *, has_draft: bool, files: attachment_files.Holding | None = None
) -> AiPending | None:
    """What the AI is still doing on a request with a known sender in `new`: reading it
    (no type yet), reading an attached file before the draft (US-32), or writing the draft
    (labelled, no draft yet, not even a failed one). None once it is done or stopped, and
    while a file's rows wait for staff; a stall explains itself."""
    if request.status != statuses.NEW or request.member_id is None:
        return None
    if request.type is None:
        return "reading"
    if has_draft:
        return None
    if files == "deciding":
        return None
    return "scanning" if files == "scanning" else "drafting"


def _with_drafts(
    session: Session, tenant_id: uuid.UUID, request_ids: list[uuid.UUID]
) -> set[uuid.UUID]:
    """The requests among these that have any draft."""
    if not request_ids:
        return set()
    return set(
        session.scalars(
            select(ReplyDraft.request_id)
            .where(ReplyDraft.tenant_id == tenant_id, ReplyDraft.request_id.in_(request_ids))
            .distinct()
        )
    )


def count_requests(
    session: Session, tenant_id: uuid.UUID, *, search: str | None = None
) -> list[RequestCount]:
    """How many requests have each status and type (`type` none: not labelled yet), for the
    queue's filter buttons. Each button's count is a sum over these rows, so it can follow
    the other filter without another call."""
    activity = _activity(tenant_id)
    overdue = _overdue_condition().label("overdue")
    rows = session.execute(
        select(Request.status, Request.type, overdue, Request.assigned_group, func.count())
        .join(activity, activity.c.request_id == Request.id)
        .where(*_filters(session, tenant_id, None, None, None, search))
        .group_by(Request.status, Request.type, overdue, Request.assigned_group)
    ).all()
    return [
        RequestCount(status=s, type=t, overdue=bool(o), assigned_group=g, count=n)
        for s, t, o, g, n in rows
    ]


def is_overdue(request: Request) -> bool:
    """US-18: the last reminder went out and staff have not acted since."""
    return (
        statuses.STATUS_GROUP[request.status] == statuses.GROUP_NEEDS_STAFF
        and request.reminder_count >= statuses.MAX_REMINDERS
    )


def _overdue_condition():
    return and_(
        Request.status.in_(statuses.GROUPS[statuses.GROUP_NEEDS_STAFF]),
        Request.reminder_count >= statuses.MAX_REMINDERS,
    )


def _activity(tenant_id: uuid.UUID):
    """Per request: first and latest message time, and the number of messages."""
    return (
        select(
            RequestMessage.request_id,
            func.min(RequestMessage.received_at).label("received_at"),
            func.max(RequestMessage.received_at).label("last_message_at"),
            func.count().label("count"),
        )
        .where(RequestMessage.tenant_id == tenant_id)
        .group_by(RequestMessage.request_id)
        .subquery()
    )


def _filters(
    session: Session,
    tenant_id: uuid.UUID,
    group: str | None,
    status: str | Sequence[str] | None,
    types: Sequence[str] | None,
    search: str | None,
    overdue: bool | None = None,
    assigned: str | None = None,
) -> list:
    conditions: list = [Request.tenant_id == tenant_id]
    if overdue is not None:
        conditions.append(_overdue_condition() if overdue else ~_overdue_condition())
    if assigned == NOT_ASSIGNED:
        conditions.append(Request.assigned_group.is_(None))
    elif assigned is not None:
        if assigned not in ASSIGNED_GROUPS:
            raise BusinessRuleError(f"Unknown group: {assigned}")
        conditions.append(Request.assigned_group == assigned)
    if group is not None:
        if group not in statuses.GROUPS:
            raise BusinessRuleError(f"Unknown status group: {group}")
        conditions.append(Request.status.in_(statuses.GROUPS[group]))
    if status:
        wanted = [status] if isinstance(status, str) else list(status)
        unknown = [s for s in wanted if s not in statuses.STATUSES]
        if unknown:
            raise BusinessRuleError(f"Unknown request status: {unknown[0]}")
        conditions.append(Request.status.in_(wanted))
    if types:
        named = [t for t in types if t != NO_TYPE]
        unknown = [t for t in named if t not in analysis.REQUEST_TYPES]
        if unknown:
            raise BusinessRuleError(f"Unknown request type: {unknown[0]}")
        match = [Request.type.in_(named)] if named else []
        if NO_TYPE in types:
            match.append(Request.type.is_(None))
        conditions.append(or_(*match))
    if search and search.strip():
        conditions.append(_search(session, tenant_id, search.strip()))
    return conditions


def _search(session: Session, tenant_id: uuid.UUID, text: str):
    """Request number ("12", "#12"), sender address or name, or company name."""
    like = f"%{text.lower()}%"
    sender = exists().where(
        RequestMessage.tenant_id == Request.tenant_id,
        RequestMessage.request_id == Request.id,
        RequestMessage.direction == "in",
        func.lower(func.coalesce(RequestMessage.sender_name, "")).like(like),
    )
    matches = [func.lower(Request.sender_external_id).like(like), sender]
    number = text.lstrip("#")
    if number.isdigit():
        matches.append(Request.request_number == int(number))
    company_ids = [
        c.id
        for c in directory_service.list_companies(
            session, tenant_id, search=text, include_inactive=True
        )
    ]
    if company_ids:
        matches.append(Request.company_id.in_(company_ids))
    return or_(*matches)


def _first_messages(
    session: Session, tenant_id: uuid.UUID, request_ids: list[uuid.UUID]
) -> dict[uuid.UUID, RequestMessage]:
    if not request_ids:
        return {}
    rows = session.scalars(
        select(RequestMessage)
        .where(RequestMessage.tenant_id == tenant_id, RequestMessage.request_id.in_(request_ids))
        .order_by(RequestMessage.received_at.desc())
    )
    # Iterating newest first leaves the oldest message per request.
    return {row.request_id: row for row in rows}


def get_request(session: Session, tenant_id: uuid.UUID, request_id: uuid.UUID) -> RequestRead:
    request = session.scalar(
        select(Request).where(Request.tenant_id == tenant_id, Request.id == request_id)
    )
    if request is None:
        raise NotFoundError("Request not found.")
    messages = list(
        session.scalars(
            select(RequestMessage)
            .where(RequestMessage.tenant_id == tenant_id, RequestMessage.request_id == request_id)
            .order_by(RequestMessage.received_at, RequestMessage.created_at)
        )
    )
    status_reason, deactivated_sender = _unknown_sender_now(session, request, messages)
    history = session.scalars(
        select(RequestStatusHistory)
        .where(
            RequestStatusHistory.tenant_id == tenant_id,
            RequestStatusHistory.request_id == request_id,
        )
        .order_by(RequestStatusHistory.created_at, RequestStatusHistory.id)
    )
    ai_results = session.scalars(
        select(RequestAiResult)
        .where(RequestAiResult.tenant_id == tenant_id, RequestAiResult.request_id == request_id)
        .order_by(RequestAiResult.created_at.desc(), RequestAiResult.id)
    )
    corrections = session.scalars(
        select(LabelCorrection)
        .where(LabelCorrection.tenant_id == tenant_id, LabelCorrection.request_id == request_id)
        .order_by(LabelCorrection.created_at, LabelCorrection.id)
    )
    drafts = list(
        session.scalars(
            select(ReplyDraft)
            .where(ReplyDraft.tenant_id == tenant_id, ReplyDraft.request_id == request_id)
            .order_by(ReplyDraft.created_at.desc(), ReplyDraft.id)
        )
    )
    checks = list(
        session.scalars(
            select(RequestAvailabilityCheck)
            .where(
                RequestAvailabilityCheck.tenant_id == tenant_id,
                RequestAvailabilityCheck.request_id == request_id,
            )
            .order_by(RequestAvailabilityCheck.checked_at.desc(), RequestAvailabilityCheck.id)
        )
    )
    availability = checks[0] if checks else None
    extracted = Extracted.model_validate(request.extracted) if request.extracted else None
    company = (
        directory_service.get_company(session, tenant_id, request.company_id)
        if request.company_id
        else None
    )
    member = (
        directory_service.get_member(session, tenant_id, request.member_id)
        if request.member_id
        else None
    )
    hold = request_hold(session, request)
    return RequestRead(
        id=request.id,
        request_number=request.request_number,
        status=request.status,
        status_group=statuses.STATUS_GROUP[request.status],
        status_reason=status_reason,
        sender_external_id=request.sender_external_id,
        member_id=request.member_id,
        member_role=member.role if member else None,
        company_id=request.company_id,
        company_name=company.name if company else None,
        greeting_name=greeting.addressee(session, tenant_id, request.id),
        handled_note=request.handled_note,
        created_at=request.created_at,
        closed_at=request.closed_at,
        messages=_messages_read(session, tenant_id, messages),
        history=[StatusChange.model_validate(h) for h in history],
        type=request.type,
        type_source=request.type_source,
        language=request.language,
        summary=request.summary,
        summary_en=request.summary_en,
        extracted=request.extracted,
        ai_results=[AiResultRead.model_validate(r) for r in ai_results],
        corrections=[LabelCorrectionRead.model_validate(c) for c in corrections],
        drafts=[ReplyDraftRead.model_validate(d) for d in drafts],
        availability=AvailabilityCheckRead.model_validate(availability) if availability else None,
        availability_checks=_with_lease(
            session, tenant_id, request.company_id, _checks_per_type(checks, extracted)
        ),
        availability_pending=availability_pending(request.type, extracted),  # type: ignore[arg-type]
        details_required=list(analysis.REQUIRED_FIELDS.get(request.type or "", ())),
        details_missing=analysis.missing_required(extracted, request.type),
        stall=stall_guide.get_stall_guide(request.status, status_reason),
        deactivated_sender=deactivated_sender,
        allocations=parking.list_request_allocations(session, tenant_id, request.id),
        waitlist=request_waitlist.entries(session, tenant_id, request.id),
        hold=hold,
        withdrawn=statuses.STATUS_GROUP[request.status] != statuses.GROUP_CLOSED
        and customer_withdrew(request, extracted, held=hold is not None),
        overdue=is_overdue(request),
        reminder_count=request.reminder_count,
        last_reminder_at=request.last_reminder_at,
        waiting_on_staff_since=request.waiting_on_staff_since,
        ai_pending=ai_pending(
            request,
            has_draft=bool(drafts),
            files=attachment_files.holding(session, tenant_id, [request.id]).get(request.id),
        ),
        attachment_scans=[
            AttachmentScanRead.model_validate(s)
            for s in session.scalars(
                select(AttachmentScan)
                .join(
                    RequestMessage,
                    (RequestMessage.tenant_id == AttachmentScan.tenant_id)
                    & (RequestMessage.id == AttachmentScan.message_id),
                )
                .where(
                    AttachmentScan.tenant_id == tenant_id, AttachmentScan.request_id == request_id
                )
                .order_by(
                    RequestMessage.received_at,
                    RequestMessage.created_at,
                    AttachmentScan.attachment_index,
                )
            )
        ],
        assigned_group=request.assigned_group,
        assigned_at=request.assigned_at,
        handback_note=request.handback_note,
    )


def customer_withdrew(request: Request, extracted: Extracted | None, *, held: bool) -> bool:
    """US-31: the AI read the latest customer email as taking the request back, or as a
    `decline` of the spaces held for it (`held`: spaces are held now). A suggestion: staff
    close the request."""
    if extracted is not None and extracted.withdrawn:
        return True
    return held and request.hold_answer == "decline"


# DC-100: spaces are held for staff to approve for 2 working days (8 working hours each,
# Vietnam time) from the reply; staff get one reminder after the first.
HOLD_WORKING_HOURS = 16
HOLD_STAFF_REMINDER_WORKING_HOURS = 8
# DC-41 (one reply): the card is ready at the staff room this many working hours after the
# reply that tells the customer.
CARD_READY_WORKING_HOURS = 3
# Holds placed before DC-41, still waiting for the customer: their reminder before the end.
HOLD_REMINDER_WORKING_HOURS = 4


@dataclass(frozen=True)
class HoldTimes:
    """When a hold code confirmed itself (DC-41, DC-100) is ready, reminded and released."""

    card_ready_at: datetime
    reminder_at: datetime
    ends_at: datetime


def hold_times(held_since: datetime) -> HoldTimes:
    """Counted from when the spaces were held, so holds from before DC-100 (whose stored end
    was the card time) end by the same rule."""
    return HoldTimes(
        card_ready_at=working_hours.add(held_since, CARD_READY_WORKING_HOURS),
        reminder_at=working_hours.add(held_since, HOLD_STAFF_REMINDER_WORKING_HOURS),
        ends_at=working_hours.add(held_since, HOLD_WORKING_HOURS),
    )


def held_by_system(request: Request) -> bool:
    """Code confirmed the hold when it placed it, not the customer or staff: it ends by
    itself (DC-100). A hold the customer or staff confirmed waits for staff."""
    return request.hold_answer == "confirm" and request.hold_answered_by == SYSTEM_ACTOR


def request_hold(session: Session, request: Request) -> RequestHoldRead | None:
    """The spaces held for the request now, with the end, the reminder time and the
    customer's answer; None when nothing is held."""
    spaces = parking.get_request_holds(session, request.tenant_id, request.id)
    if not spaces:
        return None
    expires_at = min(h.expires_at for h in spaces)
    reminder_at = working_hours.subtract(expires_at, HOLD_REMINDER_WORKING_HOURS)
    card_ready_at = None
    since = [h.created_at for h in spaces if h.created_at]
    if held_by_system(request) and since:
        times = hold_times(min(since))
        expires_at, reminder_at = times.ends_at, times.reminder_at
        card_ready_at = times.card_ready_at
    return RequestHoldRead(
        spaces=spaces,
        expires_at=expires_at,
        reminder_at=reminder_at,
        card_ready_at=card_ready_at,
        confirmed=all(h.status == "confirmed" for h in spaces),
        answer=request.hold_answer,  # type: ignore[arg-type]
        answered_by=request.hold_answered_by,
        answered_at=request.hold_answered_at,
    )


def _messages_read(
    session: Session, tenant_id: uuid.UUID, messages: list[RequestMessage]
) -> list[MessageRead]:
    """Messages with, for replies staff sent (US-17), the draft they started from and
    whether staff changed it."""
    outbound_ids = [m.outbound_message_id for m in messages if m.outbound_message_id]
    drafts: dict[uuid.UUID, tuple[uuid.UUID, str | None]] = {}
    if outbound_ids:
        rows = session.execute(
            select(OutboundMessage.id, ReplyDraft.id, ReplyDraft.body)
            .join(
                ReplyDraft,
                (ReplyDraft.tenant_id == OutboundMessage.tenant_id)
                & (ReplyDraft.id == OutboundMessage.reply_draft_id),
            )
            .where(OutboundMessage.tenant_id == tenant_id, OutboundMessage.id.in_(outbound_ids))
        )
        drafts = {outbound_id: (draft_id, body) for outbound_id, draft_id, body in rows}
    read = []
    for m in messages:
        item = MessageRead.model_validate(m)
        if m.has_text:
            item.body_new = quoting.quoted_part_removed(m.body_text)
        if m.outbound_message_id:
            item.sent_by = m.sent_by
            draft = drafts.get(m.outbound_message_id)
            if draft:
                item.reply_draft_id = draft[0]
                item.edited_from_draft = _edited(session, tenant_id, m, draft[1] or "")
        read.append(item)
    return read


def _edited(session: Session, tenant_id: uuid.UUID, message: RequestMessage, draft: str) -> bool:
    """Whether staff changed the draft before sending. The thread keeps the email as sent,
    with the sender's name in the greeting (`outbound.send_reply`), so a draft that still
    said "Dear Customer," and differs only there was sent unchanged."""
    sent = message.body_text.strip()
    if draft.strip() == sent:
        return False
    return greeting.for_request(session, tenant_id, message.request_id, draft).strip() != sent


def availability_pending(request_type: str | None, extracted: Extracted | None) -> str | None:
    """What a New space request still needs before the free-space check (US-05) can run:
    `vehicle_type`, or None. Free spaces are counted per vehicle type; the counts of a
    request for several vehicles name the types."""
    if request_type != "new_space":
        return None
    if not analysis.requested_vehicles(extracted):
        return "vehicle_type"
    return None


def _checks_per_type(
    checks: list[RequestAvailabilityCheck], extracted: Extracted | None
) -> list[AvailabilityCheckRead]:
    """The newest check of each requested vehicle type (`checks` newest first), with how
    many the request asks for."""
    latest: dict[str, RequestAvailabilityCheck] = {}
    for check in checks:
        latest.setdefault(check.vehicle_type, check)
    return [
        AvailabilityCheckRead.model_validate(latest[vehicle_type]).model_copy(
            update={"requested_count": count}
        )
        for vehicle_type, count in analysis.requested_vehicles(extracted)
        if vehicle_type in latest
    ]


def _with_lease(
    session: Session,
    tenant_id: uuid.UUID,
    company_id: uuid.UUID | None,
    checks: list[AvailabilityCheckRead],
) -> list[AvailabilityCheckRead]:
    """Each check with the company's lease use for its type from its start date, so staff
    see when the lease, not the building, is what is full."""
    if company_id is None:
        return checks
    out = []
    for check in checks:
        use = parking.company_space_use(
            session, tenant_id, company_id, check.vehicle_type, check.start_date
        )
        out.append(
            check.model_copy(update={"space_limit": use.limit, "space_used": use.used})
            if use
            else check
        )
    return out


def _utc(value: datetime) -> datetime:
    """SQLite returns naive datetimes; they are stored as UTC."""
    return value if value.tzinfo else value.replace(tzinfo=UTC)
