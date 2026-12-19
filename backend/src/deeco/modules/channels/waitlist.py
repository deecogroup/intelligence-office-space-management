"""US-08 (#49): no space free, so tell the customer their place in the queue, and tell staff.

The free-space check (`availability.py`) puts the request's vehicles with no space on
Parking's waitlist in the same transaction as its result, one entry each (DC-81), and raises
`WaitlistJoined`. This module then sends, without staff review:

- **the customer**: the fixed "no space, you are #N" email (`templates.waitlist_position`;
  with several vehicles waiting, each one's place, `templates.waitlist_positions`) in their
  language (`vi` or `en`), as a reply in the request's thread. Only the places, never a
  date. A customer already waiting who writes in a new thread gets it on that thread too,
  with their current place (no second entry). Not sent when the AI reply tells them instead
  (its free-space paragraph carries every waiting vehicle's place, `reply_drafts.
  waitlist_position`; `told_in_reply`), so the customer gets one email, not two: a reply
  already sent, or one the automatic reply (DC-41) is about to send;
- **staff**: an English notice with the request number, company, and each vehicle's type
  and queue number, and a link to the request, through the staff notification service
  (`notifications.notify`, US-16 #57) to the tenant's staff recipient list.

Each email has one idempotency key per request and newest entry (`customer_key`,
`staff_key`): a repeat (another check, a retry) never sends twice, and a vehicle that joins
later (a reply adds it) sends both again with every place. `run_once` retries emails that
failed, until the job queue (#21) does it. Nothing is sent once no entry of the request is
in the queue.
"""

import logging
import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from deeco.core.config import Settings
from deeco.core.exceptions import BusinessRuleError
from deeco.core.tenancy import set_tenant
from deeco.modules.channels import (
    analysis,
    events,
    notifications,
    outbound,
    replies,
    request_waitlist,
    service,
    templates,
)
from deeco.modules.channels.adapters import ChannelAdapter
from deeco.modules.channels.analysis import Extracted
from deeco.modules.channels.models import (
    ChannelAccount,
    OutboundMessage,
    ReplyDraft,
    Request,
    RequestMessage,
    RequestWaitlistEntry,
)
from deeco.modules.channels.schemas import ChannelAccountRead
from deeco.modules.directory import service as directory
from deeco.modules.parking import service as parking
from deeco.modules.parking.schemas import WaitlistEntryRead

logger = logging.getLogger("deeco.channels.waitlist")

SYSTEM_ACTOR = service.SYSTEM_ACTOR
# A failed email is tried again by `run_once` for this long, at most this many times.
RETRY_WITHIN = timedelta(days=2)
MAX_ATTEMPTS = 5

AdapterFor = Callable[[ChannelAccountRead], ChannelAdapter | None]


def customer_key(request_id: uuid.UUID, entry_id: uuid.UUID | None = None) -> str:
    """The customer's email for the request's places; with `entry_id`, for the places after
    that entry joined (a vehicle added later). None: the request's first entry."""
    return f"waitlist-joined:{request_id}" + (f":{entry_id}" if entry_id else "")


def staff_key(request_id: uuid.UUID, entry_id: uuid.UUID | None = None) -> str:
    return f"waitlist-staff:{request_id}" + (f":{entry_id}" if entry_id else "")


def queued_entries(
    session: Session, tenant_id: uuid.UUID, request_id: uuid.UUID
) -> tuple[list[WaitlistEntryRead], uuid.UUID | None]:
    """The request's entries still in the queue, oldest link first, and the entry the emails'
    keys name: the newest of them, or None when that is the request's first link (one email
    per request, as before several vehicles could wait)."""
    ids = request_waitlist.entry_ids(session, tenant_id, request_id)
    queued = request_waitlist.active(parking.get_waitlist_entries(session, tenant_id, ids))
    if not queued:
        return [], None
    newest = queued[-1].id
    return queued, None if newest == ids[0] else newest


@dataclass(frozen=True)
class WaitlistNotice:
    request_id: uuid.UUID
    # The first entry's place; `positions` has every waiting vehicle's.
    position: int
    # `outbound.SendResult.status` of each email; the customer's is `in_reply` when the AI
    # reply tells them their place instead.
    customer: str
    staff: str
    positions: tuple[int, ...] = ()


def notify(
    session: Session,
    tenant_id: uuid.UUID,
    request_id: uuid.UUID,
    adapter_for: AdapterFor,
    *,
    app_base_url: str | None,
    auto_send_ai_replies: bool = False,
) -> WaitlistNotice | None:
    """Send the customer's and staff's waitlist emails for a request, each at most once per
    newest entry (`queued_entries`). The customer's is skipped when the AI reply tells them
    their place (`told_in_reply`). None when there is nothing to send: no entry in the
    queue, no customer email to answer, or no client for the mailbox. Commits."""
    request = session.scalar(
        select(Request).where(Request.tenant_id == tenant_id, Request.id == request_id)
    )
    if request is None:
        return None
    queued, key_entry = queued_entries(session, tenant_id, request_id)
    if not queued:
        return None
    entry = queued[0]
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
        return None
    account_row = session.get(ChannelAccount, latest.channel_account_id)
    if account_row is None or account_row.status != "active":
        return None
    account = ChannelAccountRead.model_validate(account_row)
    adapter = adapter_for(account)
    if adapter is None:
        logger.info("waitlist emails not sent request=%s reason=no_mailbox_client", request_id)
        return None
    language = service.reply_language(request.language)
    positions = tuple(e.position or 0 for e in queued)
    if len(queued) == 1:
        email = service.waitlist_email(
            language, position=entry.position or 1, vehicle_type=entry.vehicle_type.value
        )
    else:
        plates = _plate_texts(request)
        email = templates.waitlist_positions(
            language,
            [
                templates.QueuePlace(
                    e.vehicle_type.value,
                    plates.get(e.plate, e.plate) if e.plate else None,
                    e.position or 1,
                )
                for e in queued
            ],
        )
    in_reply = told_in_reply(
        session, tenant_id, request_id, queued, key_entry, auto_send_ai_replies
    )
    if len(queued) == 1:
        subject, body = _staff_email(session, request, entry, app_base_url, in_reply=in_reply)
    else:
        subject, body = _staff_email_several(
            session, request, queued, app_base_url, in_reply=in_reply
        )
    message_id = latest.id
    session.rollback()  # the send path manages its own transactions

    try:
        customer = (
            "in_reply"
            if in_reply
            else outbound.send_reply(
                session,
                account,
                adapter,
                request_id=request_id,
                reply_to_message_id=message_id,
                body=email.body,
                idempotency_key=customer_key(request_id, key_entry),
                actor=SYSTEM_ACTOR,
            ).status
        )
    except BusinessRuleError as exc:
        logger.warning("waitlist email not sent request=%s reason=%s", request_id, exc)
        customer = "failed"
    staff = _notify_staff(
        session,
        account.tenant_id,
        adapter_for,
        request_id,
        subject,
        body,
        customer,
        key=staff_key(request_id, key_entry),
    )
    logger.info(
        "waitlist emails request=%s positions=%s customer=%s staff=%s",
        request_id,
        list(positions),
        customer,
        staff,
    )
    return WaitlistNotice(request_id, positions[0], customer, staff, positions)


def _notify_staff(
    session: Session,
    tenant_id: uuid.UUID,
    adapter_for: AdapterFor,
    request_id: uuid.UUID,
    subject: str,
    body: str,
    customer_status: str,
    *,
    key: str,
) -> str:
    """The staff notice through the staff notification service (US-16 #57), to the staff
    recipient list, once per `key` (`staff_key`). Returns the notification's status."""
    if customer_status not in ("sent", "in_reply"):
        body += (
            "\n\nThe automatic email to the customer has not gone out yet; it is tried again "
            "for two days."
        )
    return notifications.notify(
        session,
        tenant_id,
        adapter_for,
        event_type=notifications.WAITLIST_JOINED,
        request_id=request_id,
        key=key,
        subject=subject,
        body=body,
    ).status


def _plate_texts(request: Request) -> dict[str, str]:
    """The request's plates as the customer wrote them, by normalised plate."""
    extracted = Extracted.model_validate(request.extracted) if request.extracted else None
    return {v.plate.normalized: v.plate.text for v in analysis.vehicle_list(extracted) if v.plate}


def _staff_email_several(
    session: Session,
    request: Request,
    queued: list[WaitlistEntryRead],
    app_base_url: str | None,
    *,
    in_reply: bool = False,
) -> tuple[str, str]:
    """English (internal), for several vehicles waiting: each one's type, plate and queue
    number, and whether the customer was already waiting from another request."""
    number = request.request_number
    company = (
        directory.get_company(session, request.tenant_id, request.company_id)
        if request.company_id
        else None
    )
    company_name = company.name if company else "Unknown company"
    plates = _plate_texts(request)
    lines = [
        f"Not every vehicle of request #{number} ({company_name}) has a free space, so "
        f"{len(queued)} of them are on the waitlist:",
        "",
    ]
    for entry in queued:
        vehicle = replies.VEHICLE_NAMES[entry.vehicle_type.value]["en"]
        plate = plates.get(entry.plate, entry.plate) if entry.plate else "plate not given yet"
        line = f"- {vehicle} ({plate}): number {entry.position}"
        if entry.request_id != request.id:
            first = _request_number(session, request.tenant_id, entry.request_id)
            line += f", already waiting since request #{first}" if first else ", already waiting"
        lines.append(line)
    lines += [
        "",
        "The automatic reply to the customer tells them each vehicle's place in the queue."
        if in_reply
        else "The customer was emailed each vehicle's place in the queue automatically.",
    ]
    if app_base_url:
        lines += ["", f"Open the request: {app_base_url.rstrip('/')}/requests?request={request.id}"]
    subject = f"Waitlist: request #{number} has {len(queued)} vehicles on the waitlist"
    return subject, "\n".join(lines)


def _staff_email(
    session: Session,
    request: Request,
    entry: WaitlistEntryRead,
    app_base_url: str | None,
    *,
    in_reply: bool = False,
) -> tuple[str, str]:
    """English (internal): request number, company, vehicle type, queue number, link."""
    vehicle = replies.VEHICLE_NAMES[entry.vehicle_type.value]["en"]
    number = request.request_number
    company = directory.get_company(session, request.tenant_id, entry.company_id)
    company_name = company.name if company else "Unknown company"
    if entry.request_id == request.id:
        subject = f"Waitlist: request #{number} is number {entry.position} for a {vehicle} space"
        lines = [
            f"No {vehicle} space was free for request #{number} ({company_name}), so the "
            f"customer joined the waitlist as number {entry.position}.",
        ]
    else:
        first = _request_number(session, request.tenant_id, entry.request_id)
        since = f" since request #{first}" if first else ""
        subject = (
            f"Waitlist: request #{number} is already number {entry.position} for a {vehicle} space"
        )
        lines = [
            f"No {vehicle} space was free for request #{number} ({company_name}). The "
            f"customer was already on the waitlist{since}, so no second entry was added. "
            f"They are number {entry.position}.",
        ]
    lines += [
        "",
        "The automatic reply to the customer tells them their place in the queue."
        if in_reply
        else "The customer was emailed their place in the queue automatically.",
    ]
    if app_base_url:
        lines += ["", f"Open the request: {app_base_url.rstrip('/')}/requests?request={request.id}"]
    return subject, "\n".join(lines)


def _request_number(
    session: Session, tenant_id: uuid.UUID, request_id: uuid.UUID | None
) -> int | None:
    if request_id is None:
        return None
    return session.scalar(
        select(Request.request_number).where(
            Request.tenant_id == tenant_id, Request.id == request_id
        )
    )


def told_in_reply(
    session: Session,
    tenant_id: uuid.UUID,
    request_id: uuid.UUID,
    queued: list[WaitlistEntryRead],
    key_entry: uuid.UUID | None,
    auto_send_ai_replies: bool,
) -> bool:
    """The AI reply tells the customer every queued vehicle's place (`queued_entries`): a
    draft with `waitlist_position` that was sent, or (automatic replies on) is current, so
    the automatic reply sends it. With automatic replies off a current draft waits for
    staff, and the fixed email goes out meanwhile, as before. Several entries, or one that
    joined after the first (`key_entry`), count only when the draft was written after the
    newest of them was linked: it read every place then (`availability.waitlist_for_draft`)."""
    statuses = ("sent", "current") if auto_send_ai_replies else ("sent",)
    drafts = list(
        session.scalars(
            select(ReplyDraft.created_at).where(
                ReplyDraft.tenant_id == tenant_id,
                ReplyDraft.request_id == request_id,
                ReplyDraft.waitlist_position.is_not(None),
                ReplyDraft.status.in_(statuses),
            )
        )
    )
    if not drafts:
        return False
    if len(queued) == 1 and key_entry is None:
        return True
    linked = session.scalar(
        select(RequestWaitlistEntry.created_at).where(
            RequestWaitlistEntry.tenant_id == tenant_id,
            RequestWaitlistEntry.request_id == request_id,
            RequestWaitlistEntry.entry_id == queued[-1].id,
        )
    )
    if linked is None:
        return False
    return any(_utc(written) >= _utc(linked) for written in drafts)


def _utc(moment: datetime) -> datetime:
    # SQLite gives naive datetimes back; both columns are written in UTC.
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


# Event wiring and retries, until the job queue (#21)


def register(engine: Engine, adapter_for: AdapterFor, settings: Settings) -> Callable[[], None]:
    """Send the waitlist emails after `WaitlistJoined`. Returns a function that
    unsubscribes."""

    def on_joined(event: events.Event) -> None:
        assert isinstance(event, events.WaitlistJoined)
        with Session(engine) as session:
            set_tenant(session, event.tenant_id)
            notify(
                session,
                event.tenant_id,
                event.request_id,
                adapter_for,
                app_base_url=settings.app_base_url,
                auto_send_ai_replies=settings.auto_send_ai_replies,
            )

    events.subscribe(events.WaitlistJoined, on_joined)

    def unsubscribe() -> None:
        events.unsubscribe(events.WaitlistJoined, on_joined)

    return unsubscribe


def run_once(
    engine: Engine,
    adapter_for: AdapterFor,
    *,
    app_base_url: str | None,
    auto_send_ai_replies: bool = False,
    now: datetime | None = None,
) -> list[WaitlistNotice]:
    """Try again the waitlist emails that did not go out (recent requests only)."""
    now = now or datetime.now(UTC)
    with Session(engine) as session:
        accounts = service.list_active_channel_accounts(session)
    done: list[WaitlistNotice] = []
    seen: set[uuid.UUID] = set()
    for account in accounts:
        if account.tenant_id in seen or adapter_for(account) is None:
            continue
        seen.add(account.tenant_id)
        with Session(engine) as session:
            set_tenant(session, account.tenant_id)
            for request_id in _unsent(session, account.tenant_id, now, auto_send_ai_replies):
                notice = notify(
                    session,
                    account.tenant_id,
                    request_id,
                    adapter_for,
                    app_base_url=app_base_url,
                    auto_send_ai_replies=auto_send_ai_replies,
                )
                if notice is not None:
                    done.append(notice)
    return done


def run_worker(
    engine: Engine, adapter_for: AdapterFor, settings: Settings, *, stop: threading.Event
) -> None:
    """Retry every `reminder_check_interval_seconds` until `stop` is set."""
    while not stop.is_set():
        try:
            run_once(
                engine,
                adapter_for,
                app_base_url=settings.app_base_url,
                auto_send_ai_replies=settings.auto_send_ai_replies,
            )
        except Exception as exc:
            logger.warning("waitlist retry pass failed error=%s", type(exc).__name__)
        stop.wait(settings.reminder_check_interval_seconds)


def _unsent(
    session: Session, tenant_id: uuid.UUID, now: datetime, auto_send_ai_replies: bool
) -> list[uuid.UUID]:
    """Recent requests with entries in the queue whose emails (for their newest entry) are
    not both sent, and not given up. The customer's counts as sent when the AI reply tells
    them their place."""
    request_ids = list(
        session.scalars(
            select(Request.id).where(
                Request.tenant_id == tenant_id,
                Request.updated_at >= now - RETRY_WITHIN,
                Request.id.in_(
                    select(RequestWaitlistEntry.request_id).where(
                        RequestWaitlistEntry.tenant_id == tenant_id
                    )
                ),
            )
        )
    )
    due: dict[uuid.UUID, tuple[str, str]] = {}
    for request_id in request_ids:
        queued, key_entry = queued_entries(session, tenant_id, request_id)
        if not queued:
            continue
        customer = customer_key(request_id, key_entry)
        if told_in_reply(session, tenant_id, request_id, queued, key_entry, auto_send_ai_replies):
            customer = ""
        due[request_id] = (customer, staff_key(request_id, key_entry))
    if not due:
        session.rollback()
        return []
    keys = {key for pair in due.values() for key in pair if key}
    rows = session.execute(
        select(
            OutboundMessage.idempotency_key, OutboundMessage.status, OutboundMessage.attempts
        ).where(
            OutboundMessage.tenant_id == tenant_id,
            OutboundMessage.idempotency_key.in_(list(keys)),
        )
    ).all()
    sent = {key for key, status, _ in rows if status == "sent"} | {""}
    given_up = {key for key, _, attempts in rows if attempts >= MAX_ATTEMPTS}
    session.rollback()
    return [
        request_id
        for request_id, pair in due.items()
        if not set(pair) & given_up and not set(pair) <= sent
    ]
