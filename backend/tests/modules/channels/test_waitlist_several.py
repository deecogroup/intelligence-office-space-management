"""A request that joined the waitlist for one vehicle and then asks for several.

The queue holds one vehicle per entry, so a request for several never joins it. One that
joined for one vehicle and then asks for more (a reply adds a vehicle) leaves the queue with
the next check, with no email, and staff handle it as any request for several. When a space
is already held for it (US-09), the entry and the space are kept instead, and staff get one
notice: approve the vehicle on the held space and leave the others for later.
"""

import uuid
from collections.abc import Iterator

import pytest
from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from deeco.modules.channels import availability, drafting, labelling, offers, service, waitlist
from deeco.modules.channels.adapters import SendError
from deeco.modules.channels.adapters.fake import FakeMailbox
from deeco.modules.channels.analysis import Extracted, VehicleCount
from deeco.modules.channels.mock_llm import FixedTransport
from deeco.modules.channels.models import Request
from deeco.modules.parking import service as parking
from deeco.modules.parking.schemas import VehicleType

from .test_offers import free_a_space, waiting_customer
from .test_waitlist import SETTINGS, sent


@pytest.fixture
def mailbox() -> FakeMailbox:
    return FakeMailbox()


@pytest.fixture
def wired(engine: Engine, mailbox: FakeMailbox) -> Iterator[FixedTransport]:
    transport = FixedTransport()
    adapter_for = lambda account: mailbox  # noqa: E731
    stops = [
        labelling.register(engine, SETTINGS, transport=transport),
        drafting.register(engine, SETTINGS, transport=transport),
        availability.register(engine),
        waitlist.register(engine, adapter_for, SETTINGS),
        offers.register(engine, adapter_for, SETTINGS),
    ]
    yield transport
    for stop in stops:
        stop()


def ask_for(session: Session, request_id: uuid.UUID, count: int) -> None:
    """The request's details now ask for `count` scooters, as after a customer's reply."""
    request = session.get(Request, request_id)
    assert request is not None and request.extracted
    extracted = Extracted.model_validate(request.extracted)
    counts = [VehicleCount(vehicle_type="scooter", count=count, text=f"{count} scooters")]
    request.extracted = extracted.model_copy(update={"vehicle_counts": counts}).model_dump(
        mode="json"
    )
    session.commit()


def entry_of(session: Session, tenant_id: uuid.UUID, request_id: uuid.UUID):
    entry_id = session.scalar(select(Request.waitlist_entry_id).where(Request.id == request_id))
    assert entry_id is not None
    return parking.get_waitlist_entry(session, tenant_id, entry_id)


def notices(mailbox: FakeMailbox) -> list:
    return [(key, m) for key, m in sent(mailbox, "new") if key.startswith("waitlist-several:")]


def test_a_queued_request_that_now_asks_for_two_leaves_the_queue_quietly(
    session: Session, account, wired, mailbox
) -> None:
    request_id, _ = waiting_customer(session, account, wired)
    before = len(mailbox.sent)

    ask_for(session, request_id, 2)
    availability.check_request(session, account.tenant_id, request_id, trigger="details_updated")

    entry = entry_of(session, account.tenant_id, request_id)
    assert (entry.status, entry.position) == ("withdrawn", None)
    assert entry.status_reason == availability.SEVERAL_VEHICLES_REASON
    assert parking.list_waitlist(session, account.tenant_id, VehicleType.SCOOTER) == []
    # No email: staff handle a request for several vehicles as any other.
    assert len(mailbox.sent) == before

    # Back to one vehicle: the request does not join again by itself (staff decide).
    ask_for(session, request_id, 1)
    availability.check_request(session, account.tenant_id, request_id, trigger="staff")
    assert parking.list_waitlist(session, account.tenant_id, VehicleType.SCOOTER) == []


def test_one_vehicle_again_keeps_the_entry(session: Session, account, wired, mailbox) -> None:
    request_id, _ = waiting_customer(session, account, wired)
    ask_for(session, request_id, 1)
    availability.check_request(session, account.tenant_id, request_id, trigger="staff")
    assert entry_of(session, account.tenant_id, request_id).position == 1


def test_a_held_space_keeps_the_entry_and_tells_staff_once(
    session: Session, engine: Engine, account, wired, mailbox
) -> None:
    request_id, _ = waiting_customer(session, account, wired)
    hold_id = free_a_space(session, account.tenant_id)

    ask_for(session, request_id, 2)
    availability.check_request(session, account.tenant_id, request_id, trigger="details_updated")

    entry = entry_of(session, account.tenant_id, request_id)
    assert (entry.status, entry.position) == ("offered", 1)
    assert parking.get_hold(session, account.tenant_id, hold_id).status == "offered"
    [(key, notice)] = notices(mailbox)
    assert key == waitlist.several_key(entry.id)
    number = service.get_request(session, account.tenant_id, request_id).request_number
    assert notice.subject == f"Waitlist: request #{number} now asks for 2 vehicles"
    assert "space S1-01 is held for it" in notice.body
    assert "leave the others for later" in notice.body
    assert f"https://staff.example/requests?request={request_id}" in notice.body

    # Another check, and the retry pass, send nothing more.
    availability.check_request(session, account.tenant_id, request_id, trigger="staff")
    waitlist.run_once(engine, lambda a: mailbox, app_base_url=None)
    assert len(notices(mailbox)) == 1


def test_a_failed_notice_is_sent_by_the_retry_pass(
    session: Session, engine: Engine, account, wired, mailbox
) -> None:
    request_id, _ = waiting_customer(session, account, wired)
    free_a_space(session, account.tenant_id)
    ask_for(session, request_id, 2)
    mailbox.fail_next = SendError("refused")
    availability.check_request(session, account.tenant_id, request_id, trigger="staff")
    assert notices(mailbox) == []

    waitlist.run_once(engine, lambda a: mailbox, app_base_url=None)
    assert len(notices(mailbox)) == 1
    waitlist.run_once(engine, lambda a: mailbox, app_base_url=None)
    assert len(notices(mailbox)) == 1


def test_no_notice_once_the_hold_has_ended(session: Session, account, wired, mailbox) -> None:
    request_id, _ = waiting_customer(session, account, wired)
    hold_id = free_a_space(session, account.tenant_id)
    parking.decline_hold(session, account.tenant_id, hold_id, reason="No answer", actor="staff")
    ask_for(session, request_id, 2)
    assert (
        waitlist.notify_several(
            session, account.tenant_id, request_id, lambda a: mailbox, app_base_url=None
        )
        is None
    )
    assert notices(mailbox) == []
