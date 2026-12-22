"""US-24 (#70) with DC-41's one reply: hold the spaces while staff review.

Every detail in, a free space and a rate card: code holds the space while the AI reply is
drafted and confirms the hold at once (the customer is not asked). The reply says staff are
reviewing the request, the price, and when to collect the card (3 working hours later);
once sent the request is `needs_review`. Approval is not blocked, no reminder or release
email goes out, and a later customer email gets no second automatic reply.
"""

import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy.orm import Session

from deeco.core.config import Settings
from deeco.core.exceptions import BusinessRuleError
from deeco.modules.billing import service as billing
from deeco.modules.billing.schemas import RateCardUpsert
from deeco.modules.channels import (
    approval,
    auto_reply,
    drafting,
    holds,
    mock_llm,
    replies,
    replying,
    service,
    statuses,
    working_hours,
)
from deeco.modules.channels.adapters.fake import FakeMailbox
from deeco.modules.channels.mock_llm import FixedTransport
from deeco.modules.channels.models import Request
from deeco.modules.parking import service as parking
from deeco.modules.parking.models import Space, Zone

SETTINGS = Settings(_env_file=None, anthropic_api_key="test-key", auto_send_ai_replies=True)
VN = working_hours.TIME_ZONE
START = parking.tenant_today() + timedelta(days=3)
HOLD_DRAFT = (
    "Dear customer,\n\nThank you for your request.\n\n{{hold_details}}\n\n"
    "Kind regards,\nBeBee Parking"
)
THREAD = "hold-thread"
ACK = "Dear customer,\n\nThank you. BeBee staff are reviewing your request.\n\nKind regards"


def _body(sent) -> str:
    """The text of one `FakeMailbox.sent` entry: (key, kind, message, sent)."""
    return sent[2].body


def _vn(*args) -> datetime:
    return datetime(*args, tzinfo=VN)


# Working hours


@pytest.mark.parametrize(
    ("start", "end"),
    [
        # Friday 15:00: 2 h on Friday, 6 h on Monday (lunch not counted).
        (_vn(2026, 12, 4, 15, 0), _vn(2026, 12, 7, 15, 0)),
        # In the morning: to the same time next working day.
        (_vn(2026, 12, 1, 9, 30), _vn(2026, 12, 2, 9, 30)),
        # Evening and weekend count from 08:00 on the next working day.
        (_vn(2026, 12, 1, 20, 0), _vn(2026, 12, 2, 17, 0)),
        (_vn(2026, 12, 5, 10, 0), _vn(2026, 12, 7, 17, 0)),
        # Lunch: 12:30 counts from 13:00, so 4 h that afternoon and 4 h the next morning.
        (_vn(2026, 12, 1, 12, 30), _vn(2026, 12, 2, 12, 0)),
        # New Year's Day 2027 (a Friday) is a holiday: Thursday 14:00 ends Monday 14:00.
        (_vn(2026, 12, 31, 14, 0), _vn(2027, 1, 4, 14, 0)),
    ],
)
def test_eight_working_hours(start, end) -> None:
    assert working_hours.add(start, 8) == end.astimezone(UTC)


def test_reminder_is_four_working_hours_before_the_end() -> None:
    # Monday 15:00 less 4 h: 13:00-15:00 and 10:00-12:00.
    assert working_hours.subtract(_vn(2026, 12, 7, 15, 0), 4) == _vn(2026, 12, 7, 10, 0)
    # Monday 09:00 less 4 h reaches back into Friday afternoon.
    assert working_hours.subtract(_vn(2026, 12, 7, 9, 0), 4) == _vn(2026, 12, 4, 14, 0)


def test_time_is_written_in_vietnam_time() -> None:
    moment = _vn(2026, 12, 7, 15, 0)
    assert working_hours.format_local(moment, "en") == "15:00, Monday 07/12/2026"
    assert working_hours.format_local(moment, "vi") == "15:00, Thứ Hai 07/12/2026"


# The words: "the space" for one, "the spaces" for several (DC-71)


def _plan(wanted: list[tuple[str, int]], start: date = date(2026, 12, 20)) -> holds.HoldPlan:
    first_basis = "half" if start.day >= 15 else "full"
    prices = [
        holds.Price(t, n, 1_200_000, 120_000, first_basis, 600_000, 60_000) for t, n in wanted
    ]
    return holds.HoldPlan(wanted, start, _vn(2026, 12, 7, 15, 0), prices)


def test_three_working_hours_to_the_card() -> None:
    # Friday 15:00: 2 h on Friday, 1 h on Monday morning.
    assert working_hours.add(_vn(2026, 12, 4, 15, 0), 3) == _vn(2026, 12, 7, 9, 0)
    # 11:00: 1 h before lunch, 2 h after it.
    assert working_hours.add(_vn(2026, 12, 1, 11, 0), 3) == _vn(2026, 12, 1, 15, 0)


def test_hold_details_say_in_review_the_price_and_the_card_for_one_space() -> None:
    text = holds.details(_plan([("car", 1)]), "en")
    paragraphs = text.split("\n\n")
    assert paragraphs[0] == (
        "Your request for **1 car space** from 20/12/2026 is now being reviewed by BeBee staff."
    )
    assert paragraphs[1] == (
        "Monthly fee per space (10% VAT added):\n"
        "- Car: VND 1,200,000 + VAT VND 120,000 = **VND 1,320,000 per month**"
    )
    assert paragraphs[2] == (
        "The first month is billed as half a month, as the space starts on or after the 15th:\n"
        "- Car: VND 600,000 + VAT VND 60,000 = **VND 660,000**"
    )
    assert paragraphs[3] == (
        "Please come to the BeBee staff room to collect your parking card after "
        "**15:00, Monday 07/12/2026** (3 working hours from now)."
    )
    assert len(paragraphs) == 4
    # Nothing asks the customer to confirm, and nothing is released.
    assert "confirm" not in text and "released" not in text
    assert "the spaces" not in text


def test_hold_details_say_the_spaces_and_the_cards_for_two_held_spaces() -> None:
    text = holds.details(_plan([("car", 2)]), "en")
    assert "Your request for **2 car spaces** from" in text
    assert "as the spaces start on or after the 15th" in text
    assert "collect your parking cards after" in text
    assert "the space " not in text


def test_hold_details_in_vietnamese_have_the_same_paragraphs() -> None:
    text = holds.details(_plan([("car", 1), ("scooter", 1)]), "vi")
    paragraphs = text.split("\n\n")
    assert paragraphs[0] == (
        "Yêu cầu đăng ký **1 chỗ ô tô và 1 chỗ xe máy** từ ngày 20/12/2026 của Quý khách "
        "đang được nhân viên BeBee xem xét."
    )
    assert "- Ô tô: 1.200.000 đ + VAT 120.000 đ = **1.320.000 đ/tháng**" in paragraphs[1]
    assert paragraphs[-1] == (
        "Kính mời Quý khách đến phòng nhân viên BeBee để nhận thẻ gửi xe sau "
        "**15:00, Thứ Hai 07/12/2026** (3 giờ làm việc kể từ thời điểm này)."
    )
    assert "xác nhận" not in text


def test_the_reminder_and_release_say_the_space_or_the_spaces() -> None:
    from deeco.modules.channels import templates

    until = "15:00, Monday 07/12/2026"
    one = templates.hold_reminder("en", spaces="1 car space", until=until, several=False)
    assert one.subject == "A friendly reminder: your parking space is on hold"
    assert "holding **1 car space** for you until **15:00, Monday 07/12/2026**." in one.body
    assert "*After that time, the space will be released for other customers.*" in one.body
    two = templates.hold_reminder("en", spaces="2 car spaces", until=until, several=True)
    assert two.subject == "A friendly reminder: your parking spaces are on hold"
    assert "*After that time, the spaces will be released for other customers.*" in two.body
    released = templates.hold_released("en", spaces="1 car space", several=False)
    assert released.subject == "Your parking space on hold has been released"
    assert "**we have released the 1 car space we were holding for you**" in released.body
    assert (
        templates.hold_released("en", spaces="2 car spaces", several=True).subject
        == "Your parking spaces on hold have been released"
    )


# Setup


@pytest.fixture
def mailbox() -> FakeMailbox:
    return FakeMailbox()


def _spaces(session: Session, tenant_id: uuid.UUID, count: int = 2) -> list[uuid.UUID]:
    zone = Zone(tenant_id=tenant_id, name="C1", vehicle_type="car")
    session.add(zone)
    session.flush()
    spaces = [
        Space(tenant_id=tenant_id, zone_id=zone.id, number=f"0{n}") for n in range(1, count + 1)
    ]
    session.add_all(spaces)
    session.commit()
    return [s.id for s in spaces]


def _rates(session: Session, tenant_id: uuid.UUID) -> None:
    for unit, amount in (("full_month", 1_200_000), ("half_month", 600_000)):
        billing.upsert_rate_card(
            session,
            tenant_id,
            RateCardUpsert(vehicle_type="car", billing_unit=unit, amount=Decimal(amount)),
        )
    session.commit()


def _extracted(start=START) -> dict:
    day = start.strftime("%d/%m/%Y")
    return {
        "vehicle_type": "car",
        "plate": {"text": "51A-123.45", "normalized": "51A12345", "verified": True},
        "start_date": {
            "text": day,
            "value": start.isoformat(),
            "ambiguous": False,
            "candidates": [],
            "source": "text",
        },
        "end_date": None,
        "notice_number": None,
        "missing_fields": [],
        "unclear": False,
        "not_found": [],
        "vehicle_owner": "Jane Doe",
        "vehicle_model": "Toyota Vios",
    }


def _request(session, account, make_message, *, extracted=None) -> uuid.UUID:
    result = service.ingest(
        session,
        account,
        make_message(external_ref="cust-1@tenant-co.example", external_thread_id=THREAD),
    )
    request = session.get(Request, result.request_id)
    request.type, request.type_source, request.language = "new_space", "ai", "en"
    request.extracted = extracted if extracted is not None else _extracted()
    session.commit()
    return result.request_id


def _draft(session, account, request_id, *answers):
    return drafting.draft_request(
        session,
        account.tenant_id,
        request_id,
        settings=SETTINGS,
        transport=FixedTransport(*answers),
        sleep=lambda _: None,
    )


def _held_request(session, account, make_message, mailbox) -> uuid.UUID:
    _spaces(session, account.tenant_id)
    _rates(session, account.tenant_id)
    request_id = _request(session, account, make_message)
    draft = _draft(session, account, request_id, {"body": HOLD_DRAFT})
    assert (
        auto_reply.send_draft(
            session, account.tenant_id, request_id, draft.id, lambda acct: mailbox
        )
        == "sent"
    )
    return request_id


def _reply(session, account, make_message, request_id, text: str):
    """A customer reply in the request's thread, after the hold email."""
    return service.ingest(
        session,
        account,
        make_message(
            external_thread_id=THREAD,
            is_reply=True,
            reply_to_refs=["cust-1@tenant-co.example"],
            body_text=text,
            subject="Re: Đăng ký chỗ đậu xe",
            received_at=datetime.now(UTC) + timedelta(minutes=1),
        ),
    )


# The hold and the email


def test_complete_request_holds_a_space_and_tells_the_price_and_the_card(
    account, session, make_message, mailbox
) -> None:
    before = datetime.now(UTC)
    request_id = _held_request(session, account, make_message, mailbox)
    read = service.get_request(session, account.tenant_id, request_id)
    # With staff, not waiting on the customer: nothing is asked of them.
    assert read.status == statuses.NEEDS_REVIEW
    assert read.hold is not None and read.hold.confirmed
    assert read.hold.answer == "confirm" and read.hold.answered_by == holds.SYSTEM_ACTOR
    assert [h.space_number for h in read.hold.spaces] == ["01"]
    # The card time is 3 working hours after the reply.
    assert read.hold.expires_at >= working_hours.add(before, 3) - timedelta(seconds=5)
    assert read.hold.expires_at <= working_hours.add(datetime.now(UTC), 3)
    # The held space is no longer free for anyone else.
    free = parking.check_availability(session, account.tenant_id, "car", START)
    assert free.free_count == 1
    sent = _body(mailbox.sent[0])
    assert "Your request for **1 car space** from" in sent
    assert "is now being reviewed by BeBee staff." in sent
    assert "- Car: VND 1,200,000 + VAT VND 120,000 = **VND 1,320,000 per month**" in sent
    card_time = working_hours.format_local(read.hold.expires_at, "en")
    assert f"collect your parking card after **{card_time}** (3 working hours from now)." in sent
    draft = next(d for d in read.drafts if d.status == "sent")
    assert draft.instruction == replies.CONFIRM_HOLD
    assert len(mailbox.sent) == 1


def test_no_rate_card_means_no_hold(account, session, make_message) -> None:
    _spaces(session, account.tenant_id)
    request_id = _request(session, account, make_message)
    draft = _draft(session, account, request_id, {"body": ACK})
    assert draft.instruction == replies.DEFAULT_INSTRUCTION
    assert parking.get_request_holds(session, account.tenant_id, request_id) == []


def test_not_enough_free_spaces_means_no_hold(account, session, make_message) -> None:
    _rates(session, account.tenant_id)
    request_id = _request(session, account, make_message)
    draft = _draft(session, account, request_id, {"body": ACK})
    assert draft.instruction == replies.DEFAULT_INSTRUCTION
    assert parking.get_request_holds(session, account.tenant_id, request_id) == []


def test_missing_details_are_asked_and_nothing_is_held(account, session, make_message) -> None:
    _spaces(session, account.tenant_id)
    _rates(session, account.tenant_id)
    extracted = {**_extracted(), "plate": None, "missing_fields": ["plate"]}
    request_id = _request(session, account, make_message, extracted=extracted)
    ask = "Dear customer,\n\nPlease send:\n{{missing_details}}\n\nThanks"
    draft = _draft(session, account, request_id, {"body": ask})
    assert draft.instruction == replies.ASK_MISSING_DETAILS
    assert parking.get_request_holds(session, account.tenant_id, request_id) == []


def test_half_month_start_states_the_first_month(account, session, make_message) -> None:
    _spaces(session, account.tenant_id)
    _rates(session, account.tenant_id)
    today = parking.tenant_today()
    start = (
        today.replace(day=20) if today.day < 20 else (today + timedelta(days=40)).replace(day=20)
    )
    request_id = _request(session, account, make_message, extracted=_extracted(start))
    draft = _draft(session, account, request_id, {"body": HOLD_DRAFT})
    assert "first month is billed as half a month" in draft.body
    assert "as the space starts on or after the 15th:" in draft.body
    assert "- Car: VND 600,000 + VAT VND 60,000 = **VND 660,000**" in draft.body


# No confirmation from the customer (DC-41)


def test_approval_is_not_blocked_and_no_customer_answer_is_read(
    account, session, make_message, mailbox
) -> None:
    request_id = _held_request(session, account, make_message, mailbox)
    read = service.get_request(session, account.tenant_id, request_id)
    assert approval.hold_check(read).level == "ok"
    approval.check_hold_confirmed(read)
    _reply(session, account, make_message, request_id, "Thank you!")
    # The hold is confirmed already: the AI does not read the reply as an answer.
    assert holds.read_answer(session, account.tenant_id, request_id, settings=SETTINGS) is None


def test_a_later_customer_email_gets_no_second_reply(
    account, session, make_message, mailbox
) -> None:
    request_id = _held_request(session, account, make_message, mailbox)
    _reply(session, account, make_message, request_id, "Thank you, see you tomorrow.")
    draft = drafting.draft_request(
        session,
        account.tenant_id,
        request_id,
        settings=SETTINGS,
        trigger="reply",
        transport=FixedTransport({"body": ACK}),
        sleep=lambda _: None,
    )
    assert draft is None
    read = service.get_request(session, account.tenant_id, request_id)
    assert read.status == statuses.NEEDS_REVIEW
    assert read.status_reason == statuses.REASON_TOLD_BEFORE
    # No AI call and no new draft: staff read the email.
    assert [d.status for d in read.drafts] == ["sent"]
    assert len(mailbox.sent) == 1


def test_staff_release_frees_the_space(account, session, make_message, mailbox) -> None:
    request_id = _held_request(session, account, make_message, mailbox)
    read = holds.release(
        session, account.tenant_id, request_id, reason="Customer called: not needed", actor="s"
    )
    assert read.hold is None
    assert parking.check_availability(session, account.tenant_id, "car", START).free_count == 2
    with pytest.raises(BusinessRuleError):
        holds.release(session, account.tenant_id, request_id, reason="again", actor="s")


def test_mock_reads_confirm_and_decline() -> None:
    def answer(text: str) -> str:
        response = mock_llm.MockTransport().create(
            tool_choice={"name": "record_hold_answer"},
            messages=[{"content": f"<email><body>{text}</body></email>"}],
        )
        return response.content[0].input["answer"]

    assert answer("Tôi xác nhận đăng ký") == "confirm"
    assert answer("Không cần nữa, cảm ơn") == "decline"
    assert answer("How much is a scooter?") == "unclear"


# No reminder and no release


def test_no_reminder_and_the_hold_never_ends(account, session, make_message, mailbox) -> None:
    request_id = _held_request(session, account, make_message, mailbox)
    hold = service.get_request(session, account.tenant_id, request_id).hold
    later = hold.expires_at + timedelta(days=30)
    assert holds.remind_tenant(session, account.tenant_id, lambda a: mailbox, now=later) == 0
    assert parking.expire_holds(session, account.tenant_id, later) == 0
    read = service.get_request(session, account.tenant_id, request_id)
    assert read.hold is not None and read.status == statuses.NEEDS_REVIEW
    assert len(mailbox.sent) == 1


def test_closing_the_request_releases_the_held_spaces(
    account, session, make_message, mailbox
) -> None:
    request_id = _held_request(session, account, make_message, mailbox)
    read = replying.handle_manually(
        session, account.tenant_id, request_id, note="Customer cancelled by phone.", actor="s"
    )
    assert read.status == statuses.HANDLED_MANUALLY
    assert read.hold is None
    assert parking.check_availability(session, account.tenant_id, "car", START).free_count == 2
    # Nothing goes to the customer: only the first reply was sent.
    assert len(mailbox.sent) == 1
