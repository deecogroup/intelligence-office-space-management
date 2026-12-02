"""US-09 (#50): a freed space is held for the first in the queue; tell the customer and staff.

Parking holds the space (`parking.service.offer_space_to_queue`) and calls
`parking.service.on_hold_changed` after each commit. This module then sends:

- **offered**: the customer's fixed "space held for you" email (`templates.space_held`: the
  vehicle type and the deadline only, in `vi` or `en`) as a reply in their request's thread,
  without staff review; and the staff "offer ready" email (US-16 notification service) with
  links to the Waitlist page and the request;
- **declined** / **expired**: a staff email saying the customer said no or did not answer in
  time, and who the space is held for now (that customer's own "offer ready" follows).

Each email has one idempotency key per hold, so a repeat never sends twice. The listener runs
in the process that committed (the API for staff actions, the worker for the daily pass);
`run_once` sends what is still missing for active holds (a failed send, or an offer made in
a process without a mail client) until the job queue (#21). A hold whose entry has no request
(seed data, or a swap joined without one) gets no email: there is no thread to answer.
"""

import logging
import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.orm import Session

from deeco.core.config import Settings
from deeco.core.exceptions import BusinessRuleError
from deeco.core.tenancy import set_tenant
from deeco.modules.channels import greeting, notifications, outbound, replies, service
from deeco.modules.channels.adapters import ChannelAdapter
from deeco.modules.channels.models import ChannelAccount, Request, RequestMessage
from deeco.modules.channels.schemas import ChannelAccountRead, OfferEmailPreview
from deeco.modules.directory import service as directory
from deeco.modules.parking import service as parking
from deeco.modules.parking.schemas import SpaceHoldRead, VehicleType, WaitlistEntryRead

logger = logging.getLogger("deeco.channels.offers")

SYSTEM_ACTOR = service.SYSTEM_ACTOR

AdapterFor = Callable[[ChannelAccountRead], ChannelAdapter | None]


def customer_key(hold_id: uuid.UUID) -> str:
    return f"offer-held:{hold_id}"


def staff_key(hold_id: uuid.UUID) -> str:
    return f"offer-ready:{hold_id}"


def ended_key(hold_id: uuid.UUID) -> str:
    return f"offer-ended:{hold_id}"


@dataclass(frozen=True)
class OfferNotice:
    hold_id: uuid.UUID
    # `outbound.SendResult.status` / staff notification status, or "skipped".
    customer: str
    staff: str


def preview_offered(
    session: Session, tenant_id: uuid.UUID, request_id: uuid.UUID, vehicle_type: VehicleType
) -> OfferEmailPreview:
    """The "space held for you" email the customer of `request_id` would get if a space of
    `vehicle_type` were offered now (#72: the Waitlist page shows it before staff offer). Same
    template, language and deadline as `notify_offered`; saves and sends nothing."""
    request = service.get_request(session, tenant_id, request_id)
    days = parking.get_settings(session, tenant_id).offer_hold_days
    hold_until = parking.tenant_today() + timedelta(days=days)
    email = service.space_held_email(
        service.reply_language(request.language),
        vehicle_type=VehicleType(vehicle_type).value,
        hold_until=hold_until,
    )
    return OfferEmailPreview(
        to=request.sender_external_id,
        language=email.language,
        # The greeting the send puts in (`outbound.send_reply`), so the preview is the email.
        body=greeting.for_request(session, tenant_id, request_id, email.body),
        hold_until=hold_until,
    )


def notify_offered(
    session: Session,
    tenant_id: uuid.UUID,
    hold_id: uuid.UUID,
    adapter_for: AdapterFor,
    *,
    app_base_url: str | None,
) -> OfferNotice | None:
    """Send the customer's "space held for you" email and the staff "offer ready" email for
    a hold, each at most once. None when there is nothing to send: the hold has ended, its
    entry has no request, or the request has no customer email or mailbox client. Commits."""
    hold = parking.get_hold(session, tenant_id, hold_id)
    if hold.status not in ("offered", "confirmed"):
        return None
    found = _thread(session, tenant_id, hold)
    if found is None:
        return None
    request, entry, account, message_id = found
    adapter = adapter_for(account)
    if adapter is None:
        logger.info("offer emails not sent hold=%s reason=no_mailbox_client", hold_id)
        return None
    deadline = hold.expires_at.astimezone(parking.TENANT_TIME_ZONE).date()
    email = service.space_held_email(
        service.reply_language(request.language),
        vehicle_type=hold.vehicle_type.value,
        hold_until=deadline,
    )
    subject, body = _ready_email(session, request, entry, hold, app_base_url)
    request_id = request.id
    session.rollback()  # the send path manages its own transactions

    try:
        customer = outbound.send_reply(
            session,
            account,
            adapter,
            request_id=request_id,
            reply_to_message_id=message_id,
            body=email.body,
            idempotency_key=customer_key(hold_id),
            actor=SYSTEM_ACTOR,
        ).status
    except BusinessRuleError as exc:
        logger.warning("offer email not sent hold=%s reason=%s", hold_id, exc)
        customer = "failed"
    if customer != "sent":
        body += (
            "\n\nThe automatic email to the customer has not gone out yet; it is tried again. "
            "You can also write to them from the request."
        )
    staff = notifications.notify(
        session,
        tenant_id,
        adapter_for,
        event_type=notifications.OFFER_READY,
        request_id=request_id,
        key=staff_key(hold_id),
        subject=subject,
        body=body,
    ).status
    logger.info("offer emails hold=%s customer=%s staff=%s", hold_id, customer, staff)
    return OfferNotice(hold_id, customer, staff)


def notify_ended(
    session: Session,
    tenant_id: uuid.UUID,
    hold_id: uuid.UUID,
    adapter_for: AdapterFor,
    *,
    app_base_url: str | None,
) -> OfferNotice | None:
    """Tell staff that a customer declined or let the offer expire, and where the space went.
    Once per hold. None when the hold has not ended that way or has no request. Commits."""
    hold = parking.get_hold(session, tenant_id, hold_id)
    if hold.status not in ("declined", "expired") or hold.waitlist_entry_id is None:
        # A space held for a request (US-24) has its own emails (`holds.py`).
        return None
    entry = parking.get_waitlist_entry(session, tenant_id, hold.waitlist_entry_id)
    if entry is None or entry.request_id is None:
        return None
    request = session.scalar(
        select(Request).where(Request.tenant_id == tenant_id, Request.id == entry.request_id)
    )
    if request is None:
        return None
    subject, body = _ended_email(session, request, entry, hold, app_base_url)
    request_id = request.id
    session.rollback()
    staff = notifications.notify(
        session,
        tenant_id,
        adapter_for,
        event_type=notifications.OFFER_ENDED,
        request_id=request_id,
        key=ended_key(hold_id),
        subject=subject,
        body=body,
    ).status
    logger.info("offer ended email hold=%s status=%s staff=%s", hold_id, hold.status, staff)
    return OfferNotice(hold_id, "skipped", staff)


def _thread(
    session: Session, tenant_id: uuid.UUID, hold: SpaceHoldRead
) -> tuple[Request, WaitlistEntryRead, ChannelAccountRead, uuid.UUID] | None:
    """The request the hold's entry came from, its latest customer message and mailbox."""
    if hold.waitlist_entry_id is None:
        # A space held for a request (US-24): `holds.py` writes to the customer.
        return None
    entry = parking.get_waitlist_entry(session, tenant_id, hold.waitlist_entry_id)
    if entry is None or entry.request_id is None:
        logger.info("offer emails not sent hold=%s reason=no_request", hold.id)
        return None
    request = session.scalar(
        select(Request).where(Request.tenant_id == tenant_id, Request.id == entry.request_id)
    )
    if request is None:
        return None
    latest = session.scalar(
        select(RequestMessage)
        .where(
            RequestMessage.tenant_id == tenant_id,
            RequestMessage.request_id == request.id,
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
    return request, entry, ChannelAccountRead.model_validate(account_row), latest.id


def _ready_email(
    session: Session,
    request: Request,
    entry: WaitlistEntryRead,
    hold: SpaceHoldRead,
    app_base_url: str | None,
) -> tuple[str, str]:
    """English (internal): which space, for whom, until when, and what staff do next."""
    vehicle = replies.VEHICLE_NAMES[hold.vehicle_type.value]["en"]
    number = request.request_number
    company = _company(session, request.tenant_id, entry.company_id)
    deadline = hold.expires_at.astimezone(parking.TENANT_TIME_ZONE)
    subject = (
        f"Offer ready: {vehicle} space {hold.space_number} is held for request #{number} "
        f"until {deadline:%d/%m/%Y}"
    )
    lines = [
        f"Space {hold.space_number} (zone {hold.zone_name}) is free from "
        f"{hold.held_from:%d/%m/%Y}. It is held for request #{number} ({company}), first in "
        f"the {vehicle} queue, until the end of {deadline:%d/%m/%Y}.",
        "",
        "The customer was emailed automatically and asked to reply to confirm.",
        'When they say yes, press "They accepted: approve allocation" on the Waitlist page. If '
        'they say no, press "Offer to next in line now". With no answer by then, the space goes '
        "to the next customer by itself.",
    ]
    lines += _links(app_base_url, request.id)
    return subject, "\n".join(lines)


def _ended_email(
    session: Session,
    request: Request,
    entry: WaitlistEntryRead,
    hold: SpaceHoldRead,
    app_base_url: str | None,
) -> tuple[str, str]:
    vehicle = replies.VEHICLE_NAMES[hold.vehicle_type.value]["en"]
    number = request.request_number
    company = _company(session, request.tenant_id, entry.company_id)
    if hold.status == "declined":
        subject = f"Offer declined: request #{number} gave up {vehicle} space {hold.space_number}"
        first = (
            f"Request #{number} ({company}) will not take space {hold.space_number}: "
            f"{hold.status_reason}. They left the waitlist."
        )
    else:
        deadline = hold.expires_at.astimezone(parking.TENANT_TIME_ZONE)
        subject = f"Offer expired: request #{number} did not confirm space {hold.space_number}"
        first = (
            f"Request #{number} ({company}) did not confirm space {hold.space_number} by the end "
            f"of {deadline:%d/%m/%Y}. They left the waitlist."
        )
    nxt = next(
        (h for h in parking.list_holds(session, request.tenant_id) if h.space_id == hold.space_id),
        None,
    )
    if nxt is None:
        after = "Nobody else is waiting, so the space is free again."
    else:
        after = (
            f"The space is now held for the next in line until the end of "
            f"{nxt.expires_at.astimezone(parking.TENANT_TIME_ZONE):%d/%m/%Y}; a separate "
            "email names them."
        )
    lines = [first, "", after, *_links(app_base_url, request.id)]
    return subject, "\n".join(lines)


def _company(session: Session, tenant_id: uuid.UUID, company_id: uuid.UUID) -> str:
    company = directory.get_company(session, tenant_id, company_id)
    return company.name if company else "Unknown company"


def _links(app_base_url: str | None, request_id: uuid.UUID) -> list[str]:
    if not app_base_url:
        return []
    base = app_base_url.rstrip("/")
    return ["", f"Waitlist: {base}/waitlist", f"The request: {base}/requests?request={request_id}"]


# Event wiring and retries, until the job queue (#21)


def register(engine: Engine, adapter_for: AdapterFor, settings: Settings) -> Callable[[], None]:
    """Send the offer emails after Parking commits a hold change. Returns a function that
    unsubscribes."""

    def on_hold_changed(
        bind: Engine | Connection, tenant_id: uuid.UUID, hold_id: uuid.UUID, status: str
    ) -> None:
        handler = {"offered": notify_offered, "declined": notify_ended, "expired": notify_ended}
        send = handler.get(status)
        if send is None:
            return
        with Session(engine) as session:
            set_tenant(session, tenant_id)
            send(session, tenant_id, hold_id, adapter_for, app_base_url=settings.app_base_url)

    return parking.on_hold_changed(on_hold_changed)


def run_once(
    engine: Engine, adapter_for: AdapterFor, *, app_base_url: str | None
) -> list[OfferNotice]:
    """Send what is still missing for active holds (idempotent: sent emails are not sent
    again)."""
    with Session(engine) as session:
        accounts = service.list_active_channel_accounts(session)
    done: list[OfferNotice] = []
    seen: set[uuid.UUID] = set()
    for account in accounts:
        if account.tenant_id in seen or adapter_for(account) is None:
            continue
        seen.add(account.tenant_id)
        with Session(engine) as session:
            set_tenant(session, account.tenant_id)
            holds = parking.list_holds(session, account.tenant_id)
            for hold in holds:
                notice = notify_offered(
                    session, account.tenant_id, hold.id, adapter_for, app_base_url=app_base_url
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
            run_once(engine, adapter_for, app_base_url=settings.app_base_url)
        except Exception as exc:
            logger.warning("offer email pass failed error=%s", type(exc).__name__)
        stop.wait(settings.reminder_check_interval_seconds)
