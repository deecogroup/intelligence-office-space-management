"""Staff email notifications (US-16 #57).

Staff get an English email when a request arrives or a customer writes again, so they do
not have to watch the app. One email per event:

- **new request**: number, type, company, the AI summary (customer's language, with the
  English line) and a link. Sent after `RequestLabelled`, or after `RequestNotLabelled`
  with "Not labelled". A request that stalls on arrival (`no_text`, `unknown_sender`) gets
  it at once, naming the stall and its reason. The key is per request, so once the stall
  is fixed and the request is labelled nothing more is sent.
- **follow-up**: one line per customer message on an existing request. Code works out what
  changed from the details read again (`RequestDetailsUpdated.changed`); "Customer replied"
  when nothing changed, or when the request has no type to read it for.
- **waitlist joined**: written by `waitlist.py` (US-08), sent through `notify`.

Stale reminders (US-18, `reminders.py`) also go to `recipients_for`.

Each email is a `staff_notifications` row with its idempotency key, written before it is
sent; `outbound.send_new` then sends it once whatever happens (a retry never sends it
twice) and adds the header that keeps the poller from reading it as a request. The
recipient list is read at each send, so a change applies to the next email. Without an
active recipient the parking mailbox gets the emails. `run_once` retries what did not go
out until the job queue (#21) does it.

Emails carry the request number, type, company, status and the AI summary; never the
sender's address or the email text (PDPL).
"""

import logging
import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from deeco.core import audit
from deeco.core.config import Settings
from deeco.core.exceptions import BusinessRuleError
from deeco.core.tenancy import set_tenant
from deeco.modules.channels import events, outbound, replies, service, stall_guide, statuses
from deeco.modules.channels.adapters import ChannelAdapter
from deeco.modules.channels.models import (
    ChannelAccount,
    Request,
    StaffNotification,
    StaffNotificationRecipient,
)
from deeco.modules.channels.schemas import (
    ChannelAccountRead,
    StaffRecipientInput,
    StaffRecipientRead,
    StaffRecipientsRead,
)
from deeco.modules.directory import service as directory

logger = logging.getLogger("deeco.channels.notifications")

SYSTEM_ACTOR = "system:staff_notifications"

NEW_REQUEST = "new_request"
FOLLOW_UP = "follow_up"
WAITLIST_JOINED = "waitlist_joined"
# US-09 (#50): a freed space is held for a customer; an offer was declined or ran out.
OFFER_READY = "offer_ready"
OFFER_ENDED = "offer_ended"
# US-15: a request assigned to a group (accounting) emails that group, not the staff list.
ASSIGNED = "assigned"
EVENT_TYPES = (NEW_REQUEST, FOLLOW_UP, WAITLIST_JOINED, OFFER_READY, OFFER_ENDED, ASSIGNED)
# Events whose recipients are fixed when the email is written (`notify(to=...)`).
FIXED_RECIPIENTS = (ASSIGNED,)

# Stalls a request can have on arrival; the new-request email goes out at once for them.
ARRIVAL_STALLS = (statuses.NO_TEXT, statuses.UNKNOWN_SENDER)

# A failed email is tried again for this long, at most this many times.
RETRY_WITHIN = timedelta(days=2)
MAX_ATTEMPTS = 5
# A follow-up waits this long for the details to be read again, then says "Customer replied".
FOLLOW_UP_WAIT = timedelta(minutes=5)
# A new request with no email this long after arrival (labelling never finished) gets one;
# only requests from the last `MISSED_WITHIN` are looked at.
NEW_REQUEST_WAIT = timedelta(minutes=10)
MISSED_WITHIN = timedelta(hours=1)

# Staff-facing names of the detail fields (`analysis.FIELDS`).
FIELD_NAMES = {
    "vehicle_owner": "vehicle owner",
    "plate": "plate",
    "vehicle_model": "vehicle model",
    "vehicle_type": "car or scooter",
    "start_date": "start date",
    "end_date": "end date",
    "notice_number": "notice number",
}

AdapterFor = Callable[[ChannelAccountRead], ChannelAdapter | None]


def new_request_key(request_id: uuid.UUID) -> str:
    return f"staff-new-request:{request_id}"


def follow_up_key(message_id: uuid.UUID) -> str:
    return f"staff-follow-up:{message_id}"


# Recipients


def list_recipients(
    session: Session, tenant_id: uuid.UUID, adapter_for: AdapterFor | None = None
) -> StaffRecipientsRead:
    """The list, and the mailbox that gets the emails while none is active (the one they
    are sent from, when `adapter_for` says which mailbox has a client)."""
    rows = _recipient_rows(session, tenant_id)
    mailbox = _mailbox(session, tenant_id, adapter_for)
    return StaffRecipientsRead(
        recipients=[StaffRecipientRead.model_validate(row) for row in rows],
        fallback=mailbox.external_id if mailbox else None,
    )


def set_recipients(
    session: Session,
    tenant_id: uuid.UUID,
    items: list[StaffRecipientInput],
    *,
    actor: str,
    adapter_for: AdapterFor | None = None,
) -> StaffRecipientsRead:
    """Replace the list: addresses left out are removed. Commits."""
    wanted: dict[str, StaffRecipientInput] = {}
    for item in items:
        email = str(item.email).strip().lower()
        if email in wanted:
            raise BusinessRuleError(f"{email} is in the list twice.")
        wanted[email] = item
    rows = {row.email: row for row in _recipient_rows(session, tenant_id)}
    for email, row in rows.items():
        if email not in wanted:
            session.delete(row)
    for email, item in wanted.items():
        row = rows.get(email)
        if row is None:
            row = StaffNotificationRecipient(tenant_id=tenant_id, email=email, created_by=actor)
            session.add(row)
        row.label = item.label
        row.active = item.active
    session.flush()
    audit.record(
        tenant_id=tenant_id,
        actor=actor,
        action="set_staff_recipients",
        entity="staff_notification_recipients",
        entity_id=tenant_id,
        changes={
            "active": sorted(e for e, i in wanted.items() if i.active),
            "inactive": sorted(e for e, i in wanted.items() if not i.active),
            "removed": sorted(set(rows) - set(wanted)),
        },
    )
    session.commit()
    return list_recipients(session, tenant_id, adapter_for)


def recipients_for(
    session: Session, tenant_id: uuid.UUID, account: ChannelAccountRead
) -> list[str]:
    """Who gets a staff email now: the active addresses, else the parking mailbox."""
    active = [row.email for row in _recipient_rows(session, tenant_id) if row.active]
    return active or [account.external_id]


def _recipient_rows(session: Session, tenant_id: uuid.UUID) -> list[StaffNotificationRecipient]:
    return list(
        session.scalars(
            select(StaffNotificationRecipient)
            .where(StaffNotificationRecipient.tenant_id == tenant_id)
            .order_by(StaffNotificationRecipient.email)
        )
    )


# Sending


@dataclass(frozen=True)
class Notified:
    notification_id: uuid.UUID
    # `waiting`, `pending`, `sent` or `failed` after this call.
    status: str


def notify(
    session: Session,
    tenant_id: uuid.UUID,
    adapter_for: AdapterFor,
    *,
    event_type: str,
    request_id: uuid.UUID,
    key: str,
    subject: str,
    body: str,
    message_id: uuid.UUID | None = None,
    to: list[str] | None = None,
) -> Notified:
    """Write the staff email for an event (once per key) and send it. A repeat with the same
    key sends nothing new; a row still waiting gets this content. `to` is required for, and
    only for, `FIXED_RECIPIENTS` events: those go to `to`, the others to the staff list.
    Commits."""
    if (event_type in FIXED_RECIPIENTS) != bool(to):
        raise ValueError(f"Recipients are fixed for {FIXED_RECIPIENTS} only, and required.")
    row = _claim(
        session, tenant_id, event_type, request_id, key, message_id, "pending", subject, body, to
    )
    if row.status == "waiting":
        row.subject, row.body, row.status = subject, body, "pending"
        session.commit()
    return _send(session, tenant_id, row.id, adapter_for)


def _claim(
    session: Session,
    tenant_id: uuid.UUID,
    event_type: str,
    request_id: uuid.UUID,
    key: str,
    message_id: uuid.UUID | None,
    status: str,
    subject: str | None = None,
    body: str | None = None,
    to: list[str] | None = None,
) -> StaffNotification:
    """The row for this key; a new one is committed before anything is sent. Fixed
    recipients (`to`) are stored with it, so a retry sends to the same addresses."""
    if event_type not in EVENT_TYPES:
        raise ValueError(f"Unknown staff notification: {event_type}")
    row = _row(session, tenant_id, key, lock=True)
    if row is not None:
        return row
    row = StaffNotification(
        tenant_id=tenant_id,
        event_type=event_type,
        request_id=request_id,
        message_id=message_id,
        idempotency_key=key,
        status=status,
        subject=subject,
        body=body,
        recipients=to,
        attempts=0,
        created_by=SYSTEM_ACTOR,
    )
    session.add(row)
    try:
        session.commit()
    except IntegrityError:
        # Claimed at the same moment by another handler.
        session.rollback()
        row = _row(session, tenant_id, key, lock=True)
        assert row is not None
    return row


def _send(
    session: Session, tenant_id: uuid.UUID, notification_id: uuid.UUID, adapter_for: AdapterFor
) -> Notified:
    row = session.scalar(
        select(StaffNotification)
        .where(StaffNotification.tenant_id == tenant_id, StaffNotification.id == notification_id)
        .with_for_update()
    )
    assert row is not None
    if row.status != "pending":
        session.rollback()
        return Notified(notification_id, row.status)
    account, adapter = _sender(session, tenant_id, adapter_for)
    if account is None or adapter is None:
        session.rollback()
        logger.info("staff email not sent notification=%s reason=no_mailbox", notification_id)
        return Notified(notification_id, "pending")
    if row.event_type in FIXED_RECIPIENTS and row.recipients:
        to = list(row.recipients)
    else:
        to = recipients_for(session, tenant_id, account)
    key, request_id, subject, body = row.idempotency_key, row.request_id, row.subject, row.body
    assert subject is not None and body is not None
    session.commit()  # `send_new` manages its own transactions
    try:
        result = outbound.send_new(
            session,
            account,
            adapter,
            to=to,
            subject=subject,
            body=body,
            idempotency_key=key,
            actor=SYSTEM_ACTOR,
            request_id=request_id,
        )
        status, outbound_id = result.status, result.outbound_id
    except BusinessRuleError as exc:
        logger.warning("staff email not sent notification=%s reason=%s", notification_id, exc)
        status, outbound_id = "failed", None

    row = session.get(StaffNotification, notification_id, with_for_update=True)
    assert row is not None
    row.attempts += 1
    row.recipients = to
    row.outbound_message_id = outbound_id or row.outbound_message_id
    if status == "sent":
        row.status = "sent"
        row.sent_at = row.sent_at or datetime.now(UTC)
    elif row.attempts >= MAX_ATTEMPTS:
        row.status = "failed"
    session.commit()
    logger.info(
        "staff email notification=%s event=%s request=%s status=%s",
        notification_id,
        row.event_type,
        request_id,
        row.status,
    )
    return Notified(notification_id, row.status)


def _row(
    session: Session, tenant_id: uuid.UUID, key: str, *, lock: bool = False
) -> StaffNotification | None:
    query = select(StaffNotification).where(
        StaffNotification.tenant_id == tenant_id, StaffNotification.idempotency_key == key
    )
    if lock:
        query = query.with_for_update()
    return session.scalar(query)


def _mailboxes(session: Session, tenant_id: uuid.UUID) -> list[ChannelAccountRead]:
    """The tenant's active email accounts, oldest first (one parking mailbox in v1)."""
    rows = session.scalars(
        select(ChannelAccount)
        .where(
            ChannelAccount.tenant_id == tenant_id,
            ChannelAccount.channel == "email",
            ChannelAccount.status == "active",
        )
        .order_by(ChannelAccount.created_at)
    )
    return [ChannelAccountRead.model_validate(row) for row in rows]


def _mailbox(
    session: Session, tenant_id: uuid.UUID, adapter_for: AdapterFor | None = None
) -> ChannelAccountRead | None:
    """The mailbox the staff emails are sent from: the first one there is a client for (a
    local database can also hold demo mailboxes nobody signed in to), else the first."""
    accounts = _mailboxes(session, tenant_id)
    if adapter_for is not None:
        for account in accounts:
            if adapter_for(account) is not None:
                return account
    return accounts[0] if accounts else None


def _sender(
    session: Session, tenant_id: uuid.UUID, adapter_for: AdapterFor
) -> tuple[ChannelAccountRead | None, ChannelAdapter | None]:
    account = _mailbox(session, tenant_id, adapter_for)
    return account, adapter_for(account) if account else None


# The events


def notify_new_request(
    session: Session,
    tenant_id: uuid.UUID,
    request_id: uuid.UUID,
    adapter_for: AdapterFor,
    *,
    app_base_url: str | None,
) -> Notified | None:
    """The new-request email, once per request, with the request as it is now."""
    existing = _row(session, tenant_id, new_request_key(request_id))
    if existing is not None:
        session.rollback()
        return _send(session, tenant_id, existing.id, adapter_for)
    request = _request(session, tenant_id, request_id)
    if request is None:
        session.rollback()
        return None
    subject, body = new_request_email(session, request, app_base_url)
    return notify(
        session,
        tenant_id,
        adapter_for,
        event_type=NEW_REQUEST,
        request_id=request_id,
        key=new_request_key(request_id),
        subject=subject,
        body=body,
    )


def new_request_email(
    session: Session, request: Request, app_base_url: str | None
) -> tuple[str, str]:
    number = request.request_number
    stall = stall_guide.STALLS.get(request.status)
    if request.type:
        type_label = replies.type_label(request.type)
    elif request.status == statuses.NOT_LABELLED:
        type_label = "Not labelled"
    else:
        type_label = "Not labelled yet"
    company = _company_name(session, request)
    if stall is not None:
        subject = f"New request #{number} needs staff: {stall.title}"
    else:
        subject = f"New request #{number}: {type_label} ({company})"
    lines = [f"Request #{number} arrived.", "", f"Type: {type_label}", f"Company: {company}"]
    if stall is not None:
        reason = stall.reasons.get(request.status_reason or "", "")
        lines.append(f"Status: {stall.title}. {reason}".rstrip())
    lines += ["", *_summary_lines(request)]
    if stall is not None:
        lines += ["", stall.guide]
    lines += _link(request, app_base_url)
    return subject, "\n".join(lines)


def notify_follow_up(
    session: Session,
    tenant_id: uuid.UUID,
    request_id: uuid.UUID,
    message_id: uuid.UUID,
    adapter_for: AdapterFor,
    *,
    changed: tuple[str, ...] = (),
    app_base_url: str | None,
) -> Notified | None:
    """The one-line follow-up email for a customer message, once per message."""
    request = _request(session, tenant_id, request_id)
    if request is None:
        session.rollback()
        return None
    subject, body = follow_up_email(session, request, changed, app_base_url)
    return notify(
        session,
        tenant_id,
        adapter_for,
        event_type=FOLLOW_UP,
        request_id=request_id,
        key=follow_up_key(message_id),
        subject=subject,
        body=body,
        message_id=message_id,
    )


def wait_for_details(
    session: Session, tenant_id: uuid.UUID, request_id: uuid.UUID, message_id: uuid.UUID
) -> None:
    """Record a follow-up whose details are being read again; the reread fills it, or
    `run_once` sends "Customer replied" after `FOLLOW_UP_WAIT`. Commits."""
    _claim(
        session, tenant_id, FOLLOW_UP, request_id, follow_up_key(message_id), message_id, "waiting"
    )
    session.commit()


def follow_up_email(
    session: Session, request: Request, changed: tuple[str, ...], app_base_url: str | None
) -> tuple[str, str]:
    number = request.request_number
    what = request.type and replies.type_label(request.type) or "Not labelled"
    context = f"request #{number} ({what}, {_company_name(session, request)})"
    if changed:
        names = [FIELD_NAMES.get(f, f) for f in changed]
        listed = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
        line = f"Customer changed the {listed} on {context}."
        subject = f"Request #{number}: customer changed the {listed}"
    else:
        line = f"Customer replied on {context}."
        subject = f"Request #{number}: customer replied"
    return subject, "\n".join([line, *_link(request, app_base_url)])


def _summary_lines(request: Request) -> list[str]:
    if not request.summary and not request.summary_en:
        return ["Summary: none yet (the AI has not read this request)."]
    lines = [f"Summary: {request.summary or request.summary_en}"]
    if request.summary_en and request.summary_en != request.summary:
        lines.append(f"In English: {request.summary_en}")
    return lines


def _company_name(session: Session, request: Request) -> str:
    if request.company_id is None:
        return "sender not matched"
    company = directory.get_company(session, request.tenant_id, request.company_id)
    return company.name if company else "unknown company"


def _link(request: Request, app_base_url: str | None) -> list[str]:
    if not app_base_url:
        return []
    return ["", f"Open the request: {app_base_url.rstrip('/')}/requests?request={request.id}"]


def _request(session: Session, tenant_id: uuid.UUID, request_id: uuid.UUID) -> Request | None:
    return session.scalar(
        select(Request).where(Request.tenant_id == tenant_id, Request.id == request_id)
    )


# Event wiring and retries, until the job queue (#21)


def register(engine: Engine, adapter_for: AdapterFor, settings: Settings) -> Callable[[], None]:
    """Send the staff emails after the request events. Returns a function that
    unsubscribes."""
    base_url = settings.app_base_url

    def in_session(tenant_id: uuid.UUID, work: Callable[[Session], object]) -> None:
        with Session(engine) as session:
            set_tenant(session, tenant_id)
            work(session)

    def on_created(event: events.Event) -> None:
        assert isinstance(event, events.RequestCreated)
        if event.status not in ARRIVAL_STALLS:
            return  # labelling decides when it is sent
        in_session(
            event.tenant_id,
            lambda s: notify_new_request(
                s, event.tenant_id, event.request_id, adapter_for, app_base_url=base_url
            ),
        )

    def on_labelled(event: events.Event) -> None:
        assert isinstance(event, events.RequestLabelled | events.RequestNotLabelled)
        in_session(
            event.tenant_id,
            lambda s: notify_new_request(
                s, event.tenant_id, event.request_id, adapter_for, app_base_url=base_url
            ),
        )

    def on_message_added(event: events.Event) -> None:
        assert isinstance(event, events.RequestMessageAdded)
        if event.direction != "in":
            return

        def work(session: Session) -> None:
            request = _request(session, event.tenant_id, event.request_id)
            if request is None:
                return
            if request.type is None:
                # Nothing to compare: labelling reads it as a new request, if at all.
                notify_follow_up(
                    session,
                    event.tenant_id,
                    event.request_id,
                    event.message_id,
                    adapter_for,
                    app_base_url=base_url,
                )
            else:
                wait_for_details(session, event.tenant_id, event.request_id, event.message_id)

        in_session(event.tenant_id, work)

    def on_details_updated(event: events.Event) -> None:
        assert isinstance(event, events.RequestDetailsUpdated)
        if event.source != "reply" or event.message_id is None:
            return
        message_id = event.message_id
        in_session(
            event.tenant_id,
            lambda s: notify_follow_up(
                s,
                event.tenant_id,
                event.request_id,
                message_id,
                adapter_for,
                changed=event.changed,
                app_base_url=base_url,
            ),
        )

    handlers: list[tuple[type, events.Handler]] = [
        (events.RequestCreated, on_created),
        (events.RequestLabelled, on_labelled),
        (events.RequestNotLabelled, on_labelled),
        (events.RequestMessageAdded, on_message_added),
        (events.RequestDetailsUpdated, on_details_updated),
    ]
    for event_type, handler in handlers:
        events.subscribe(event_type, handler)

    def unsubscribe() -> None:
        for event_type, handler in handlers:
            events.unsubscribe(event_type, handler)

    return unsubscribe


def run_once(
    engine: Engine,
    adapter_for: AdapterFor,
    *,
    app_base_url: str | None,
    now: datetime | None = None,
) -> list[Notified]:
    """One pass over every tenant with a mailbox: send the emails that did not go out,
    follow-ups whose details were never read again, and new requests labelling never
    finished."""
    now = now or datetime.now(UTC)
    with Session(engine) as session:
        accounts = service.list_active_channel_accounts(session)
    done: list[Notified] = []
    seen: set[uuid.UUID] = set()
    for account in accounts:
        if account.tenant_id in seen or account.channel != "email":
            continue
        if adapter_for(account) is None:
            continue
        seen.add(account.tenant_id)
        with Session(engine) as session:
            set_tenant(session, account.tenant_id)
            done += _retry_tenant(session, account.tenant_id, adapter_for, app_base_url, now)
    return done


def _retry_tenant(
    session: Session,
    tenant_id: uuid.UUID,
    adapter_for: AdapterFor,
    app_base_url: str | None,
    now: datetime,
) -> list[Notified]:
    rows = session.execute(
        select(
            StaffNotification.id,
            StaffNotification.status,
            StaffNotification.created_at,
            StaffNotification.request_id,
            StaffNotification.message_id,
        ).where(
            StaffNotification.tenant_id == tenant_id,
            StaffNotification.status.in_(("waiting", "pending")),
            StaffNotification.created_at >= now - RETRY_WITHIN,
        )
    ).all()
    missed = session.scalars(
        select(Request.id).where(
            Request.tenant_id == tenant_id,
            Request.created_at >= now - MISSED_WITHIN,
            Request.created_at <= now - NEW_REQUEST_WAIT,
            ~select(StaffNotification.id)
            .where(
                StaffNotification.tenant_id == tenant_id,
                StaffNotification.request_id == Request.id,
                StaffNotification.event_type == NEW_REQUEST,
            )
            .exists(),
        )
    ).all()
    session.rollback()
    done: list[Notified] = []
    for notification_id, status, created_at, request_id, message_id in rows:
        try:
            if status == "pending":
                result = _send(session, tenant_id, notification_id, adapter_for)
            elif _utc(created_at) <= now - FOLLOW_UP_WAIT and message_id is not None:
                result = notify_follow_up(
                    session,
                    tenant_id,
                    request_id,
                    message_id,
                    adapter_for,
                    app_base_url=app_base_url,
                )
            else:
                continue
        except Exception as exc:
            session.rollback()
            logger.warning(
                "staff email retry failed notification=%s error=%s",
                notification_id,
                type(exc).__name__,
            )
            continue
        if result is not None:
            done.append(result)
    for request_id in missed:
        try:
            result = notify_new_request(
                session, tenant_id, request_id, adapter_for, app_base_url=app_base_url
            )
        except Exception as exc:
            session.rollback()
            logger.warning("staff email failed request=%s error=%s", request_id, type(exc).__name__)
            continue
        if result is not None:
            done.append(result)
    return done


def run_worker(
    engine: Engine, adapter_for: AdapterFor, settings: Settings, *, stop: threading.Event
) -> None:
    """Retry every `reminder_check_interval_seconds` until `stop` is set."""
    while not stop.is_set():
        try:
            run_once(engine, adapter_for, app_base_url=settings.app_base_url)
        except Exception as exc:
            logger.warning("staff email retry pass failed error=%s", type(exc).__name__)
        stop.wait(settings.reminder_check_interval_seconds)


def _utc(value: datetime) -> datetime:
    # SQLite gives naive datetimes back; they are stored as UTC.
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
