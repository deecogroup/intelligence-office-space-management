"""US-08 (#49): no free space, so the customer joins the waitlist and is told their place.

The tenant here has no scooter space at all, so the real Parking check finds none free.
Parking's own tests cover queue order and duplicates in depth; these cover the Channels
side: joining with the check, the automatic customer email in the thread and the staff
notice, each sent once.
"""

import uuid
from collections.abc import Iterator
from datetime import timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from deeco.core.config import Settings
from deeco.modules.channels import availability, drafting, labelling, service, waitlist
from deeco.modules.channels.adapters import SendError
from deeco.modules.channels.adapters.fake import FakeMailbox
from deeco.modules.channels.mock_llm import FixedTransport
from deeco.modules.channels.models import Request
from deeco.modules.channels.schemas import ChannelMessage
from deeco.modules.parking import service as parking
from deeco.modules.parking.schemas import VehicleType

from .conftest import CUSTOMER, MAILBOX, T0
from .test_availability import ACK, analysed, fake_parking

SETTINGS = Settings(
    _env_file=None, anthropic_api_key="test-key", app_base_url="https://staff.example"
)
SCOOTER_EMAIL = (
    "Hello, I would like a scooter space for my Honda Vision, plate 59A-111.11, from "
    "15/12/2026. Owner: Jane Doe."
)


def scooter(**fields) -> dict:
    base = {
        "vehicle_type": "scooter",
        "vehicle_model_text": "Honda Vision",
        "plate_text": "59A-111.11",
        "summary": "Asks for a scooter space.",
        "summary_en": "Scooter space.",
    }
    return analysed(**{**base, **fields})


@pytest.fixture
def mailbox() -> FakeMailbox:
    return FakeMailbox()


@pytest.fixture
def wired(engine: Engine, mailbox: FakeMailbox) -> Iterator[FixedTransport]:
    """Labelling, drafting, the free-space check and the waitlist emails, as in the worker."""
    transport = FixedTransport()
    stops = [
        labelling.register(engine, SETTINGS, transport=transport),
        drafting.register(engine, SETTINGS, transport=transport),
        availability.register(engine),
        waitlist.register(engine, lambda account: mailbox, SETTINGS),
    ]
    yield transport
    for stop in stops:
        stop()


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


def test_no_space_joins_the_queue_and_tells_the_customer_and_staff(
    session: Session, account, wired, mailbox
) -> None:
    wired.items += [scooter(), {"body": ACK}]
    message = email()
    request_id = ingest(session, account, message)

    read = service.get_request(session, account.tenant_id, request_id)
    assert read.availability is not None and read.availability.free_count == 0
    assert read.waitlist is not None
    assert (read.waitlist.position, read.waitlist.vehicle_type) == (1, VehicleType.SCOOTER)
    assert read.waitlist.plate == "59A11111"

    [(key, reply)] = sent(mailbox, "reply")
    assert key == waitlist.customer_key(request_id)
    # In the customer's thread, to the customer, fixed English text with the position only.
    assert (reply.to, reply.thread_id) == (CUSTOMER, message.external_thread_id)
    assert "You are number 1 in the queue for scooter spaces." in reply.body
    assert "202" not in reply.body  # no date promised

    [(key, notice)] = sent(mailbox, "new")
    assert key == waitlist.staff_key(request_id)
    assert notice.to == [MAILBOX]
    assert notice.subject == (
        f"Waitlist: request #{read.request_number} is number 1 for a scooter space"
    )
    assert "Tenant Co" in notice.body
    assert f"https://staff.example/requests?request={request_id}" in notice.body
    # The automatic reply is on the request, and the status is left to staff.
    assert [m.direction for m in read.messages] == ["in", "out"]


def test_third_in_line_is_told_number_three_in_vietnamese(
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
    assert "vị trí số 3 trong danh sách chờ chỗ xe máy" in reply.body
    read = service.get_request(session, account.tenant_id, request_id)
    assert read.waitlist is not None and read.waitlist.position == 3


def test_the_same_customer_writing_again_is_one_entry_but_gets_an_answer(
    session: Session, account, wired, mailbox
) -> None:
    wired.items += [scooter(), {"body": ACK}, scooter(), {"body": ACK}]
    first = ingest(session, account, email())
    second_message = email()
    second = ingest(session, account, second_message)

    reads = [service.get_request(session, account.tenant_id, r) for r in (first, second)]
    assert reads[0].waitlist is not None and reads[1].waitlist is not None
    assert reads[0].waitlist.id == reads[1].waitlist.id
    assert len(parking.list_waitlist(session, account.tenant_id, VehicleType.SCOOTER)) == 1
    # The second thread gets its own answer, with the current place.
    replies = sent(mailbox, "reply")
    assert [key for key, _ in replies] == [
        waitlist.customer_key(first),
        waitlist.customer_key(second),
    ]
    assert replies[1][1].thread_id == second_message.external_thread_id
    assert "You are number 1" in replies[1][1].body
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


def test_a_failed_email_is_retried_and_delivered_once(
    session: Session, engine: Engine, account, wired, mailbox
) -> None:
    mailbox.fail_next = SendError("refused")
    wired.items += [scooter(), {"body": ACK}]
    request_id = ingest(session, account, email())
    assert sent(mailbox, "reply") == []
    # Staff still hear about it, and that the customer has not been told yet.
    [(_, notice)] = sent(mailbox, "new")
    assert "has not gone out yet" in notice.body

    done = waitlist.run_once(engine, lambda a: mailbox, app_base_url=None)
    assert [n.request_id for n in done] == [request_id]
    assert waitlist.run_once(engine, lambda a: mailbox, app_base_url=None) == []
    assert [key for key, _ in sent(mailbox, "reply")] == [waitlist.customer_key(request_id)]
    assert len(sent(mailbox, "new")) == 1


def test_a_free_space_joins_no_queue(session: Session, account, wired, mailbox, monkeypatch):
    fake_parking(monkeypatch, free=2)
    wired.items += [scooter(), {"body": ACK}]
    request_id = ingest(session, account, email())
    assert service.get_request(session, account.tenant_id, request_id).waitlist is None
    assert mailbox.sent == []


def test_nothing_is_sent_once_the_entry_has_left_the_queue(
    session: Session, account, wired, mailbox
) -> None:
    wired.items += [scooter(), {"body": ACK}]
    request_id = ingest(session, account, email())
    entry_id = session.scalar(select(Request.waitlist_entry_id).where(Request.id == request_id))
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
    """No free space would help: the lease is full, so the customer is told that instead
    of joining the queue (staff talk to the company)."""
    from datetime import date

    from deeco.modules.parking.schemas import SpaceUse

    full = SpaceUse(limit=1, used=1, day=date(2026, 12, 1))
    monkeypatch.setattr(parking, "company_space_use", lambda *a, **k: full)
    wired.items += [scooter(), {"body": ACK}]
    request_id = ingest(session, account, email())

    read = service.get_request(session, account.tenant_id, request_id)
    assert read.availability is not None and read.availability.free_count == 0
    assert read.waitlist is None
    assert sent(mailbox, "reply") == [] and sent(mailbox, "new") == []
    [check] = read.availability_checks
    assert (check.space_limit, check.space_used) == (1, 1)
    [draft] = [d for d in read.drafts if d.status == "current"]
    assert "Under your company's lease, 1 scooter space is included and 1 is currently in use" in (
        draft.body or ""
    )
