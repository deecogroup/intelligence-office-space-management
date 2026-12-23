"""One waitlist entry per vehicle of a request (US-08, DC-81).

Each vehicle of a request with no free space waits in its own type's queue, at the request's
time: a reply that adds a vehicle queues it, one that drops a vehicle withdraws its entry,
and staff get each vehicle's place, once per vehicle joining. DC-41 (one reply): the
customer is not emailed their places.
"""

import uuid
from collections.abc import Iterator

import pytest
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from deeco.modules.channels import (
    availability,
    drafting,
    labelling,
    offers,
    request_waitlist,
    service,
    templates,
    waitlist,
)
from deeco.modules.channels.adapters.fake import FakeMailbox
from deeco.modules.channels.analysis import Extracted, VehicleCount
from deeco.modules.channels.mock_llm import FixedTransport
from deeco.modules.channels.models import Request
from deeco.modules.parking import service as parking
from deeco.modules.parking.schemas import VehicleType

from .test_offers import free_a_space, waiting_customer
from .test_waitlist import SETTINGS, sent

# The queue as it works until the waiting list is removed (DC-100: off by default).
pytestmark = pytest.mark.usefixtures("auto_join_waitlist")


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


def ask_for(session: Session, request_id: uuid.UUID, **counts: int) -> None:
    """The request's details now ask for these vehicles, as after a customer's reply."""
    request = session.get(Request, request_id)
    assert request is not None and request.extracted
    extracted = Extracted.model_validate(request.extracted)
    rows = [VehicleCount(vehicle_type=t, count=n, text=f"{n} {t}s") for t, n in counts.items() if n]
    request.extracted = extracted.model_copy(update={"vehicle_counts": rows}).model_dump(
        mode="json"
    )
    session.commit()


def check(session: Session, account, request_id: uuid.UUID) -> None:
    availability.check_request(session, account.tenant_id, request_id, trigger="details_updated")


def entries(session: Session, account, request_id: uuid.UUID):
    return request_waitlist.entries(session, account.tenant_id, request_id)


def waitlist_emails(mailbox: FakeMailbox, prefix: str = "waitlist-joined:") -> list:
    return [(key, m) for key, m in sent(mailbox, "reply") if key.startswith(prefix)]


def test_a_second_vehicle_joins_in_the_request_s_place(
    session: Session, engine: Engine, account, wired, mailbox
) -> None:
    request_id, _ = waiting_customer(session, account, wired)
    # Another customer asks after this request.
    other = parking.join_waitlist(
        session,
        account.tenant_id,
        member_id=service.get_request(session, account.tenant_id, request_id).member_id,
        vehicle_type=VehicleType.SCOOTER,
        plate="59X1-999.99",
        request_id=None,
        actor="test",
    )
    session.commit()

    ask_for(session, request_id, scooter=2)
    check(session, account, request_id)

    first, second = entries(session, account, request_id)
    assert (first.request_vehicle, first.position) == (1, 1)
    assert (second.request_vehicle, second.position, second.plate) == (2, 2, None)
    assert parking.get_waitlist_entry(session, account.tenant_id, other.entry.id).position == 3

    # Staff are told both places, once; the customer gets no waitlist email (DC-41).
    assert waitlist_emails(mailbox) == []
    staff = [m for k, m in sent(mailbox, "new") if k == waitlist.staff_key(request_id, second.id)]
    assert len(staff) == 1
    assert "number 1" in staff[0].body and "number 2" in staff[0].body

    # Another check and the retry pass send nothing more.
    before = len(mailbox.sent)
    check(session, account, request_id)
    waitlist.run_once(engine, lambda a: mailbox, app_base_url=None)
    assert len(mailbox.sent) == before


def test_a_scooter_and_a_car_wait_in_both_queues(session: Session, account, wired, mailbox) -> None:
    request_id, _ = waiting_customer(session, account, wired)
    ask_for(session, request_id, scooter=1, car=1)
    check(session, account, request_id)

    found = entries(session, account, request_id)
    assert [(e.vehicle_type, e.position) for e in found] == [
        (VehicleType.SCOOTER, 1),
        (VehicleType.CAR, 1),
    ]
    assert waitlist_emails(mailbox) == []
    [notice] = [m for k, m in sent(mailbox, "new") if k.startswith(f"waitlist-staff:{request_id}:")]
    assert "car" in notice.body and "number 1" in notice.body


def test_a_changed_vehicle_type_moves_queue(session: Session, account, wired) -> None:
    request_id, _ = waiting_customer(session, account, wired)
    ask_for(session, request_id, car=1)
    check(session, account, request_id)

    scooter, car = entries(session, account, request_id)
    assert (scooter.status, scooter.status_reason) == ("withdrawn", parking.TYPE_CHANGED_REASON)
    assert (car.vehicle_type, car.position) == (VehicleType.CAR, 1)


def test_a_dropped_vehicle_leaves_the_queue(session: Session, account, wired, mailbox) -> None:
    request_id, _ = waiting_customer(session, account, wired)
    ask_for(session, request_id, scooter=2)
    check(session, account, request_id)
    before = len(mailbox.sent)

    ask_for(session, request_id, scooter=1)
    check(session, account, request_id)

    first, second = entries(session, account, request_id)
    assert first.position == 1
    assert (second.status, second.position) == ("withdrawn", None)
    assert second.status_reason == request_waitlist.VEHICLE_DROPPED_REASON
    assert len(mailbox.sent) == before  # no email for a vehicle dropped


def test_a_held_space_stays_with_its_vehicle(session: Session, account, wired, mailbox) -> None:
    request_id, _ = waiting_customer(session, account, wired)
    hold_id = free_a_space(session, account.tenant_id)

    ask_for(session, request_id, scooter=2)
    check(session, account, request_id)

    first, second = entries(session, account, request_id)
    assert (first.status, first.position) == ("offered", 1)
    assert parking.get_hold(session, account.tenant_id, hold_id).status == "offered"
    assert (second.status, second.position) == ("waiting", 2)

    # Back to one: the vehicle without the held space leaves.
    ask_for(session, request_id, scooter=1)
    check(session, account, request_id)
    first, second = entries(session, account, request_id)
    assert first.status == "offered" and second.status == "withdrawn"


def test_a_request_withdrawn_for_several_vehicles_joins_again(
    session: Session, account, wired, mailbox
) -> None:
    """DC-80 took such a request out of the queue; with one entry per vehicle it waits."""
    request_id, _ = waiting_customer(session, account, wired)
    [entry] = entries(session, account, request_id)
    parking.leave_waitlist(
        session,
        account.tenant_id,
        entry.id,
        status="withdrawn",
        reason=request_waitlist.SEVERAL_VEHICLES_REASON,
        actor="test",
    )
    ask_for(session, request_id, scooter=2)
    check(session, account, request_id)
    assert [e.position for e in request_waitlist.active(entries(session, account, request_id))] == [
        1,
        2,
    ]


def test_staff_removed_entry_does_not_join_again(session: Session, account, wired) -> None:
    request_id, _ = waiting_customer(session, account, wired)
    [entry] = entries(session, account, request_id)
    parking.leave_waitlist(
        session, account.tenant_id, entry.id, status="removed", reason="Rang", actor="staff"
    )
    ask_for(session, request_id, scooter=2)
    check(session, account, request_id)
    assert request_waitlist.active(entries(session, account, request_id)) == []


def test_the_places_email_in_both_languages() -> None:
    places = [
        templates.QueuePlace("scooter", "59X1-222.22", 2),
        templates.QueuePlace("car", None, 4),
    ]
    en = templates.waitlist_positions("en", places)
    assert "- scooter 59X1-222.22: number 2 in the queue for scooter spaces" in en.body
    assert "- car: number 4 in the queue for car spaces" in en.body
    vi = templates.waitlist_positions("vi", places)
    assert "- xe máy 59X1-222.22: vị trí số 2 trong danh sách chờ chỗ xe máy" in vi.body
    assert "- ô tô: vị trí số 4 trong danh sách chờ chỗ ô tô" in vi.body
    # One vehicle reads as before.
    one = templates.waitlist_positions("en", places[:1])
    assert one.subject == "Parking waitlist: you are number 2"


def test_pairing_matches_plates_first() -> None:
    from datetime import UTC, datetime

    from deeco.modules.parking.schemas import WaitlistEntryRead

    def entry(number: int, plate: str | None) -> WaitlistEntryRead:
        return WaitlistEntryRead(
            id=uuid.uuid4(),
            member_id=uuid.uuid4(),
            vehicle_type=VehicleType.SCOOTER,
            vehicle_id=None,
            plate=plate,
            company_id=uuid.uuid4(),
            request_id=None,
            request_vehicle=number,
            kind="new",
            swap_from_allocation_id=None,
            queued_at=datetime(2026, 12, 1, tzinfo=UTC),
            status="waiting",
            status_reason=None,
            position=number,
        )

    a, b = entry(1, "59X111111"), entry(2, None)
    vehicles = [
        request_waitlist.Waiting("scooter", "59X122222", 0),
        request_waitlist.Waiting("scooter", "59X111111", 1),
    ]
    pairs, spare = request_waitlist.pair(vehicles, [a, b])
    assert [e.id if e else None for _, e in pairs] == [b.id, a.id]
    assert spare == []
