"""US-08 (#49): no free space, so the customer joins the waitlist and staff are told.

The tenant here has no scooter space at all, so the real Parking check finds none free.
Parking's own tests cover queue order and duplicates in depth; these cover the Channels
side: joining with the check and the staff notice.

DC-41 (one reply, 22 Dec 2026): the customer gets only the automatic reply, which says staff
are reviewing the request; it names no free space and no place in the queue, and the fixed
waitlist email is never sent, with automatic replies on or off.
"""

import uuid
from collections.abc import Iterator
from datetime import timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from deeco.core.config import Settings
from deeco.modules.channels import (
    auto_reply,
    availability,
    drafting,
    labelling,
    replies,
    service,
    waitlist,
)
from deeco.modules.channels.adapters import SendError
from deeco.modules.channels.adapters.fake import FakeMailbox
from deeco.modules.channels.mock_llm import FixedTransport
from deeco.modules.channels.models import RequestWaitlistEntry
from deeco.modules.channels.schemas import ChannelMessage
from deeco.modules.parking import service as parking
from deeco.modules.parking.schemas import VehicleType

from .conftest import CUSTOMER, MAILBOX, T0
from .test_availability import ACK, analysed, fake_parking

SETTINGS = Settings(
    _env_file=None, anthropic_api_key="test-key", app_base_url="https://staff.example"
)
MANUAL = Settings(
    _env_file=None,
    anthropic_api_key="test-key",
    app_base_url="https://staff.example",
    auto_send_ai_replies=False,
)
SCOOTER_EMAIL = (
    "Hello, I would like a scooter space for my Honda Vision, plate 59A-111.11, from "
    "15/12/2026. Owner: Jane Doe."
)
PLACE = "in the queue"


def scooter(**fields) -> dict:
    base = {
        "vehicle_type": "scooter",
        "vehicle_model_text": "Honda Vision",
        "plate_text": "59A-111.11",
        "summary": "Asks for a scooter space.",
        "summary_en": "Scooter space.",
    }
    return analysed(**{**base, **fields})


# The queue as it works until the waiting list is removed (DC-100: off by default).
pytestmark = pytest.mark.usefixtures("auto_join_waitlist")


@pytest.fixture
def mailbox() -> FakeMailbox:
    return FakeMailbox()


def _wire(engine: Engine, mailbox: FakeMailbox, settings: Settings) -> Iterator[FixedTransport]:
    """Labelling, drafting, the free-space check, the automatic reply and the waitlist
    emails, in the worker's order."""
    transport = FixedTransport()
    stops = [
        labelling.register(engine, settings, transport=transport),
        drafting.register(engine, settings, transport=transport),
        availability.register(engine),
        auto_reply.register(engine, lambda account: mailbox, settings),
        waitlist.register(engine, lambda account: mailbox, settings),
    ]
    yield transport
    for stop in stops:
        stop()


@pytest.fixture
def wired(engine: Engine, mailbox: FakeMailbox) -> Iterator[FixedTransport]:
    yield from _wire(engine, mailbox, SETTINGS)


@pytest.fixture
def wired_manual(engine: Engine, mailbox: FakeMailbox) -> Iterator[FixedTransport]:
    """Automatic replies off: drafts wait for staff."""
    yield from _wire(engine, mailbox, MANUAL)


_threads = iter(range(1, 1000))


def email(body: str = SCOOTER_EMAIL, sender: str = CUSTOMER) -> ChannelMessage:
    n = next(_threads)
    return ChannelMessage(
        channel="email",
        external_message_id=f"wl-{n}-1",
        external_thread_id=f"wl-{n}-thread",
        direction="in",
        sender_external_id=sender,
        received_at=T0 + timedelta(minutes=n),
        subject="Parking space",
        body_text=body,
    )


def ingest(session: Session, account, message: ChannelMessage) -> uuid.UUID:
    request_id = service.ingest(session, account, message).request_id
    assert request_id is not None
    return request_id


def sent(mailbox: FakeMailbox, kind: str) -> list:
    return [(key, message) for key, k, message, _ in mailbox.sent if k == kind]


def test_no_space_joins_the_queue_and_the_one_ai_reply_names_no_place(
    session: Session, account, wired, mailbox
) -> None:
    wired.items += [scooter(), {"body": ACK}]
    message = email()
    request_id = ingest(session, account, message)

    read = service.get_request(session, account.tenant_id, request_id)
    assert read.availability is not None and read.availability.free_count == 0
    [entry] = read.waitlist
    assert (entry.position, entry.vehicle_type) == (1, VehicleType.SCOOTER)
    assert entry.plate == "59A11111"
    # One email to the customer: the AI reply, with no free-space paragraph and no place.
    [(key, reply)] = sent(mailbox, "reply")
    assert key.startswith("ai-reply:")
    assert (reply.to, reply.thread_id) == (CUSTOMER, message.external_thread_id)
    assert "We currently have" not in reply.body and PLACE not in reply.body

    [(key, notice)] = sent(mailbox, "new")
    assert key == waitlist.staff_key(request_id)
    assert notice.to == [MAILBOX]
    assert notice.subject == (
        f"Waitlist: request #{read.request_number} is number 1 for a scooter space"
    )
    assert "Tenant Co" in notice.body
    assert "The customer is not told their place in the queue" in notice.body
    assert "has not gone out yet" not in notice.body
    assert f"https://staff.example/requests?request={request_id}" in notice.body
    assert [m.direction for m in read.messages] == ["in", "out"]


def test_third_in_line_is_number_three_and_the_reply_says_nothing_of_it(
    session: Session, account, wired, mailbox, add_member
) -> None:
    for n in range(2):
        other = add_member(session, account.tenant_id, f"Other {n}", f"o{n}@x.example")
        parking.join_waitlist(
            session,
            account.tenant_id,
            member_id=other.id,
            vehicle_type=VehicleType.SCOOTER,
            plate=None,
            request_id=None,
            actor="test",
        )
    session.commit()
    wired.items += [scooter(language="vi"), {"body": ACK}]
    request_id = ingest(session, account, email())

    [(_, reply)] = sent(mailbox, "reply")
    assert "danh sách chờ" not in reply.body
    read = service.get_request(session, account.tenant_id, request_id)
    assert [e.position for e in read.waitlist] == [3]


def test_the_same_customer_writing_again_is_one_entry_but_gets_an_answer(
    session: Session, account, wired, mailbox
) -> None:
    wired.items += [scooter(), {"body": ACK}, scooter(), {"body": ACK}]
    first = ingest(session, account, email())
    second_message = email()
    second = ingest(session, account, second_message)

    reads = [service.get_request(session, account.tenant_id, r) for r in (first, second)]
    assert [e.id for e in reads[0].waitlist] == [e.id for e in reads[1].waitlist]
    assert len(reads[0].waitlist) == 1
    assert len(parking.list_waitlist(session, account.tenant_id, VehicleType.SCOOTER)) == 1
    # The second thread is a request of its own and gets its own answer.
    answers = sent(mailbox, "reply")
    assert len(answers) == 2
    assert answers[1][1].thread_id == second_message.external_thread_id
    [_, (_, notice)] = sent(mailbox, "new")
    assert "already" in notice.subject
    assert f"since request #{reads[0].request_number}" in notice.body


def test_checking_again_sends_nothing_twice(session: Session, account, wired, mailbox) -> None:
    wired.items += [scooter(), {"body": ACK}]
    request_id = ingest(session, account, email())
    assert len(mailbox.sent) == 2

    availability.check_request(session, account.tenant_id, request_id, trigger="staff")
    assert len(mailbox.sent) == 2
    assert len(parking.list_waitlist(session, account.tenant_id, VehicleType.SCOOTER)) == 1


def test_a_failed_ai_reply_is_retried_and_no_fixed_email_is_sent(
    session: Session, engine: Engine, account, wired, mailbox
) -> None:
    mailbox.fail_next = SendError("refused")
    wired.items += [scooter(), {"body": ACK}]
    request_id = ingest(session, account, email())
    assert sent(mailbox, "reply") == []
    [(_, notice)] = sent(mailbox, "new")
    assert "has not gone out yet" not in notice.body
    # The waitlist retry has nothing to send: the staff notice went out.
    assert (
        waitlist.run_once(engine, lambda a: mailbox, app_base_url=None, auto_send_ai_replies=True)
        == []
    )

    assert auto_reply.run_once(engine, lambda a: mailbox) == 1
    [(key, reply)] = sent(mailbox, "reply")
    assert key.startswith("ai-reply:") and PLACE not in reply.body
    assert waitlist.customer_key(request_id) not in [k for k, _, _, _ in mailbox.sent]


def test_with_automatic_replies_off_no_fixed_email_goes_out(
    session: Session, account, wired_manual, mailbox
) -> None:
    wired_manual.items += [scooter(), {"body": ACK}]
    request_id = ingest(session, account, email())

    # Nothing to the customer: the draft waits for staff, and names no place.
    assert sent(mailbox, "reply") == []
    read = service.get_request(session, account.tenant_id, request_id)
    [draft] = [d for d in read.drafts if d.status == "current"]
    assert PLACE not in (draft.body or "")
    [(_, notice)] = sent(mailbox, "new")
    assert "The customer is not told their place in the queue" in notice.body


def test_a_failed_staff_notice_is_retried_and_delivered_once(
    session: Session, engine: Engine, account, wired_manual, mailbox
) -> None:
    mailbox.fail_next = SendError("refused")
    wired_manual.items += [scooter(), {"body": ACK}]
    request_id = ingest(session, account, email())
    assert sent(mailbox, "new") == []

    done = waitlist.run_once(engine, lambda a: mailbox, app_base_url=None)
    assert [n.request_id for n in done] == [request_id]
    assert waitlist.run_once(engine, lambda a: mailbox, app_base_url=None) == []
    assert len(sent(mailbox, "new")) == 1
    assert sent(mailbox, "reply") == []


def test_a_free_space_joins_no_queue(session: Session, account, wired, mailbox, monkeypatch):
    fake_parking(monkeypatch, free=2)
    wired.items += [scooter(), {"body": ACK}]
    request_id = ingest(session, account, email())
    assert service.get_request(session, account.tenant_id, request_id).waitlist == []
    [(_, reply)] = sent(mailbox, "reply")
    assert "waitlist" not in reply.body
    assert sent(mailbox, "new") == []


def test_nothing_is_sent_once_the_entry_has_left_the_queue(
    session: Session, account, wired, mailbox
) -> None:
    wired.items += [scooter(), {"body": ACK}]
    request_id = ingest(session, account, email())
    entry_id = session.scalar(
        select(RequestWaitlistEntry.entry_id).where(RequestWaitlistEntry.request_id == request_id)
    )
    assert entry_id is not None
    parking.leave_waitlist(
        session, account.tenant_id, entry_id, status="removed", reason="Duplicate", actor="staff"
    )
    before = len(mailbox.sent)
    # A later check does not put the customer back: staff took them off.
    availability.check_request(session, account.tenant_id, request_id, trigger="staff")
    assert (
        waitlist.notify(
            session, account.tenant_id, request_id, lambda a: mailbox, app_base_url=None
        )
        is None
    )
    assert len(mailbox.sent) == before
    assert parking.list_waitlist(session, account.tenant_id, VehicleType.SCOOTER) == []


def test_a_company_at_its_lease_limit_is_not_queued(
    session: Session, account, wired, mailbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No free space would help: the lease is full, so the customer does not join the
    queue (staff talk to the company). DC-100: the reply says no space is left, no price."""
    from datetime import date

    from deeco.modules.parking.schemas import SpaceUse

    full = SpaceUse(limit=1, used=1, day=date(2026, 12, 1))
    monkeypatch.setattr(parking, "company_space_use", lambda *a, **k: full)
    wired.items += [scooter(), {"body": f"{ACK}\n\n{{{{free_spaces}}}}"}]
    request_id = ingest(session, account, email())

    read = service.get_request(session, account.tenant_id, request_id)
    assert read.availability is not None and read.availability.free_count == 0
    assert read.waitlist == []
    [(_, reply)] = sent(mailbox, "reply")
    assert "waitlist" not in reply.body
    assert "no scooter spaces left" in reply.body and "VND" not in reply.body
    assert sent(mailbox, "new") == []
    [check] = read.availability_checks
    assert (check.space_limit, check.space_used) == (1, 1)
    [draft] = [d for d in read.drafts if d.status == "current" or d.status == "sent"]
    assert draft.instruction == replies.DEFAULT_INSTRUCTION


def test_the_waitlist_sentence_in_both_languages() -> None:
    found = [("car", 1, 0, None)]
    en = replies.availability_sentence(found, None, "en", waitlist=[("car", None, 2)])
    assert "**We currently have no car parking space available.**" in en
    assert "**you are number 2 in the queue for car spaces.**" in en
    assert "subject to confirmation by BeBee staff" in en
    vi = replies.availability_sentence(found, None, "vi", waitlist=[("car", None, 2)])
    assert "vị trí số 2 trong danh sách chờ chỗ ô tô" in vi
    # Without a place, the paragraph is as before.
    assert "waitlist" not in replies.availability_sentence(found, None, "en")


TWO_SCOOTERS_EMAIL = (
    "Hello, I would like two scooter spaces from 15/12/2026: a Honda Vision, plate "
    "59A-111.11, and a Honda Lead, plate 59A-222.22. Owner: Jane Doe."
)


def two_scooters(**fields) -> dict:
    return scooter(
        plate_text=None,
        vehicle_counts=[{"vehicle_type": "scooter", "count": 2, "count_text": "2 scooters"}],
        vehicles=[
            {
                "vehicle_type": "scooter",
                "vehicle_owner_text": "Jane Doe",
                "vehicle_model_text": "Honda Vision",
                "plate_text": "59A-111.11",
            },
            {
                "vehicle_type": "scooter",
                "vehicle_owner_text": "Jane Doe",
                "vehicle_model_text": "Honda Lead",
                "plate_text": "59A-222.22",
            },
        ],
        **fields,
    )


def test_several_vehicles_with_no_space_join_and_the_one_ai_reply_names_no_place(
    session: Session, account, wired, mailbox
) -> None:
    """DC-41: every waiting vehicle joins the queue; the customer gets only the AI reply."""
    wired.items += [two_scooters(), {"body": ACK}]
    request_id = ingest(session, account, email(TWO_SCOOTERS_EMAIL))

    read = service.get_request(session, account.tenant_id, request_id)
    assert [e.position for e in read.waitlist] == [1, 2]
    [(key, reply)] = sent(mailbox, "reply")
    assert key.startswith("ai-reply:")
    assert PLACE not in reply.body
    [(_, notice)] = sent(mailbox, "new")
    assert "- scooter (59A-222.22): number 2" in notice.body
    assert "The customer is not told their place in the queue" in notice.body


def test_several_vehicles_with_automatic_replies_off_get_no_fixed_email(
    session: Session, account, wired_manual, mailbox
) -> None:
    wired_manual.items += [two_scooters(), {"body": ACK}]
    ingest(session, account, email(TWO_SCOOTERS_EMAIL))

    assert sent(mailbox, "reply") == []
    assert len(sent(mailbox, "new")) == 1


def test_the_waitlist_list_in_both_languages() -> None:
    found = [("scooter", 3, 0, None)]
    places = [("scooter", "76 E1 - 59803", 1), ("scooter", None, 2)]
    vi = replies.availability_sentence(found, None, "vi", waitlist=places)
    assert "Hiện tại, bãi xe không còn chỗ trống dành cho xe máy." in vi
    assert "Chúng tôi đã đưa các xe sau vào danh sách chờ:" in vi
    assert "- xe máy 76 E1 - 59803: **vị trí số 1 trong danh sách chờ chỗ xe máy**" in vi
    assert "- xe máy: **vị trí số 2 trong danh sách chờ chỗ xe máy**" in vi
    en = replies.availability_sentence(found, None, "en", waitlist=places)
    assert "- scooter 76 E1 - 59803: **number 1 in the queue for scooter spaces**" in en
    assert "We will email you as soon as a space is free." in en
