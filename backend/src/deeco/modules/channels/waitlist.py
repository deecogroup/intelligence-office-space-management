"""US-08 (#49): no space free, so tell the customer their place in the queue, and tell staff.

The free-space check (`availability.py`) puts the customer on Parking's waitlist in the
same transaction as its result and raises `WaitlistJoined`. This module then sends, without
staff review:

- **the customer**: the fixed "no space, you are #N" email (`templates.waitlist_position`)
  in their language (`vi` or `en`), as a reply in the request's thread. Only the position,
  never a date. A customer already waiting who writes in a new thread gets it on that
  thread too, with their current place (no second entry). Not sent when the AI reply tells
  them instead (its free-space paragraph carries the place, `reply_drafts.
  waitlist_position`), so the customer gets one email, not two: a reply already sent, or
  one the automatic reply (DC-41) is about to send;
- **staff**: an English notice with the request number, company, vehicle type and queue
  number, and a link to the request, through the staff notification service
  (`notifications.notify`, US-16 #57) to the tenant's staff recipient list.

When a queued request with a held space (US-09) later asks for several vehicles, the entry
is kept and staff get one more English notice (`notify_several`, once per entry): approve the
vehicle on the held space and leave the others for later.

Each email has one idempotency key per request, so a repeat (another check, a retry) never
sends twice. `run_once` retries emails that failed, until the job queue (#21) does it.
Nothing is sent once the entry has left the queue.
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
from deeco.modules.channels import analysis, events, notifications, outbound, replies, service
from deeco.modules.channels.adapters import ChannelAdapter
from deeco.modules.channels.analysis import Extracted
from deeco.modules.channels.models import (
    ChannelAccount,
    OutboundMessage,
    ReplyDraft,
    Request,
    RequestMessage,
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


def customer_key(request_id: uuid.UUID) -> str:
    return f"waitlist-joined:{request_id}"


def staff_key(request_id: uuid.UUID) -> str:
    return f"waitlist-staff:{request_id}"


def several_key(entry_id: uuid.UUID) -> str:
    return f"waitlist-several:{entry_id}"


@dataclass(frozen=True)
class WaitlistNotice:
    request_id: uuid.UUID
    position: int
    # `outbound.SendResult.status` of each email; the customer's is `in_reply` when the AI
    # reply tells them their place instead.
    customer: str
    staff: str


def notify(
    session: Session,
    tenant_id: uuid.UUID,
    request_id: uuid.UUID,
    adapter_for: AdapterFor,
    *,
    app_base_url: str | None,
    auto_send_ai_replies: bool = False,
) -> WaitlistNotice | None:
    """Send the customer's and staff's waitlist emails for a request, each at most once.
    The customer's is skipped when the AI reply tells them their place (`_told_in_reply`).
    None when there is nothing to send: no entry, the entry left the queue, no customer
    email to answer, or no client for the mailbox. Commits."""
    request = session.scalar(
        select(Request).where(Request.tenant_id == tenant_id, Request.id == request_id)
    )
    if request is None or request.waitlist_entry_id is None:
        return None
    entry = parking.get_waitlist_entry(session, tenant_id, request.waitlist_entry_id)
    if entry is None or entry.position is None:
        return None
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
    email = service.waitlist_email(
        service.reply_language(request.language),
        position=entry.position,
        vehicle_type=entry.vehicle_type.value,
    )
    in_reply = _told_in_reply(session, tenant_id, request_id, auto_send_ai_replies)
    subject, body = _staff_email(session, request, entry, app_base_url, in_reply=in_reply)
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
                idempotency_key=customer_key(request_id),
                actor=SYSTEM_ACTOR,
            ).status
        )
    except BusinessRuleError as exc:
        logger.warning("waitlist email not sent request=%s reason=%s", request_id, exc)
        customer = "failed"
    staff = _notify_staff(
        session, account.tenant_id, adapter_for, request_id, subject, body, customer
    )
    logger.info(
        "waitlist emails request=%s position=%s customer=%s staff=%s",
        request_id,
        entry.position,
        customer,
        staff,
    )
    return WaitlistNotice(request_id, entry.position, customer, staff)


def _notify_staff(
    session: Session,
    tenant_id: uuid.UUID,
    adapter_for: AdapterFor,
    request_id: uuid.UUID,
    subject: str,
    body: str,
    customer_status: str,
) -> str:
    """The staff notice through the staff notification service (US-16 #57), to the staff
    recipient list, once per request (`staff_key`). Returns the notification's status."""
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
        key=staff_key(request_id),
        subject=subject,
        body=body,
    ).status


def notify_several(
    session: Session,
    tenant_id: uuid.UUID,
    request_id: uuid.UUID,
    adapter_for: AdapterFor,
    *,
    app_base_url: str | None,
) -> str | None:
    """Tell staff that a request on the waitlist now asks for several vehicles while a space
    is held for its entry: approve that vehicle and leave the others for later. Once per
    entry (`several_key`). None when that is no longer so (the entry left the queue, the
    hold ended, or the request is back to one vehicle). Returns the notification's status.
    Commits."""
    found = _held_for_several(session, tenant_id, request_id)
    if found is None:
        return None
    request, entry, space, vehicles = found
    vehicle = replies.VEHICLE_NAMES[entry.vehicle_type.value]["en"]
    company = (
        directory.get_company(session, tenant_id, request.company_id)
        if request.company_id
        else None
    )
    company_name = company.name if company else "Unknown company"
    number = request.request_number
    lines = [
        f"Request #{number} ({company_name}) now asks for {vehicles} vehicles. It was on the "
        f"waitlist for one {vehicle} space (number {entry.position}), and space {space} is "
        "held for it, so it stays on the waitlist and the space stays held.",
        "",
        "On the approve screen, approve the vehicle on the held space and leave the others "
        "for later, or talk to the customer first.",
    ]
    if app_base_url:
        lines += ["", f"Open the request: {app_base_url.rstrip('/')}/requests?request={request.id}"]
    status = notifications.notify(
        session,
        tenant_id,
        adapter_for,
        event_type=notifications.WAITLIST_SEVERAL,
        request_id=request_id,
        key=several_key(entry.id),
        subject=f"Waitlist: request #{number} now asks for {vehicles} vehicles",
        body="\n".join(lines),
    ).status
    logger.info("waitlist several notice request=%s status=%s", request_id, status)
    return status


def _held_for_several(
    session: Session, tenant_id: uuid.UUID, request_id: uuid.UUID
) -> tuple[Request, WaitlistEntryRead, str, int] | None:
    """The request, its queued entry, the held space's number and how many vehicles it asks
    for, when it asks for several and a space is held for the entry."""
    request = session.scalar(
        select(Request).where(Request.tenant_id == tenant_id, Request.id == request_id)
    )
    if request is None or request.waitlist_entry_id is None or not request.extracted:
        return None
    wanted = analysis.requested_vehicles(Extracted.model_validate(request.extracted))
    vehicles = sum(count for _, count in wanted)
    if vehicles < 2:
        return None
    entry = parking.get_waitlist_entry(session, tenant_id, request.waitlist_entry_id)
    if entry is None or entry.position is None:
        return None
    hold = parking.get_entry_hold(session, tenant_id, entry.id)
    if hold is None:
        return None
    return request, entry, hold.space_number, vehicles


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


def _told_in_reply(
    session: Session, tenant_id: uuid.UUID, request_id: uuid.UUID, auto_send_ai_replies: bool
) -> bool:
    """The AI reply tells the customer their place in the queue: a draft with
    `waitlist_position` that was sent, or (automatic replies on) is current, so the
    automatic reply sends it. With automatic replies off a current draft waits for staff,
    and the fixed email goes out meanwhile, as before."""
    statuses = ("sent", "current") if auto_send_ai_replies else ("sent",)
    return (
        session.scalar(
            select(ReplyDraft.id)
            .where(
                ReplyDraft.tenant_id == tenant_id,
                ReplyDraft.request_id == request_id,
                ReplyDraft.waitlist_position.is_not(None),
                ReplyDraft.status.in_(statuses),
            )
            .limit(1)
        )
        is not None
    )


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

    def on_several(event: events.Event) -> None:
        assert isinstance(event, events.WaitlistSeveral)
        with Session(engine) as session:
            set_tenant(session, event.tenant_id)
            notify_several(
                session,
                event.tenant_id,
                event.request_id,
                adapter_for,
                app_base_url=settings.app_base_url,
            )

    events.subscribe(events.WaitlistJoined, on_joined)
    events.subscribe(events.WaitlistSeveral, on_several)

    def unsubscribe() -> None:
        events.unsubscribe(events.WaitlistJoined, on_joined)
        events.unsubscribe(events.WaitlistSeveral, on_several)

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
            # A notice the event did not send (a staff check in the API, or a failed send).
            for request_id in _several_unsent(session, account.tenant_id, now):
                notify_several(
                    session, account.tenant_id, request_id, adapter_for, app_base_url=app_base_url
                )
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
    """Recent requests on the waitlist whose emails are not both sent, and not given up. The
    customer's counts as sent when the AI reply tells them their place."""
    request_ids = list(
        session.scalars(
            select(Request.id).where(
                Request.tenant_id == tenant_id,
                Request.waitlist_entry_id.is_not(None),
                Request.updated_at >= now - RETRY_WITHIN,
            )
        )
    )
    if not request_ids:
        return []
    keys = {key: rid for rid in request_ids for key in (customer_key(rid), staff_key(rid))}
    rows = session.execute(
        select(
            OutboundMessage.idempotency_key, OutboundMessage.status, OutboundMessage.attempts
        ).where(
            OutboundMessage.tenant_id == tenant_id,
            OutboundMessage.idempotency_key.in_(list(keys)),
        )
    ).all()
    sent = {key for key, status, _ in rows if status == "sent"}
    sent |= {
        customer_key(rid)
        for rid in request_ids
        if _told_in_reply(session, tenant_id, rid, auto_send_ai_replies)
    }
    given_up = {keys[key] for key, status, attempts in rows if attempts >= MAX_ATTEMPTS}
    session.rollback()
    return [
        rid
        for rid in request_ids
        if rid not in given_up and not {customer_key(rid), staff_key(rid)} <= sent
    ]


def _several_unsent(session: Session, tenant_id: uuid.UUID, now: datetime) -> list[uuid.UUID]:
    """Recent requests on the waitlist with a held space that now ask for several vehicles,
    whose staff notice is not sent and not given up."""
    request_ids = list(
        session.scalars(
            select(Request.id).where(
                Request.tenant_id == tenant_id,
                Request.waitlist_entry_id.is_not(None),
                Request.updated_at >= now - RETRY_WITHIN,
            )
        )
    )
    due: dict[str, uuid.UUID] = {}
    for request_id in request_ids:
        found = _held_for_several(session, tenant_id, request_id)
        if found is not None:
            due[several_key(found[1].id)] = request_id
    if not due:
        session.rollback()
        return []
    rows = session.execute(
        select(
            OutboundMessage.idempotency_key, OutboundMessage.status, OutboundMessage.attempts
        ).where(
            OutboundMessage.tenant_id == tenant_id,
            OutboundMessage.idempotency_key.in_(list(due)),
        )
    ).all()
    done = {key for key, status, attempts in rows if status == "sent" or attempts >= MAX_ATTEMPTS}
    session.rollback()
    return [request_id for key, request_id in due.items() if key not in done]
