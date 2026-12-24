"""US-09 (#50): a freed space is held for the first in the queue; the customer and staff are
told. Parking's own tests cover holds, decline and expiry in depth; these cover the Channels
side: the automatic "space held for you" email in the customer's thread, the staff "offer
ready" and "offer declined" emails, each sent once.
"""

import uuid
from collections.abc import Iterator
from datetime import timedelta

import pytest
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from deeco.modules.channels import availability, drafting, labelling, offers, service, waitlist
from deeco.modules.channels.adapters.fake import FakeMailbox
from deeco.modules.channels.mock_llm import FixedTransport
from deeco.modules.parking import service as parking
from deeco.modules.parking.schemas import VehicleType, ZoneCreate

from .conftest import CUSTOMER, MAILBOX
from .test_availability import ACK
from .test_waitlist import SETTINGS, email, ingest, scooter, sent

# The queue as it works until the waiting list is removed (DC-100: off by default).
pytestmark = pytest.mark.usefixtures("auto_join_waitlist")


@pytest.fixture
def mailbox() -> FakeMailbox:
    return FakeMailbox()


@pytest.fixture
def wired(engine: Engine, mailbox: FakeMailbox) -> Iterator[FixedTransport]:
    """As in the worker: labelling, drafting, the free-space check, the waitlist emails and
    the offer emails."""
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


def waiting_customer(session: Session, account, wired) -> tuple[uuid.UUID, str]:
    """A scooter request that joins the waitlist (the tenant has no scooter space yet)."""
    wired.items += [scooter(), {"body": ACK}]
    message = email()
    request_id = ingest(session, account, message)
    read = service.get_request(session, account.tenant_id, request_id)
    assert [e.position for e in read.waitlist] == [1]
    return request_id, message.external_thread_id


def free_a_space(session: Session, tenant_id: uuid.UUID) -> uuid.UUID:
    zone = parking.add_zone(
        session, tenant_id, ZoneCreate(name="S1", vehicle_type="scooter", capacity=1), "staff"
    )
    [space] = parking.list_spaces(session, tenant_id, zone_id=zone.id)
    assert space.hold is not None
    return space.hold.id


def test_the_preview_is_the_email_an_offer_then_sends(
    session: Session, account, wired, mailbox
) -> None:
    """#72: the Waitlist page shows this before staff offer; it saves and sends nothing."""
    request_id, _ = waiting_customer(session, account, wired)
    preview = offers.preview_offered(session, account.tenant_id, request_id, VehicleType.SCOOTER)
    assert preview.to == CUSTOMER
    assert parking.list_holds(session, account.tenant_id) == []
    assert not [k for k, _ in sent(mailbox, "reply") if k.startswith("offer-held:")]

    hold_id = free_a_space(session, account.tenant_id)
    [reply] = [m for k, m in sent(mailbox, "reply") if k == offers.customer_key(hold_id)]
    assert reply.body == preview.body
    hold = parking.get_hold(session, account.tenant_id, hold_id)
    assert preview.hold_until == hold.expires_at.astimezone(parking.TENANT_TIME_ZONE).date()


def test_a_held_space_emails_the_customer_and_staff_once(
    session: Session, account, wired, mailbox
) -> None:
    request_id, thread = waiting_customer(session, account, wired)
    hold_id = free_a_space(session, account.tenant_id)

    held = [(k, m) for k, m in sent(mailbox, "reply") if k == offers.customer_key(hold_id)]
    [(_, reply)] = held
    assert (reply.to, reply.thread_id) == (CUSTOMER, thread)
    assert reply.subject.endswith("Parking space")
    hold = parking.get_hold(session, account.tenant_id, hold_id)
    deadline = hold.expires_at.astimezone(parking.TENANT_TIME_ZONE).date()
    assert f"we are holding it for you until {deadline:%d/%m/%Y}" in reply.body
    assert "S1-001" not in reply.body  # the space type and the deadline only

    [(_, notice)] = [(k, m) for k, m in sent(mailbox, "new") if k == offers.staff_key(hold_id)]
    assert notice.to == [MAILBOX]
    number = service.get_request(session, account.tenant_id, request_id).request_number
    assert notice.subject == (
        f"Offer ready: scooter space S1-001 is held for request #{number} until {deadline:%d/%m/%Y}"
    )
    assert "They accepted: approve allocation" in notice.body
    assert "https://staff.example/waitlist" in notice.body

    # The retry pass sends nothing again.
    before = len(mailbox.sent)
    offers.run_once(
        session.get_bind(), lambda account: mailbox, app_base_url="https://staff.example"
    )
    assert len(mailbox.sent) == before


def test_a_declined_offer_tells_staff_where_the_space_went(
    session: Session, account, wired, mailbox
) -> None:
    request_id, _ = waiting_customer(session, account, wired)
    hold_id = free_a_space(session, account.tenant_id)
    parking.decline_hold(session, account.tenant_id, hold_id, "Found parking nearby", "staff")

    [(_, notice)] = [(k, m) for k, m in sent(mailbox, "new") if k == offers.ended_key(hold_id)]
    number = service.get_request(session, account.tenant_id, request_id).request_number
    assert notice.subject == f"Offer declined: request #{number} gave up scooter space S1-001"
    assert "Found parking nearby" in notice.body
    assert "Nobody else is waiting, so the space is free again." in notice.body
    assert parking.list_holds(session, account.tenant_id) == []


def test_an_entry_without_a_request_gets_no_email(
    session: Session, account, wired, mailbox, add_member
) -> None:
    other = add_member(session, account.tenant_id, "Other", "other@x.example")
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
    free_a_space(session, account.tenant_id)
    assert mailbox.sent == []


def test_the_offer_deadline_is_the_tenants_hold_length(
    session: Session, account, wired, mailbox
) -> None:
    from deeco.modules.parking.schemas import ParkingSettingsUpdate

    parking.update_settings(
        session, account.tenant_id, ParkingSettingsUpdate(offer_hold_days=5), "staff"
    )
    waiting_customer(session, account, wired)
    hold_id = free_a_space(session, account.tenant_id)
    hold = parking.get_hold(session, account.tenant_id, hold_id)
    deadline = hold.expires_at.astimezone(parking.TENANT_TIME_ZONE).date()
    assert deadline == parking.tenant_today() + timedelta(days=5)
    [(_, reply)] = [(k, m) for k, m in sent(mailbox, "reply") if k == offers.customer_key(hold_id)]
    assert f"{deadline:%d/%m/%Y}" in reply.body
