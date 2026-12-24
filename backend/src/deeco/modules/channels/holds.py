"""US-24 (#70), one reply (DC-41, 22 Dec 2026): hold the spaces while staff review.

When a New space request has every detail it needs, there are free spaces for every vehicle
and the company's lease has room, code holds one free space per vehicle in Parking
(`parking.hold_spaces_for_request`) while the automatic reply is drafted (`drafting.py`).
BeBee asked for as few replies as possible and no confirmation from the customer: the hold
is confirmed by code at once (`place`) and waits for staff to approve or close the request,
for 2 working days (DC-100, `service.hold_times`). After 1 working day staff get a reminder;
at the end the worker pass releases the spaces and tells staff, the request stays open and
the customer gets no email (`end_unapproved`). That reply (instruction `confirm_hold`) carries
`{{hold_details}}`, written here by code: the request is being reviewed by BeBee staff, the
monthly fee from the billing rate cards (and the first month when it is half), and that the
customer collects the parking card at the staff room after a time 3 working hours from now
(`working_hours.py`; the email gives the time only, not the "3 working hours"). Once it is
sent the request is `needs_review`, with staff. No reminder, release or approval email
goes to the customer.

Holds placed before that change wait for the customer's answer (`read_answer`, `confirm`,
`release`) and, unconfirmed, still get the reminder and the release email from the worker
pass (`run_once`) until they end.

No hold when anything is missing or unsure: the request follows the earlier flow (US-05).
When only the free spaces or the lease room are missing, the reply still gives the price
(`quote`, instruction `confirm_price`), without the card time (DC-100).
"""

import logging
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.orm import Session

from deeco.core import audit
from deeco.core.config import Settings
from deeco.core.exceptions import BusinessRuleError, NotFoundError
from deeco.core.tenancy import set_tenant
from deeco.modules.billing import service as billing
from deeco.modules.channels import (
    analysis,
    availability,
    llm,
    notifications,
    outbound,
    replies,
    service,
    statuses,
    templates,
    working_hours,
)
from deeco.modules.channels.adapters import ChannelAdapter
from deeco.modules.channels.analysis import Extracted
from deeco.modules.channels.models import ChannelAccount, OutboundMessage, Request, RequestMessage
from deeco.modules.channels.replies import ReplyLanguage
from deeco.modules.channels.schemas import ChannelAccountRead, RequestRead
from deeco.modules.directory import service as directory
from deeco.modules.parking import service as parking
from deeco.modules.parking.schemas import SpaceHoldRead

logger = logging.getLogger("deeco.channels.holds")

SYSTEM_ACTOR = service.SYSTEM_ACTOR
HELD_TYPE = "new_space"
HOLD_WORKING_HOURS = service.HOLD_WORKING_HOURS
# DC-41: the customer collects the card at the staff room this many working hours after
# the reply.
CARD_READY_WORKING_HOURS = service.CARD_READY_WORKING_HOURS
AI_ANSWERER = "ai"
# Why a hold ended by itself (DC-100), in the audit and on the hold.
NOT_APPROVED_REASON = "Not approved within 2 working days."

AdapterFor = Callable[[ChannelAccountRead], ChannelAdapter | None]


def reminder_key(request_id: uuid.UUID, expires_at: datetime) -> str:
    return f"hold-reminder:{request_id}:{expires_at.astimezone(UTC):%Y%m%dT%H%M}"


def released_key(request_id: uuid.UUID, expires_at: datetime) -> str:
    return f"hold-released:{request_id}:{expires_at.astimezone(UTC):%Y%m%dT%H%M}"


def staff_reminder_key(request_id: uuid.UUID, ends_at: datetime) -> str:
    return f"hold-staff-reminder:{request_id}:{ends_at.astimezone(UTC):%Y%m%dT%H%M%S}"


def staff_released_key(request_id: uuid.UUID, ends_at: datetime) -> str:
    return f"hold-staff-released:{request_id}:{ends_at.astimezone(UTC):%Y%m%dT%H%M%S}"


# The plan and the paragraph


@dataclass(frozen=True)
class Price:
    """One vehicle type's fee per space, in whole VND, from the billing rate cards."""

    vehicle_type: str
    count: int
    monthly: int
    monthly_vat: int
    # The first month: `full` or `half` (`parking.first_month_basis`), and its fee.
    first_basis: str
    first: int
    first_vat: int


@dataclass(frozen=True)
class HoldPlan:
    wanted: list[tuple[str, int]]
    start: date
    prices: list[Price]
    # When the hold ends and when the card is ready; both None when nothing is held (`quote`).
    expires_at: datetime | None = None
    card_ready_at: datetime | None = None
    # (vehicle type, spaces asked for, spaces left) for each type the request takes past the
    # company's lease limit: the reply tells the customer (DC-100).
    over_limit: tuple[tuple[str, int, int], ...] = ()


def plan(
    session: Session,
    tenant_id: uuid.UUID,
    request: Request,
    extracted: Extracted | None,
    *,
    now: datetime | None = None,
    found: list | None = None,
) -> HoldPlan | None:
    """What to hold for the request now, or None when it should not be held: not a New
    space request, sender not matched, details missing or unsure, already held or approved,
    not enough free spaces or lease room for every vehicle, or no rate card for the fee.
    `found` is `availability.free_spaces` when the caller has it already. Reads only."""
    if request.member_id is None or request.company_id is None:
        return None
    priced = quote(session, tenant_id, request, extracted)
    if priced is None:
        return None
    assert extracted is not None
    if parking.get_request_holds(session, tenant_id, request.id):
        return None
    if parking.list_request_allocations(session, tenant_id, request.id):
        return None
    if found is None:
        found, _ = availability.free_spaces(session, tenant_id, extracted, request.company_id)
    for vehicle_type, count, free, use in found:
        if free < count or (use is not None and use.room < count):
            logger.info(
                "no hold: request=%s vehicle_type=%s wanted=%s free=%s lease_room=%s",
                request.id,
                vehicle_type,
                count,
                free,
                use.room if use is not None else None,
            )
            return None
    times = service.hold_times(now or datetime.now(UTC))
    return replace(priced, expires_at=times.ends_at, card_ready_at=times.card_ready_at)


def quote(
    session: Session,
    tenant_id: uuid.UUID,
    request: Request,
    extracted: Extracted | None,
    *,
    found: list | None = None,
) -> HoldPlan | None:
    """DC-100: the price of what a New space request asks for, whether or not spaces can be
    held; None when details are missing or unsure, or there is no rate card. `found`
    (`availability.free_spaces`) gives the types past the company's lease limit. Reads only."""
    if request.type != HELD_TYPE:
        return None
    if extracted is None or analysis.needs_asking(extracted, request.type):
        return None
    if analysis.ambiguous_start(extracted) is not None or extracted.duplicate_plates:
        return None
    start_value = extracted.start_date
    if start_value is None or start_value.value is None or start_value.ambiguous:
        return None
    wanted = analysis.requested_vehicles(extracted)
    if not wanted:
        return None
    start = max(start_value.value, parking.tenant_today())
    prices = _prices(session, tenant_id, wanted, start)
    if prices is None:
        return None
    over_limit = tuple(
        (vehicle_type, count, use.room)
        for vehicle_type, count, _free, use in found or []
        if use is not None and use.room < count
    )
    return HoldPlan(wanted=wanted, start=start, prices=prices, over_limit=over_limit)


def plan_from_held(
    session: Session, tenant_id: uuid.UUID, held: list[SpaceHoldRead]
) -> HoldPlan | None:
    """The plan of spaces already held (a draft written again for staff, in another
    language), or None when no rate card gives the fee any more."""
    if not held:
        return None
    wanted = _counts(held)
    start = min(h.held_from for h in held)
    prices = _prices(session, tenant_id, wanted, start)
    if prices is None:
        return None
    times = service.hold_times(_held_since(held))
    return HoldPlan(
        wanted=wanted,
        start=start,
        prices=prices,
        expires_at=times.ends_at,
        card_ready_at=times.card_ready_at,
    )


def _prices(
    session: Session, tenant_id: uuid.UUID, wanted: list[tuple[str, int]], start: date
) -> list[Price] | None:
    rates = {
        (r.vehicle_type, r.billing_unit): r.amount
        for r in billing.list_rate_cards(session, tenant_id)
    }
    basis = parking.first_month_basis(start)
    prices = []
    for vehicle_type, count in wanted:
        monthly = rates.get((vehicle_type, "full_month"))
        first = monthly if basis == "full" else rates.get((vehicle_type, "half_month"))
        if monthly is None or first is None:
            logger.info("no price: rate card missing vehicle_type=%s basis=%s", vehicle_type, basis)
            return None
        _, monthly_vat, _ = billing.calculate_line(Decimal(monthly))
        _, first_vat, _ = billing.calculate_line(Decimal(first))
        prices.append(
            Price(
                vehicle_type=vehicle_type,
                count=count,
                monthly=int(monthly),
                monthly_vat=int(monthly_vat),
                first_basis=basis,
                first=int(first),
                first_vat=int(first_vat),
            )
        )
    return prices


def details(hold: HoldPlan, language: ReplyLanguage) -> str:
    """`{{hold_details}}`: every word and value written by code, in the reply language.

    DC-41 (one reply): the request is with BeBee staff, the price, and when to collect the
    card at the staff room (`hold.card_ready_at`, 3 working hours after the reply; the text
    gives the time only; left out when no space is held, DC-100). Past the company's lease
    limit, how many spaces it has left (`hold.over_limit`, DC-100). No confirmation is
    asked for. DC-71: one point per paragraph, the totals, the first month
    and the card time in bold (`rich_text`), "space" or "spaces"
    by how many."""
    vnd = replies.format_vnd
    spaces = replies.spaces_text(hold.wanted, language)
    start = replies.format_date(hold.start)
    ready = working_hours.format_local(hold.card_ready_at, language) if hold.card_ready_at else None
    several = sum(count for _, count in hold.wanted) > 1
    paragraphs: list[str] = []
    if language == "vi":
        paragraphs.append(
            f"Yêu cầu đăng ký **{spaces}** từ ngày {start} của Quý khách đang được nhân viên "
            "BeBee xem xét."
        )
        paragraphs += [_over_limit_line(*item, language) for item in hold.over_limit]
        fees = ["Phí gửi xe hằng tháng cho mỗi chỗ (đã cộng VAT 10%):"]
        for p in hold.prices:
            name = replies.VEHICLE_NAMES[p.vehicle_type]["vi"].capitalize()
            fees.append(
                f"- {name}: {vnd(p.monthly, 'vi')} + VAT {vnd(p.monthly_vat, 'vi')} = "
                f"**{vnd(p.monthly + p.monthly_vat, 'vi')}/tháng**"
            )
        paragraphs.append("\n".join(fees))
        if hold.prices[0].first_basis == "half":
            firsts = ["Tháng đầu tiên được tính nửa tháng vì ngày bắt đầu từ ngày 15 trở đi:"]
            for p in hold.prices:
                name = replies.VEHICLE_NAMES[p.vehicle_type]["vi"].capitalize()
                firsts.append(
                    f"- {name}: {vnd(p.first, 'vi')} + VAT {vnd(p.first_vat, 'vi')} = "
                    f"**{vnd(p.first + p.first_vat, 'vi')}**"
                )
            paragraphs.append("\n".join(firsts))
        if ready:
            paragraphs.append(
                f"Kính mời Quý khách đến phòng nhân viên BeBee để nhận thẻ gửi xe sau **{ready}**."
            )
    else:
        paragraphs.append(
            f"Your request for **{spaces}** from {start} is now being reviewed by BeBee staff."
        )
        paragraphs += [_over_limit_line(*item, language) for item in hold.over_limit]
        fees = ["Monthly fee per space (10% VAT added):"]
        for p in hold.prices:
            name = replies.VEHICLE_NAMES[p.vehicle_type]["en"].capitalize()
            fees.append(
                f"- {name}: {vnd(p.monthly, 'en')} + VAT {vnd(p.monthly_vat, 'en')} = "
                f"**{vnd(p.monthly + p.monthly_vat, 'en')} per month**"
            )
        paragraphs.append("\n".join(fees))
        if hold.prices[0].first_basis == "half":
            starts = "the spaces start" if several else "the space starts"
            firsts = [
                f"The first month is billed as half a month, as {starts} on or after the 15th:"
            ]
            for p in hold.prices:
                name = replies.VEHICLE_NAMES[p.vehicle_type]["en"].capitalize()
                firsts.append(
                    f"- {name}: {vnd(p.first, 'en')} + VAT {vnd(p.first_vat, 'en')} = "
                    f"**{vnd(p.first + p.first_vat, 'en')}**"
                )
            paragraphs.append("\n".join(firsts))
        if ready:
            cards = "parking cards" if several else "parking card"
            paragraphs.append(
                f"Please come to the BeBee staff room to collect your {cards} after **{ready}**."
            )
    return "\n\n".join(paragraphs)


def _over_limit_line(vehicle_type: str, asked: int, left: int, language: ReplyLanguage) -> str:
    """How many spaces of the type the company can still register, held ones counted as used."""
    name = replies.VEHICLE_NAMES[vehicle_type][language]
    spaces = replies.spaces_text([(vehicle_type, left)], language)
    if language == "vi":
        if left == 0:
            return f"Theo hợp đồng, công ty của Quý khách hiện **không còn chỗ {name}** nào."
        return (
            f"Theo hợp đồng, công ty của Quý khách hiện chỉ còn **{spaces}**, trong khi yêu cầu "
            f"là {asked} chỗ."
        )
    if left == 0:
        return f"Under its lease, your company currently has **no {name} spaces left**."
    return (
        f"Under its lease, your company currently has only **{spaces} left**, and this request "
        f"is for {asked}."
    )


def place(
    session: Session, request: Request, hold: HoldPlan, *, actor: str = SYSTEM_ACTOR
) -> list[SpaceHoldRead]:
    """Hold the spaces in Parking, confirmed at once (DC-41: the customer is not asked to
    confirm); it waits for staff until `hold.expires_at` (`end_unapproved`). Flushes; the caller
    commits with the draft. Raises `BusinessRuleError` when Parking can no longer hold
    them."""
    assert request.company_id is not None and hold.expires_at is not None
    held = parking.hold_spaces_for_request(
        session,
        request.tenant_id,
        request_id=request.id,
        company_id=request.company_id,
        wanted=list(hold.wanted),
        held_from=hold.start,
        expires_at=hold.expires_at,
        actor=actor,
    )
    audit.record(
        tenant_id=request.tenant_id,
        actor=actor,
        action="hold_spaces",
        entity="request",
        entity_id=request.id,
        changes={
            "hold_ids": [h.id for h in held],
            "spaces": [h.space_number for h in held],
            "expires_at": hold.expires_at,
        },
    )
    # Confirmed by code, not by the customer: approval is no longer blocked.
    _store_answer(session, request, "confirm", actor, None)
    return parking.get_request_holds(session, request.tenant_id, request.id)


# The customer's answer


def read_answer(
    session: Session,
    tenant_id: uuid.UUID,
    request_id: uuid.UUID,
    *,
    settings: Settings,
    transport: llm.Transport | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> str | None:
    """Read the latest customer email on a held request as `confirm`, `decline` or
    `unclear`, once per email, and store it. `confirm` confirms the hold in Parking.
    Returns the answer, or None when there is nothing to read (no active hold, no email
    after the hold, already read, or already confirmed). Commits."""
    request = _request(session, tenant_id, request_id)
    held = parking.get_request_holds(session, tenant_id, request_id)
    if not held or request.hold_answer == "confirm":
        session.rollback()
        return None
    since = (
        min(h.created_at for h in held if h.created_at) if any(h.created_at for h in held) else None
    )
    message = session.scalar(
        select(RequestMessage)
        .where(
            RequestMessage.tenant_id == tenant_id,
            RequestMessage.request_id == request_id,
            RequestMessage.direction == "in",
            RequestMessage.has_text.is_(True),
            *([RequestMessage.received_at > since] if since else []),
        )
        .order_by(RequestMessage.received_at.desc(), RequestMessage.created_at.desc())
        .limit(1)
    )
    if message is None or message.id == request.hold_answer_message_id:
        session.rollback()
        return None
    try:
        answer = llm.read_hold_answer(
            session,
            llm.LlmContext(tenant_id=tenant_id, request_id=request_id, message_id=message.id),
            subject=message.subject,
            body=message.body_text or "",
            settings=settings,
            transport=transport,
            sleep=sleep,
        )
    except llm.LlmError as exc:
        # The call row is kept; staff read the reply and mark the answer themselves.
        session.commit()
        logger.warning("hold answer not read request=%s reason=%s", request_id, exc.reason)
        return None
    request = _request(session, tenant_id, request_id, lock=True)
    if request.hold_answer == "confirm":
        # Staff confirmed while the AI was reading.
        session.commit()
        return None
    _store_answer(session, request, answer, AI_ANSWERER, message.id)
    session.commit()
    logger.info("hold answer read request=%s answer=%s", request_id, answer)
    return answer


def confirm(
    session: Session, tenant_id: uuid.UUID, request_id: uuid.UUID, *, actor: str
) -> RequestRead:
    """Staff mark that the customer confirmed (for example by phone): the hold no longer
    ends and approval is no longer blocked. Commits."""
    request = _request(session, tenant_id, request_id, lock=True)
    if not parking.get_request_holds(session, tenant_id, request_id):
        session.rollback()
        raise BusinessRuleError("No spaces are held for this request.")
    _store_answer(session, request, "confirm", actor, None)
    service.mark_staff_action(session, tenant_id, request_id)
    session.commit()
    return service.get_request(session, tenant_id, request_id)


def release(
    session: Session, tenant_id: uuid.UUID, request_id: uuid.UUID, *, reason: str, actor: str
) -> RequestRead:
    """Staff release the spaces held for the request (the customer declined, or staff
    decided so). The spaces go to the waitlist or are free again. No email: staff tell the
    customer. Commits."""
    _request(session, tenant_id, request_id, lock=True)
    reason = reason.strip()
    if not reason:
        raise BusinessRuleError("Give a reason for releasing the spaces.")
    if not parking.release_request_holds(session, tenant_id, request_id, reason, actor):
        session.rollback()
        raise BusinessRuleError("No spaces are held for this request.")
    audit.record(
        tenant_id=tenant_id,
        actor=actor,
        action="release_held_spaces",
        entity="request",
        entity_id=request_id,
        changes={"reason": reason},
    )
    service.mark_staff_action(session, tenant_id, request_id)
    session.commit()
    return service.get_request(session, tenant_id, request_id)


def _store_answer(
    session: Session, request: Request, answer: str, by: str, message_id: uuid.UUID | None
) -> None:
    request.hold_answer = answer
    request.hold_answered_by = by
    request.hold_answered_at = datetime.now(UTC)
    request.hold_answer_message_id = message_id
    if answer == "confirm":
        parking.confirm_request_holds(session, request.tenant_id, request.id, by)
    session.flush()
    audit.record(
        tenant_id=request.tenant_id,
        actor=by if by != AI_ANSWERER else SYSTEM_ACTOR,
        action="hold_answer",
        entity="request",
        entity_id=request.id,
        changes={"answer": answer, "by": by, "message_id": message_id},
    )


# The end of a hold staff did not approve (DC-100)


def end_unapproved(
    session: Session,
    tenant_id: uuid.UUID,
    adapter_for: AdapterFor,
    *,
    app_base_url: str | None = None,
    now: datetime | None = None,
) -> tuple[int, int]:
    """For each hold code confirmed itself and staff have not approved: one reminder to staff
    after 1 working day, and after 2 the spaces are released and staff are told once. The
    request stays open and the customer gets no email. A hold the customer or staff
    confirmed is left alone. Returns (released, reminders due). Commits."""
    now = now or datetime.now(UTC)
    released = reminded = 0
    for request_id in _active_by_request(session, tenant_id):
        request = _request(session, tenant_id, request_id, lock=True)
        # Read again under the lock: staff may have approved or released meanwhile.
        held = parking.get_request_holds(session, tenant_id, request_id)
        if not held or not service.held_by_system(request):
            session.rollback()
            continue
        times = service.hold_times(_held_since(held))
        if now < times.reminder_at:
            session.rollback()
            continue
        over = now >= times.ends_at
        subject, body = _staff_email(session, request, held, times.ends_at, over, app_base_url)
        if over:
            parking.release_request_holds(
                session, tenant_id, request_id, NOT_APPROVED_REASON, SYSTEM_ACTOR
            )
            audit.record(
                tenant_id=tenant_id,
                actor=SYSTEM_ACTOR,
                action="release_held_spaces",
                entity="request",
                entity_id=request_id,
                changes={"reason": NOT_APPROVED_REASON},
            )
            released += 1
        else:
            reminded += 1
        # `notify` commits its new row together with the release above, so the notice is never
        # lost: a send that fails is tried again by the staff notification pass.
        key = staff_released_key if over else staff_reminder_key
        notifications.notify(
            session,
            tenant_id,
            adapter_for,
            event_type=notifications.HOLD_RELEASED if over else notifications.HOLD_WAITING,
            request_id=request_id,
            key=key(request_id, times.ends_at),
            subject=subject,
            body=body,
        )
        if over:
            logger.info("hold released request=%s reason=not_approved", request_id)
    session.rollback()
    return released, reminded


def _staff_email(
    session: Session,
    request: Request,
    held: list[SpaceHoldRead],
    ends_at: datetime,
    over: bool,
    app_base_url: str | None,
) -> tuple[str, str]:
    """English (internal): request number, company, what is held, the end, a link."""
    number = request.request_number
    company = (
        directory.get_company(session, request.tenant_id, request.company_id)
        if request.company_id
        else None
    )
    who = f"request #{number} ({company.name if company else 'Unknown company'})"
    spaces = replies.spaces_text(_counts(held), "en")
    if over:
        subject = f"Request #{number}: the held parking spaces were released"
        lines = [
            f"Nobody approved {who} within 2 working days, so {spaces} held for it can be "
            "given to others again.",
            "",
            "The request is still open and the customer was not told. They were invited to "
            "collect a parking card, so please approve the request if a space is still free, "
            "or write to them.",
        ]
    else:
        until = working_hours.format_local(ends_at, "en")
        subject = f"Request #{number}: held parking spaces are waiting for approval"
        lines = [
            f"BeBee is holding {spaces} for {who}, and it is not approved yet.",
            "",
            f"Please approve or close it before {until}. After that the hold is released.",
        ]
    if app_base_url:
        lines += ["", f"Open the request: {app_base_url.rstrip('/')}/requests?request={request.id}"]
    return subject, "\n".join(lines)


# Reminder and release of holds from before DC-41


def remind_tenant(
    session: Session,
    tenant_id: uuid.UUID,
    adapter_for: AdapterFor,
    *,
    now: datetime | None = None,
) -> int:
    """Send the friendly reminder for each unconfirmed hold within 4 working hours of its
    end, once per hold. Returns how many were sent. Commits."""
    now = now or datetime.now(UTC)
    sent = 0
    for request_id, holds in _active_by_request(session, tenant_id).items():
        if any(h.status != "offered" for h in holds):
            continue
        expires_at = min(h.expires_at for h in holds)
        reminder_at = working_hours.subtract(expires_at, service.HOLD_REMINDER_WORKING_HOURS)
        if not reminder_at <= now < expires_at:
            continue
        request = _request(session, tenant_id, request_id)
        if request.hold_answer == "confirm":
            continue
        language = service.reply_language(request.language)
        email = templates.hold_reminder(
            language,
            spaces=replies.spaces_text(_counts(holds), language),  # type: ignore[arg-type]
            until=working_hours.format_local(expires_at, language),
            several=len(holds) > 1,
        )
        if _send(session, request, adapter_for, email.body, reminder_key(request_id, expires_at)):
            sent += 1
    return sent


def notify_released(
    session: Session,
    tenant_id: uuid.UUID,
    hold_id: uuid.UUID,
    adapter_for: AdapterFor,
) -> bool:
    """After Parking expired a request's hold: tell the customer once (per hold period)
    and close a request still waiting in `space_held`. Returns whether the email went out.
    Commits."""
    hold = parking.get_hold(session, tenant_id, hold_id)
    if hold.request_id is None or hold.status != "expired":
        session.rollback()
        return False
    request = _request(session, tenant_id, hold.request_id, lock=True)
    if parking.get_request_holds(session, tenant_id, request.id):
        # Another space of the request is still held: the email waits for the last one.
        session.rollback()
        return False
    ended = [
        h
        for h in parking.get_request_holds(session, tenant_id, request.id, active_only=False)
        if h.status == "expired" and h.expires_at == hold.expires_at
    ]
    if request.status == statuses.SPACE_HELD:
        service.set_request_status(
            session,
            tenant_id,
            request.id,
            statuses.CLOSED_NO_REPLY,
            SYSTEM_ACTOR,
            reason=statuses.REASON_HOLD_EXPIRED,
        )
    session.commit()
    language = service.reply_language(request.language)
    email = templates.hold_released(
        language,
        spaces=replies.spaces_text(_counts(ended or [hold]), language),  # type: ignore[arg-type]
        several=len(ended) > 1,
    )
    return _send(
        session, request, adapter_for, email.body, released_key(request.id, hold.expires_at)
    )


def run_once(
    engine: Engine,
    adapter_for: AdapterFor,
    *,
    app_base_url: str | None = None,
    now: datetime | None = None,
) -> tuple[int, int]:
    """One pass for every tenant with a mailbox client: end the holds staff did not approve
    in time (DC-100), expire the unconfirmed holds past their end (Parking; the release
    email follows through `register`), then send due reminders. Returns (ended, reminded)."""
    now = now or datetime.now(UTC)
    with Session(engine) as session:
        accounts = service.list_active_channel_accounts(session)
    expired = reminded = 0
    seen: set[uuid.UUID] = set()
    for account in accounts:
        if account.tenant_id in seen or adapter_for(account) is None:
            continue
        seen.add(account.tenant_id)
        with Session(engine) as session:
            set_tenant(session, account.tenant_id)
            ended, due = end_unapproved(
                session, account.tenant_id, adapter_for, app_base_url=app_base_url, now=now
            )
            expired += ended
            reminded += due
        with Session(engine) as session:
            set_tenant(session, account.tenant_id)
            expired += parking.expire_holds(session, account.tenant_id, now)
        with Session(engine) as session:
            set_tenant(session, account.tenant_id)
            reminded += remind_tenant(session, account.tenant_id, adapter_for, now=now)
            # A release email that failed earlier is tried again (idempotent per key).
            for hold_id in _recently_expired(session, account.tenant_id, now):
                notify_released(session, account.tenant_id, hold_id, adapter_for)
    return expired, reminded


def run_worker(
    engine: Engine, adapter_for: AdapterFor, settings: Settings, *, stop: threading.Event
) -> None:
    """A pass every `reminder_check_interval_seconds` until `stop` is set (until #21)."""
    while not stop.is_set():
        try:
            run_once(engine, adapter_for, app_base_url=settings.app_base_url)
        except Exception as exc:
            logger.warning("hold pass failed error=%s", type(exc).__name__)
        stop.wait(settings.reminder_check_interval_seconds)


def register(
    engine: Engine,
    adapter_for: AdapterFor,
    settings: Settings,
    *,
    transport: llm.Transport | None = None,
) -> Callable[[], None]:
    """Read a customer reply on a held request, and send the release email after Parking
    expires a request's hold. Returns a function that unsubscribes both."""
    from deeco.modules.channels import events

    def on_message(event: events.Event) -> None:
        assert isinstance(event, events.RequestMessageAdded)
        if event.direction != "in":
            return
        with Session(engine) as session:
            set_tenant(session, event.tenant_id)
            read_answer(
                session, event.tenant_id, event.request_id, settings=settings, transport=transport
            )

    def on_hold_changed(
        bind: Engine | Connection, tenant_id: uuid.UUID, hold_id: uuid.UUID, status: str
    ) -> None:
        if status != "expired":
            return
        with Session(engine) as session:
            set_tenant(session, tenant_id)
            notify_released(session, tenant_id, hold_id, adapter_for)

    events.subscribe(events.RequestMessageAdded, on_message)
    stop_holds = parking.on_hold_changed(on_hold_changed)

    def unsubscribe() -> None:
        events.unsubscribe(events.RequestMessageAdded, on_message)
        stop_holds()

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


def _active_by_request(
    session: Session, tenant_id: uuid.UUID
) -> dict[uuid.UUID, list[SpaceHoldRead]]:
    grouped: dict[uuid.UUID, list[SpaceHoldRead]] = {}
    for hold in parking.list_holds(session, tenant_id):
        if hold.request_id is not None:
            grouped.setdefault(hold.request_id, []).append(hold)
    return grouped


def _recently_expired(session: Session, tenant_id: uuid.UUID, now: datetime) -> list[uuid.UUID]:
    """Request holds that expired in the last two days, one per request and end time."""
    picked: dict[tuple[uuid.UUID, datetime], uuid.UUID] = {}
    for hold in parking.list_holds(session, tenant_id, active_only=False):
        if (
            hold.request_id is not None
            and hold.status == "expired"
            and (now - hold.expires_at).days < 2
        ):
            picked.setdefault((hold.request_id, hold.expires_at), hold.id)
    session.rollback()
    return list(picked.values())


def _held_since(held: list[SpaceHoldRead]) -> datetime:
    since = [h.created_at for h in held if h.created_at]
    return min(since) if since else datetime.now(UTC)


def _counts(holds: list[SpaceHoldRead]) -> list[tuple[str, int]]:
    counts: dict[str, int] = {}
    for hold in holds:
        counts[hold.vehicle_type.value] = counts.get(hold.vehicle_type.value, 0) + 1
    return list(counts.items())


def _send(
    session: Session,
    request: Request,
    adapter_for: AdapterFor,
    body: str,
    key: str,
) -> bool:
    """A fixed email in the request's thread, answering the latest customer email, once per
    `key`. Returns whether it is sent (now or before). Commits."""
    tenant_id, request_id = request.tenant_id, request.id
    done = session.scalar(
        select(OutboundMessage.status).where(
            OutboundMessage.tenant_id == tenant_id, OutboundMessage.idempotency_key == key
        )
    )
    if done == "sent":
        session.rollback()
        return True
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
        session.rollback()
        return False
    row = session.get(ChannelAccount, latest.channel_account_id)
    if row is None or row.status != "active":
        session.rollback()
        return False
    account = ChannelAccountRead.model_validate(row)
    adapter = adapter_for(account)
    message_id = latest.id
    session.rollback()  # the send path manages its own transactions
    if adapter is None:
        logger.info("hold email not sent request=%s reason=no_mailbox_client", request_id)
        return False
    try:
        result = outbound.send_reply(
            session,
            account,
            adapter,
            request_id=request_id,
            reply_to_message_id=message_id,
            body=body,
            idempotency_key=key,
            actor=SYSTEM_ACTOR,
        )
    except (BusinessRuleError, NotFoundError) as exc:
        session.rollback()
        logger.warning("hold email not sent request=%s error=%s", request_id, type(exc).__name__)
        return False
    logger.info(
        "hold email request=%s key=%s status=%s", request_id, key.split(":")[0], result.status
    )
    return result.status == "sent"
