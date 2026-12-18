"""US-07 (#48): approve an allocation from a New space request on Service requests.

Code proposes the vehicle, start date, free space, card and confirmation; staff approve. The
allocation is saved with its start date and card, the approval is audited and the
confirmation goes out in the customer's thread. Nothing is allocated without approval.
Uses the Parking seed (PostgreSQL): C1-005 is the only free car space, car-em
(51A-999.01) has no space, cards 0009 to 0012 are in stock, Anh is Acme's administrator.
"""

import os
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from deeco.core.tenancy import set_tenant
from deeco.modules.channels import request_waitlist, service, statuses
from deeco.modules.channels.adapters import SendError
from deeco.modules.channels.adapters.fake import FakeMailbox
from deeco.modules.channels.models import ReplyDraft, Request, RequestMessage
from deeco.modules.channels.schemas import ChannelMessage
from deeco.modules.parking import seed as parking_seed
from deeco.modules.parking.models import Allocation, Card, Space
from deeco.modules.parking.schemas import VehicleType
from deeco.modules.parking.service import (
    get_hold,
    join_waitlist,
    offer_free_space,
    tenant_today,
)

pytestmark = pytest.mark.skipif(
    not os.getenv("TEST_DATABASE_URL"), reason="Parking needs PostgreSQL: set TEST_DATABASE_URL"
)

BEBEE = parking_seed.BEBEE_TENANT_ID
HEADERS = {"X-Tenant-Id": str(BEBEE)}
SENDER = "anh@acme.example"
START = tenant_today() + timedelta(days=3)
C1_05 = str(parking_seed.seed_id(BEBEE, "space:C1-05"))
C1 = str(parking_seed.seed_id(BEBEE, "zone:C1"))
EM_CAR = str(parking_seed.seed_id(BEBEE, "vehicle:car-em"))


def _extracted(plate: str | None = "51A-999.01", start=START) -> dict:
    day = start.strftime("%d/%m/%Y")
    return {
        "vehicle_type": "car",
        "plate": {"text": plate, "normalized": plate, "verified": True} if plate else None,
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
        "vehicle_owner": "Võ Thị Em",
        "owner_email": "em@acme.example",
        "vehicle_model": "Hyundai Accent",
    }


@pytest.fixture
def mailbox(client: TestClient) -> FakeMailbox:
    box = FakeMailbox()
    client.app.state.mailboxes = lambda account: box
    return box


@pytest.fixture
def make_request(client: TestClient):
    """A New space request from Anh, labelled, with an AI draft ready."""
    engine = client.app.state.engine
    with Session(engine) as session:
        parking_seed.seed(session)
        set_tenant(session, BEBEE)
        account = service.create_channel_account(
            session,
            BEBEE,
            channel="email",
            external_id="parking@bebee.example",
            display_name="BeBee parking",
            secret_ref=None,
            actor="system",
        )

    def make(*, type_="new_space", extracted=None, language="en", sender=SENDER) -> str:
        with Session(engine) as session:
            set_tenant(session, BEBEE)
            n = uuid.uuid4().hex[:8]
            result = service.ingest(
                session,
                account,
                ChannelMessage(
                    channel="email",
                    external_message_id=f"msg-{n}",
                    external_thread_id=f"thread-{n}",
                    direction="in",
                    sender_external_id=sender,
                    sender_name="Anh",
                    received_at=datetime.now(UTC),
                    subject="Parking space",
                    body_text="Please register a car space for 51A-999.01.",
                    external_ref=f"{n}@acme.example",
                ),
            )
            request = session.get(Request, result.request_id)
            request.type, request.type_source, request.language = type_, "ai", language
            request.extracted = extracted if extracted is not None else _extracted()
            session.commit()
            service.set_request_status(
                session, BEBEE, result.request_id, statuses.AI_DRAFT_READY, "system"
            )
            session.commit()
            return str(result.request_id)

    return make


def proposal(client: TestClient, request_id: str, **params) -> dict:
    response = client.get(f"/api/v1/requests/{request_id}/approval", params=params, headers=HEADERS)
    assert response.status_code == 200, response.text
    return response.json()


def approve(client: TestClient, request_id: str, body: dict, **overrides):
    payload = {
        # None for a new vehicle: the test passes `new_vehicle` instead.
        "vehicle_id": (body["vehicle"] or {}).get("id"),
        "space_id": body["space_id"],
        "start_date": body["start_date"],
        "card_code": body["card_code"],
        "reply_body": body["reply"]["body"],
        "idempotency_key": "approve-key-1",
    } | overrides
    return client.post(f"/api/v1/requests/{request_id}/approve", json=payload, headers=HEADERS)


def allocations(client: TestClient, request_id: str) -> list[Allocation]:
    with Session(client.app.state.engine) as session:
        set_tenant(session, BEBEE)
        return list(
            session.scalars(
                select(Allocation).where(Allocation.source_request_id == uuid.UUID(request_id))
            )
        )


def test_code_proposes_vehicle_space_card_and_confirmation(client, make_request) -> None:
    request_id = make_request()
    body = proposal(client, request_id)
    assert body["vehicle"]["id"] == EM_CAR
    assert body["start_date"] == START.isoformat()
    assert body["start_date_source"] == "requested"
    assert body["space_id"] == C1_05
    assert body["card_code"] == "0009" and body["card_source"] == "stock"
    assert {c["level"] for c in body["checks"]} == {"ok"}
    reply = body["reply"]
    assert reply["to"] == SENDER
    for value in ("C1-005", START.strftime("%d/%m/%Y"), "0009", "51A-999.01"):
        assert value in reply["body"]
    basis = "full month" if START.day < 15 else "half a month"
    assert basis in reply["body"]
    # Looking is not approving.
    assert allocations(client, request_id) == []


def test_reply_is_in_vietnamese_for_a_vietnamese_request(client, make_request) -> None:
    request_id = make_request(language="vi")
    reply = proposal(client, request_id)["reply"]
    assert reply["language"] == "vi" and "Mã thẻ xe: 0009" in reply["body"]


def test_approve_saves_the_allocation_and_sends_the_confirmation(
    client, make_request, mailbox
) -> None:
    request_id = make_request()
    body = proposal(client, request_id)
    edited = body["reply"]["body"].replace("Thank you", "Many thanks")
    response = approve(client, request_id, body, reply_body=edited)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["sent"] is True
    assert result["allocation"]["space_number"] == "C1-005"
    assert result["allocation"]["card_code"] == "0009"
    assert result["allocation"]["start_date"] == START.isoformat()
    assert result["request"]["status"] == statuses.SENT
    assert [a["allocation_id"] for a in result["request"]["allocations"]] == [
        result["allocation"]["allocation_id"]
    ]
    [(_, kind, reply, _)] = mailbox.sent
    assert (kind, reply.to, reply.body) == ("reply", SENDER, edited)
    [saved] = allocations(client, request_id)
    assert saved.approved_by == "dev-staff"


def test_staff_type_the_card_code_the_building_issued(client, make_request, mailbox) -> None:
    request_id = make_request()
    body = proposal(client, request_id, card_code="b-777")
    assert body["card_code"] == "B-777" and body["card_source"] == "staff"
    assert "B-777" in body["reply"]["body"]
    result = approve(client, request_id, body).json()
    assert result["allocation"]["card_code"] == "B-777"
    with Session(client.app.state.engine) as session:
        set_tenant(session, BEBEE)
        card = session.scalar(select(Card).where(Card.code == "B-777"))
        assert card.status == "active"


def test_space_taken_meanwhile_is_refused_and_nothing_is_saved(
    client, make_request, mailbox
) -> None:
    first, second = make_request(), make_request()
    body_first, body_second = proposal(client, first), proposal(client, second)
    assert approve(client, first, body_first).status_code == 200
    # The second request was proposed the same space before the first was approved.
    response = approve(client, second, body_second, idempotency_key="approve-key-2")
    assert response.status_code == 409
    assert "C1-005" in response.json()["detail"]
    assert allocations(client, second) == []
    assert len(mailbox.sent) == 1
    # C1-005 was the only free car space: nothing is left to take, in C1 or anywhere.
    for params in ({}, {"zone_id": C1}):
        again = proposal(client, second, **params)
        assert again["space_id"] is None and again["space"] is None
        assert any(c["key"] == "space" and c["level"] == "block" for c in again["checks"])


def test_staff_pick_a_zone_and_code_takes_its_first_free_space(client, make_request) -> None:
    """DC-98: the screen offers the zones of the vehicle's type with their free spaces;
    staff pick one (or none) and code takes the space, which the reply names."""
    request_id = make_request()
    body = proposal(client, request_id)
    assert [(z["zone_name"], z["free_count"]) for z in body["zones"]] == [("C1", 1)]
    assert body["zone_id"] is None
    assert body["space"]["number"] == "C1-005" and body["space_id"] == C1_05
    with Session(client.app.state.engine) as session:
        parking_seed.seed_free_spaces(session, BEBEE)
        session.commit()
    c2 = str(parking_seed.seed_id(BEBEE, "zone:C2"))
    picked = proposal(client, request_id, zone_id=c2)
    assert picked["zone_id"] == c2
    assert (picked["space"]["number"], picked["space"]["zone_name"]) == ("C2-001", "C2")
    assert "C2-001" in picked["reply"]["body"]
    assert [(z["zone_name"], z["free_count"]) for z in picked["zones"]] == [("C1", 1), ("C2", 10)]
    result = approve(client, request_id, picked).json()
    assert result["allocation"]["space_number"] == "C2-001"


def test_a_full_zone_blocks_and_asks_for_another(client, make_request) -> None:
    request_id = make_request()
    with Session(client.app.state.engine) as session:
        from deeco.modules.parking.schemas import ZoneCreate
        from deeco.modules.parking.service import add_zone

        set_tenant(session, BEBEE)
        full = add_zone(
            session, BEBEE, ZoneCreate(name="C9", vehicle_type="car", capacity=1), "staff"
        )
        session.execute(
            update(Space)
            .where(Space.zone_id == full.id)
            .values(status="disabled", disabled_reason="x")
        )
        session.commit()
    body = proposal(client, request_id, zone_id=str(full.id))
    assert body["space"] is None and body["reply"] is None
    [check] = [c for c in body["checks"] if c["key"] == "zone_full"]
    assert check["level"] == "block"
    assert check["text"] == (f"No free space in zone C9 from {START:%d/%m/%Y}. Pick another zone.")
    # A zone of another type (or deleted) is no pick: any zone.
    other = proposal(client, request_id, zone_id=str(parking_seed.seed_id(BEBEE, "zone:S1")))
    assert other["zone_id"] is None and other["space"]["number"] == "C1-005"


def test_failed_send_keeps_the_allocation_and_retry_sends_once(
    client, make_request, mailbox
) -> None:
    request_id = make_request()
    body = proposal(client, request_id)
    mailbox.fail_next = SendError("invalid_recipient")
    result = approve(client, request_id, body).json()
    assert result["sent"] is False and result["send_error"]
    assert result["request"]["status"] == statuses.AI_DRAFT_READY
    assert len(allocations(client, request_id)) == 1
    # The screen now shows what was saved, so the reply confirms the same space and card.
    after = proposal(client, request_id)
    assert after["approved"] and after["space_id"] == body["space_id"]
    assert after["reply"]["body"] == body["reply"]["body"]
    # Try sending again: the allocation is kept, not made twice.
    retry = approve(client, request_id, after).json()
    assert retry["sent"] is True
    assert retry["allocation"]["allocation_id"] == result["allocation"]["allocation_id"]
    assert len(allocations(client, request_id)) == 1
    assert len(mailbox.sent) == 1


def test_approving_a_waiting_customer_takes_them_off_the_queue(
    client, make_request, mailbox
) -> None:
    """US-08: a request on the waitlist that staff approve leaves the queue (`allocated`),
    so everyone behind it moves up."""
    request_id = make_request()
    with Session(client.app.state.engine) as session:
        set_tenant(session, BEBEE)
        request = session.get(Request, uuid.UUID(request_id))
        assert request is not None and request.member_id is not None
        joined = join_waitlist(
            session,
            BEBEE,
            member_id=request.member_id,
            vehicle_type=VehicleType.CAR,
            plate="51A-999.01",
            request_id=request.id,
            actor="test",
        )
        request_waitlist.link(session, BEBEE, request.id, joined.entry.id, "test")
        session.commit()
    assert proposal(client, request_id)  # the screen still opens for a waiting request

    result = approve(client, request_id, proposal(client, request_id)).json()
    assert result["sent"] is True
    [waiting] = result["request"]["waitlist"]
    assert (waiting["status"], waiting["position"]) == ("allocated", None)


def test_a_space_held_for_the_customer_is_proposed_and_converted(
    client, make_request, mailbox
) -> None:
    """US-09: the space held for the request's waitlist entry is proposed to staff (it is not
    free for anyone else), and approving it turns the hold into the allocation."""
    request_id = make_request()
    other_id = make_request()
    with Session(client.app.state.engine) as session:
        set_tenant(session, BEBEE)
        request = session.get(Request, uuid.UUID(request_id))
        joined = join_waitlist(
            session,
            BEBEE,
            member_id=request.member_id,
            vehicle_type=VehicleType.CAR,
            plate="51A-999.01",
            request_id=request.id,
            actor="test",
        )
        request_waitlist.link(session, BEBEE, request.id, joined.entry.id, "test")
        session.commit()
        hold = offer_free_space(session, BEBEE, VehicleType.CAR, "staff")
    assert hold.space_id == uuid.UUID(C1_05)

    body = proposal(client, request_id)
    assert body["space_id"] == C1_05
    held = next(c for c in body["checks"] if c["key"] == "held")
    assert held["level"] == "ok"
    assert held["text"].startswith("Space C1-005 is held for this customer from the waitlist")
    # Nobody else is offered the held space.
    assert proposal(client, other_id)["free_count"] == 0

    result = approve(client, request_id, body).json()
    assert result["sent"] is True
    with Session(client.app.state.engine) as session:
        set_tenant(session, BEBEE)
        assert get_hold(session, BEBEE, hold.id).status == "converted"
    assert [e["status"] for e in result["request"]["waitlist"]] == ["allocated"]


def test_short_notice_needs_confirmation(client, make_request, mailbox) -> None:
    today = tenant_today()
    request_id = make_request(extracted=_extracted(start=today))
    body = proposal(client, request_id)
    assert any(c["key"] == "start_date" and c["level"] == "confirm" for c in body["checks"])
    response = approve(client, request_id, body)
    assert response.status_code == 422
    assert response.json()["code"] == "confirmation_required"
    assert allocations(client, request_id) == []
    assert approve(client, request_id, body, confirm_short_notice=True).status_code == 200


NEW_PLATE = "51B1-129.97"


def new_vehicle(body: dict, **fields) -> dict:
    """The approve fields for the proposed new vehicle."""
    suggested = body["vehicle_to_create"]
    return {
        "vehicle_id": None,
        "new_vehicle": {
            "plate": suggested["plate"],
            "vehicle_type": suggested["vehicle_type"],
            "brand_model": suggested["brand_model"],
            "plate_confirmed": True,
        }
        | fields,
    }


def directory_vehicles(client: TestClient, plate: str) -> list:
    from deeco.modules.directory.models import Vehicle

    with Session(client.app.state.engine) as session:
        set_tenant(session, BEBEE)
        return list(session.scalars(select(Vehicle).where(Vehicle.plate_raw == plate)))


def test_a_plate_not_in_admin_is_proposed_as_a_new_vehicle(client, make_request) -> None:
    request_id = make_request(extracted=_extracted(plate=NEW_PLATE))
    body = proposal(client, request_id)
    assert body["vehicle"] is None
    suggested = body["vehicle_to_create"]
    assert (suggested["plate"], suggested["vehicle_type"], suggested["brand_model"]) == (
        NEW_PLATE,
        "car",
        "Hyundai Accent",
    )
    vehicle = next(c for c in body["checks"] if c["key"] == "vehicle")
    assert vehicle["level"] == "note" and "is new" in vehicle["text"]
    assert not [c for c in body["checks"] if c["level"] == "block"]
    # The confirmation already names the new plate and the free car space.
    assert body["space_id"] == C1_05 and NEW_PLATE in body["reply"]["body"]
    # Staff may still pick one of the company's vehicles instead.
    picked = proposal(client, request_id, vehicle_id=EM_CAR)
    assert picked["vehicle"]["id"] == EM_CAR and picked["vehicle_to_create"] is None


def test_staff_choose_car_or_scooter_for_the_new_vehicle(client, make_request) -> None:
    extracted = _extracted(plate=NEW_PLATE) | {"vehicle_type": None}
    request_id = make_request(extracted=extracted)
    body = proposal(client, request_id)
    assert body["vehicle_to_create"]["vehicle_type"] is None
    space = next(c for c in body["checks"] if c["key"] == "space")
    assert space["level"] == "block" and "new vehicle" in space["text"]
    chosen = proposal(client, request_id, new_vehicle_type="car")
    assert chosen["vehicle_to_create"]["vehicle_type"] == "car"
    assert chosen["space_id"] == C1_05


def test_approving_adds_the_new_vehicle_and_its_space_once(client, make_request, mailbox) -> None:
    request_id = make_request(extracted=_extracted(plate=NEW_PLATE))
    body = proposal(client, request_id)
    # The reply fails first: the vehicle and the allocation are kept.
    mailbox.fail_next = SendError("invalid_recipient")
    first = approve(client, request_id, body, **new_vehicle(body)).json()
    assert first["sent"] is False
    [vehicle] = directory_vehicles(client, NEW_PLATE)
    assert (vehicle.vehicle_type, vehicle.brand_model) == ("car", "Hyundai Accent")
    [allocation] = allocations(client, request_id)
    assert allocation.space_id == uuid.UUID(C1_05)
    # Approving again with the same new vehicle only sends the reply.
    again = approve(client, request_id, body, **new_vehicle(body)).json()
    assert again["sent"] is True
    assert again["allocation"]["allocation_id"] == first["allocation"]["allocation_id"]
    assert len(directory_vehicles(client, NEW_PLATE)) == 1
    assert len(allocations(client, request_id)) == 1


def _vehicle_owner(client: TestClient, plate: str) -> str:
    from deeco.modules.directory.models import Member

    [vehicle] = directory_vehicles(client, plate)
    with Session(client.app.state.engine) as session:
        set_tenant(session, BEBEE)
        return session.get(Member, vehicle.member_id).email


def test_the_new_vehicle_is_added_for_the_owner_the_email_names(
    client, make_request, mailbox
) -> None:
    # Anh (the sender, an administrator) asks for Em's car: the vehicle is Em's, not Anh's.
    request_id = make_request(extracted=_extracted(plate=NEW_PLATE))
    body = proposal(client, request_id)
    suggested = body["vehicle_to_create"]
    assert (suggested["owner_name"], suggested["owner_email"]) == ("Võ Thị Em", "em@acme.example")
    owner = next(c for c in body["checks"] if c["key"] == "owner")
    assert owner["level"] == "ok" and "Võ Thị Em" in owner["text"]
    # The screen and the confirmation say whose the vehicle is.
    assert (body["owner_name"], body["owner_email"]) == ("Võ Thị Em", "em@acme.example")
    assert "Vehicle owner: Võ Thị Em\n" in body["reply"]["body"]
    assert approve(client, request_id, body, **new_vehicle(body)).json()["sent"] is True
    assert _vehicle_owner(client, NEW_PLATE) == "em@acme.example"
    # Approved: the screen still names the owner.
    assert proposal(client, request_id)["owner_name"] == "Võ Thị Em"


def test_the_sender_is_the_owner_only_when_the_email_says_it_is_theirs(
    client, make_request, mailbox
) -> None:
    extracted = _extracted(plate=NEW_PLATE) | {
        "vehicle_owner": None,
        "owner_email": None,
        "owner_is_sender": True,
    }
    request_id = make_request(extracted=extracted)
    body = proposal(client, request_id)
    assert body["vehicle_to_create"]["owner_email"] == SENDER
    assert approve(client, request_id, body, **new_vehicle(body)).json()["sent"] is True
    assert _vehicle_owner(client, NEW_PLATE) == SENDER


def test_an_owner_named_without_an_email_is_found_by_name(client, make_request, mailbox) -> None:
    # "vo thi em", no email: the one Acme member with that name, accents or not.
    extracted = _extracted(plate=NEW_PLATE) | {"vehicle_owner": "vo thi em", "owner_email": None}
    request_id = make_request(extracted=extracted)
    body = proposal(client, request_id)
    suggested = body["vehicle_to_create"]
    assert (suggested["owner_name"], suggested["owner_email"]) == ("Võ Thị Em", "em@acme.example")
    assert (body["owner_name"], body["owner_email"]) == ("Võ Thị Em", "em@acme.example")
    owner = next(c for c in body["checks"] if c["key"] == "owner")
    assert owner["level"] == "ok" and "found by the name" in owner["text"]
    assert approve(client, request_id, body, **new_vehicle(body)).json()["sent"] is True
    assert _vehicle_owner(client, NEW_PLATE) == "em@acme.example"


def test_an_email_no_member_has_falls_back_to_the_name(client, make_request, mailbox) -> None:
    # The customer wrote an address no member has; the name still finds Em (DC-41).
    extracted = _extracted(plate=NEW_PLATE) | {
        "vehicle_owner": "Võ Thị Em",
        "owner_email": "nobody@acme.example",
    }
    body = proposal(client, make_request(extracted=extracted))
    assert body["owner_name"] == "Võ Thị Em"
    owner = next(c for c in body["checks"] if c["key"] == "owner")
    assert owner["level"] == "ok" and "found by the name" in owner["text"]
    assert "@" not in owner["text"]


@pytest.mark.parametrize(
    ("named", "owner_email", "words"),
    [
        # No member of Acme has the name (Chi is Lotus's): staff add the owner in Directory.
        # The owner's email is never asked for (DC-41).
        ("Phan Văn Tý", None, "Owner: Phan Văn Tý, but no active member of"),
        ("Lê Minh Chi", None, "Owner: Lê Minh Chi, but no active member of"),
        # An email no member has, and no name: the email is all there is.
        (None, "nobody@acme.example", "Owner: nobody@acme.example, but no active member"),
        # Another company's member's email wins over the name.
        ("Võ Thị Em", "chi@lotus.example", "Lotus"),
    ],
)
def test_approval_waits_for_an_owner_of_the_company(
    client, make_request, mailbox, named, owner_email, words
) -> None:
    # No owner's email (and not the sender's own), an unknown one, or another company's.
    request_id = make_request(
        extracted=_extracted(plate=NEW_PLATE) | {"vehicle_owner": named, "owner_email": owner_email}
    )
    body = proposal(client, request_id)
    assert body["vehicle_to_create"]["member_id"] is None
    # No owner shown on the Owner line until the owner is a member of the company.
    assert (body["owner_name"], body["owner_email"]) == (None, None)
    # The confirmation names the owner the email gives, never an email no member has.
    if named:
        assert f"- Vehicle owner: {named}\n" in body["reply"]["body"]
    if owner_email:
        assert owner_email not in body["reply"]["body"]
    owner = next(c for c in body["checks"] if c["key"] == "owner")
    assert owner["level"] == "block" and words in owner["text"]
    response = approve(client, request_id, body, **new_vehicle(body))
    assert response.status_code == 422
    assert directory_vehicles(client, NEW_PLATE) == []
    assert allocations(client, request_id) == []


def test_another_owner_of_a_registered_vehicle_is_noted(client, make_request) -> None:
    # Em's car, but the email names Bình as its owner.
    request_id = make_request(extracted=_extracted() | {"owner_email": "binh@acme.example"})
    body = proposal(client, request_id)
    assert body["vehicle"]["id"] == EM_CAR
    # The vehicle stays Em's in Ops Hub: the screen and the confirmation name Em.
    assert body["owner_name"] == "Võ Thị Em"
    assert "Vehicle owner: Võ Thị Em\n" in body["reply"]["body"]
    owner = next(c for c in body["checks"] if c["key"] == "owner")
    assert owner["level"] == "note" and "Võ Thị Em" in owner["text"]


def test_a_plate_of_another_company_shows_who_has_it(client, make_request, mailbox) -> None:
    # Chi's Mazda CX-5 at Lotus; the email comes from Anh at Acme.
    request_id = make_request(extracted=_extracted(plate="51F-246.80"))
    body = proposal(client, request_id)
    assert body["vehicle"] is None and body["vehicle_to_create"] is None
    registered = body["plate_registered"]
    assert (registered["member_name"], registered["brand_model"], registered["same_company"]) == (
        "Lê Minh Chi",
        "Mazda CX-5",
        False,
    )
    vehicle = next(c for c in body["checks"] if c["key"] == "vehicle")
    assert vehicle["level"] == "block"
    assert "Lê Minh Chi" in vehicle["text"] and "Mazda CX-5" in vehicle["text"]
    # Approving it as a new vehicle is refused: it would move a vehicle between companies.
    body["vehicle_to_create"] = {
        "plate": "51F-246.80",
        "vehicle_type": "car",
        "brand_model": None,
    }
    body["space_id"], body["card_code"], body["reply"] = C1_05, "0009", {"body": "Confirmed."}
    response = approve(client, request_id, body, **new_vehicle(body))
    assert response.status_code == 422
    assert allocations(client, request_id) == []


def test_a_different_brand_in_the_email_is_shown(client, make_request) -> None:
    # Em's car is a Hyundai Accent in Admin; the email says Toyota Camry.
    request_id = make_request(extracted=_extracted() | {"vehicle_model": "Toyota Camry"})
    body = proposal(client, request_id)
    assert body["vehicle"]["id"] == EM_CAR
    model = next(c for c in body["checks"] if c["key"] == "vehicle_model")
    assert model["level"] == "note"
    assert "Toyota Camry" in model["text"] and "Hyundai Accent" in model["text"]
    assert body["plate_registered"]["same_company"] is True


def test_a_failed_approval_adds_no_vehicle(client, make_request, mailbox) -> None:
    request_id = make_request(extracted=_extracted(plate=NEW_PLATE))
    body = proposal(client, request_id)
    # The card code is already used: the allocation is refused, so the vehicle is not kept.
    with Session(client.app.state.engine) as session:
        set_tenant(session, BEBEE)
        used = session.scalars(select(Card.code).where(Card.status != "in_stock")).first()
    assert used is not None
    response = approve(client, request_id, body, card_code=used, **new_vehicle(body))
    assert response.status_code >= 400
    assert directory_vehicles(client, NEW_PLATE) == []
    assert allocations(client, request_id) == []


def test_only_new_space_requests_are_approved_here(client, make_request) -> None:
    request_id = make_request(type_="fee_dispute")
    response = client.get(f"/api/v1/requests/{request_id}/approval", headers=HEADERS)
    assert response.status_code == 422


DRAFT_BODY = (
    "Dear customer,\n\nThank you, we have received request 1.\n\nKind regards,\nBeBee Parking"
)


def add_draft(client: TestClient, request_id: str) -> str:
    """The request's current AI draft, as drafting (US-04) leaves it."""
    with Session(client.app.state.engine) as session:
        set_tenant(session, BEBEE)
        message = session.scalar(
            select(RequestMessage).where(RequestMessage.request_id == uuid.UUID(request_id))
        )
        draft = ReplyDraft(
            tenant_id=BEBEE,
            request_id=message.request_id,
            message_id=message.id,
            language="en",
            trigger="auto",
            instruction="acknowledge",
            status="current",
            subject="Re: Parking space",
            body=DRAFT_BODY,
            prompt_version="test",
        )
        session.add(draft)
        session.commit()
        return str(draft.id)


def test_the_ai_draft_is_offered_beside_the_confirmation(client, make_request) -> None:
    # No plate in the email: no vehicle and none to add, so no confirmation yet.
    request_id = make_request(extracted=_extracted(plate=None))
    assert proposal(client, request_id)["ai_draft"] is None
    draft_id = add_draft(client, request_id)
    body = proposal(client, request_id)
    # No vehicle yet, so no confirmation: the AI draft is there for the reply box.
    assert body["reply"] is None
    assert body["ai_draft"] == {
        "id": draft_id,
        "language": "en",
        "subject": "Re: Parking space",
        "body": DRAFT_BODY,
    }
    picked = proposal(client, request_id, vehicle_id=EM_CAR)
    assert picked["reply"] is not None and picked["ai_draft"]["id"] == draft_id


def test_approving_with_the_ai_draft_marks_it_sent(client, make_request, mailbox) -> None:
    request_id = make_request()
    draft_id = add_draft(client, request_id)
    body = proposal(client, request_id)
    response = approve(client, request_id, body, reply_body=DRAFT_BODY, draft_id=draft_id)
    assert response.status_code == 200, response.text
    assert response.json()["sent"] is True
    [(_, _, reply, _)] = mailbox.sent
    # The greeting names the member and company (code, `greeting.py`); the rest is the
    # draft as written.
    first, rest = reply.body.split("\n", 1)
    assert first.startswith("Dear ") and first != DRAFT_BODY.split("\n", 1)[0]
    assert rest == DRAFT_BODY.split("\n", 1)[1]
    with Session(client.app.state.engine) as session:
        set_tenant(session, BEBEE)
        assert session.get(ReplyDraft, uuid.UUID(draft_id)).status == "sent"


def test_any_member_of_the_company_may_ask_for_a_space(client, make_request, mailbox) -> None:
    # Binh is an Acme member, not an administrator: a matched member may ask too.
    request_id = make_request(sender="binh@acme.example")
    body = proposal(client, request_id)
    [check] = [c for c in body["checks"] if c["key"] == "sender"]
    assert check == {
        "key": "sender",
        "level": "ok",
        "text": "Sender is allowed to request for Công ty TNHH Acme",
    }
    response = approve(client, request_id, body)
    assert response.status_code == 200, response.text


def test_the_lease_limit_is_checked_before_approving(client, make_request, mailbox) -> None:
    from deeco.modules.directory import service as directory
    from deeco.modules.directory.schemas import CompanyUpdate

    # Acme's lease allows 3 cars and it holds 2.
    request_id = make_request()
    body = proposal(client, request_id)
    limit = next(c for c in body["checks"] if c["key"] == "space_limit")
    assert limit["level"] == "ok" and "uses 2 of 3 car spaces" in limit["text"]

    with Session(client.app.state.engine) as session:
        set_tenant(session, BEBEE)
        acme = parking_seed.seed_id(BEBEE, "company:acme")
        directory.update_company(session, BEBEE, acme, CompanyUpdate(car_space_limit=2), "staff")
    full = proposal(client, request_id)
    limit = next(c for c in full["checks"] if c["key"] == "space_limit")
    assert limit["level"] == "block" and "already uses 2 of 2 car spaces" in limit["text"]
    # The request page says the lease is full, not only that the building has a space.
    assert approve(client, request_id, full).status_code == 422
    assert allocations(client, request_id) == []


# Several vehicles approved together (DC-41)


def _two_scooters(plates=("59X1-111.11", "59X1-222.22")) -> dict:
    extracted = _extracted(plate=None)
    extracted |= {
        "vehicle_type": "scooter",
        "vehicle_owner": None,
        "vehicle_model": None,
        "vehicles": [
            {
                "vehicle_type": "scooter",
                "vehicle_owner": owner,
                "owner_email": email,
                "plate": {
                    "text": plate,
                    "normalized": plate.replace("-", "").replace(".", ""),
                    "verified": True,
                },
                "vehicle_model": model,
                "missing_fields": [],
            }
            for plate, owner, email, model in zip(
                plates,
                ("Trần Thị Bình", "Ngô Thùy Linh"),
                ("binh@acme.example", "linh@acme.example"),
                ("Honda Lead", "Yamaha Janus"),
                strict=True,
            )
        ],
        "duplicate_plates": [],
    }
    if plates[0] == plates[1]:
        extracted["duplicate_plates"] = [plates[0].replace("-", "").replace(".", "")]
    return extracted


def _free_scooters(client: TestClient, limit: int | None = None) -> None:
    """Zone S2's free scooter spaces (S1 is full in the seed), and Acme's scooter lease
    limit (3 in the seed; None removes it)."""
    from deeco.modules.directory import service as directory
    from deeco.modules.directory.schemas import CompanyUpdate

    with Session(client.app.state.engine) as session:
        parking_seed.seed_free_spaces(session, BEBEE)
        session.commit()
        directory.update_company(
            session,
            BEBEE,
            parking_seed.seed_id(BEBEE, "company:acme"),
            CompanyUpdate(scooter_space_limit=limit),
            "test",
        )


def proposal_all(client: TestClient, request_id: str, choices: dict | None = None) -> dict:
    response = client.post(
        f"/api/v1/requests/{request_id}/approval-all", json=choices or {}, headers=HEADERS
    )
    assert response.status_code == 200, response.text
    return response.json()


def _approve_all_body(body: dict) -> dict:
    lines = []
    for line in body["lines"]:
        q = line["proposal"]
        lines.append(
            {
                "index": line["index"],
                "new_vehicle": {
                    "plate": q["vehicle_to_create"]["plate"],
                    "vehicle_type": "scooter",
                    "brand_model": q["vehicle_to_create"]["brand_model"],
                    "plate_confirmed": True,
                },
                "space_id": q["space_id"],
                "card_code": q["card_code"],
            }
        )
    return {
        "start_date": body["start_date"],
        "lines": lines,
        "reply_body": body["reply"]["body"],
        "idempotency_key": "approve-all-key-1",
    }


def test_every_vehicle_gets_its_own_space_and_card_and_one_confirmation(
    client, make_request, mailbox
) -> None:
    request_id = make_request(extracted=_two_scooters())
    _free_scooters(client)
    body = proposal_all(client, request_id)
    assert {c["level"] for c in body["checks"]} == {"ok"}
    first, second = (line["proposal"] for line in body["lines"])
    assert first["space_id"] and second["space_id"]
    assert first["space_id"] != second["space_id"]
    assert (first["card_code"], second["card_code"]) == ("0009", "0010")
    reply = body["reply"]["body"]
    assert "We confirm 2 parking spaces" in reply
    assert "59X1-111.11" in reply and "59X1-222.22" in reply
    assert allocations(client, request_id) == []

    response = client.post(
        f"/api/v1/requests/{request_id}/approve-all", json=_approve_all_body(body), headers=HEADERS
    )
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["sent"] is True
    assert result["request"]["status"] == statuses.SENT
    assert sorted(a["card_code"] for a in result["allocations"]) == ["0009", "0010"]
    assert len(allocations(client, request_id)) == 2
    # One email for both vehicles.
    assert len(mailbox.sent) == 1

    # Approving again sends nothing more and allocates nothing more.
    again = client.post(
        f"/api/v1/requests/{request_id}/approve-all", json=_approve_all_body(body), headers=HEADERS
    )
    assert again.status_code in (200, 422), again.text
    assert len(allocations(client, request_id)) == 2


def test_two_lines_in_one_zone_take_different_spaces(client, make_request) -> None:
    request_id = make_request(extracted=_two_scooters())
    _free_scooters(client)
    body = proposal_all(client, request_id)
    space = body["lines"][0]["proposal"]["space_id"]
    s2 = str(parking_seed.seed_id(BEBEE, "zone:S2"))
    picked = proposal_all(
        client,
        request_id,
        {"lines": [{"index": 0, "zone_id": s2}, {"index": 1, "zone_id": s2}]},
    )
    first, second = (line["proposal"] for line in picked["lines"])
    assert (first["zone_id"], second["zone_id"]) == (s2, s2)
    assert (first["space"]["number"], second["space"]["number"]) == ("S2-001", "S2-002")
    # The same space sent for two vehicles is refused.
    payload = _approve_all_body(body)
    payload["lines"][1]["space_id"] = space
    response = client.post(
        f"/api/v1/requests/{request_id}/approve-all", json=payload, headers=HEADERS
    )
    assert response.status_code == 422, response.text
    assert allocations(client, request_id) == []


def test_a_zone_picked_for_a_line_keeps_its_space_from_earlier_lines(client, make_request) -> None:
    """Staff's zone pick comes first: a line before it with any zone does not take the
    space that zone has left."""
    request_id = make_request(extracted=_two_scooters())
    _free_scooters(client)
    s2 = str(parking_seed.seed_id(BEBEE, "zone:S2"))
    with Session(client.app.state.engine) as session:
        from deeco.modules.parking.schemas import ZoneCreate, ZoneUpdate
        from deeco.modules.parking.service import (
            add_zone,
            leave_waitlist,
            list_waitlist,
            update_zone,
        )

        set_tenant(session, BEBEE)
        # Nobody waits, so a new place is not offered to the queue.
        for entry in list_waitlist(session, BEBEE, VehicleType.SCOOTER):
            leave_waitlist(session, BEBEE, entry.id, status="removed", reason="Test", actor="t")
        session.commit()
        # S2 keeps one place; S3 has one more, after S2 by name.
        update_zone(session, BEBEE, uuid.UUID(s2), ZoneUpdate(capacity=1), "staff")
        s3 = add_zone(
            session, BEBEE, ZoneCreate(name="S3", vehicle_type="scooter", capacity=1), "staff"
        )
    picked = proposal_all(client, request_id, {"lines": [{"index": 1, "zone_id": s2}]})
    first, second = (line["proposal"] for line in picked["lines"])
    assert (first["space"]["number"], second["space"]["number"]) == ("S3-001", "S2-001")
    assert first["space"]["zone_id"] == str(s3.id)
    assert picked["reply"] is not None


def test_a_plate_written_twice_blocks_approval(client, make_request) -> None:
    request_id = make_request(extracted=_two_scooters(("59X1-111.11", "59X1-111.11")))
    body = proposal_all(client, request_id)
    keys = [c["key"] for line in body["lines"] for c in line["proposal"]["checks"]]
    assert "duplicate_plate" in keys


def test_an_ambiguous_start_date_blocks_until_staff_pick_it(client, make_request) -> None:
    extracted = _extracted()
    extracted["start_date"] = {
        "text": "03/04/2027",
        "value": None,
        "source": None,
        "ambiguous": True,
        "candidates": ["2027-04-03", "2027-03-04"],
    }
    request_id = make_request(extracted=extracted)
    checks = proposal(client, request_id)["checks"]
    assert any(c["key"] == "start_date_ambiguous" and c["level"] == "block" for c in checks)
    picked = proposal(client, request_id, start_date="2027-04-03")["checks"]
    assert not any(c["key"] == "start_date_ambiguous" for c in picked)


def test_the_lease_limit_counts_every_vehicle_approved_together(client, make_request) -> None:
    request_id = make_request(extracted=_two_scooters())
    # Acme holds 2 scooter spaces: a limit of 3 leaves room for one, not two.
    _free_scooters(client, limit=3)
    body = proposal_all(client, request_id)
    [lease] = [c for c in body["checks"] if c["key"] == "space_limit"]
    assert lease["level"] == "block" and "only 1 more fit, not 2" in lease["text"]


def test_a_vehicle_the_email_did_not_describe_can_be_taken_off(
    client, make_request, mailbox
) -> None:
    # "3 scooters", but plates for two: the third line is empty.
    extracted = _two_scooters()
    extracted["vehicles"].append(
        {
            "vehicle_type": "scooter",
            "vehicle_owner": None,
            "plate": None,
            "vehicle_model": None,
            "missing_fields": ["vehicle_owner", "plate", "vehicle_model"],
        }
    )
    request_id = make_request(extracted=extracted)
    _free_scooters(client)
    body = proposal_all(client, request_id)
    assert [line["removable"] for line in body["lines"]] == [False, False, True]
    assert body["reply"] is None  # the third line has no vehicle yet

    # A line with a plate stays.
    response = client.post(
        f"/api/v1/requests/{request_id}/approval-all", json={"removed": [0]}, headers=HEADERS
    )
    assert response.status_code == 422, response.text

    kept = proposal_all(client, request_id, {"removed": [2]})
    assert [line["index"] for line in kept["lines"]] == [0, 1]
    assert [v["index"] for v in kept["removed"]] == [2]
    assert "We confirm 2 parking spaces" in kept["reply"]["body"]

    payload = _approve_all_body(kept) | {"removed": [2]}
    response = client.post(
        f"/api/v1/requests/{request_id}/approve-all", json=payload, headers=HEADERS
    )
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["sent"] is True
    # Nothing is left waiting: the request is done.
    assert result["request"]["status"] == statuses.SENT
    assert len(allocations(client, request_id)) == 2


def _hold_a_scooter_for(client: TestClient, request_id: str, *, behind: bool = False):
    """The request (two scooters) joined the scooter queue for one vehicle, first in it, and
    the one scooter space freed since is held for it (US-09). `behind`: another customer
    (Acme, plate 59X1-999.99, no request) joined the queue after it."""
    from deeco.modules.parking.schemas import ZoneUpdate
    from deeco.modules.parking.service import (
        leave_waitlist,
        list_spaces,
        list_waitlist,
        update_zone,
    )

    with Session(client.app.state.engine) as session:
        set_tenant(session, BEBEE)
        for entry in list_waitlist(session, BEBEE, VehicleType.SCOOTER):
            leave_waitlist(session, BEBEE, entry.id, status="removed", reason="Test", actor="t")
        request = session.get(Request, uuid.UUID(request_id))
        joined = join_waitlist(
            session,
            BEBEE,
            member_id=request.member_id,
            vehicle_type=VehicleType.SCOOTER,
            plate="59X1-111.11",
            request_id=request.id,
            actor="test",
        )
        request_waitlist.link(session, BEBEE, request.id, joined.entry.id, "test")
        session.commit()
        if behind:
            join_waitlist(
                session,
                BEBEE,
                member_id=request.member_id,
                vehicle_type=VehicleType.SCOOTER,
                plate="59X1-999.99",
                request_id=None,
                actor="test",
            )
            session.commit()
        # S1 gets a fifth place, S1-005, offered to the first in the queue.
        s1 = parking_seed.seed_id(BEBEE, "zone:S1")
        update_zone(session, BEBEE, s1, ZoneUpdate(capacity=5), "staff")
        space = next(s for s in list_spaces(session, BEBEE, zone_id=s1) if s.number == "S1-005")
        assert space.hold is not None
        return space


def _scooter_limit(client: TestClient, limit: int | None) -> None:
    """Acme's scooter lease limit (3 in the seed, where Acme holds 2; None removes it)."""
    from deeco.modules.directory import service as directory
    from deeco.modules.directory.schemas import CompanyUpdate

    with Session(client.app.state.engine) as session:
        set_tenant(session, BEBEE)
        directory.update_company(
            session,
            BEBEE,
            parking_seed.seed_id(BEBEE, "company:acme"),
            CompanyUpdate(scooter_space_limit=limit),
            "test",
        )


def test_a_vehicle_with_no_space_is_left_for_later(client, make_request, mailbox) -> None:
    """A request that joined the waitlist for one scooter and then asked for two: approve
    the vehicle on the held space now, and leave the other for later. The other then joins
    the waitlist itself, so a freed space is offered to it."""
    request_id = make_request(extracted=_two_scooters())
    _scooter_limit(client, None)
    space = _hold_a_scooter_for(client, request_id, behind=True)

    body = proposal_all(client, request_id)
    first, second = body["lines"]
    assert first["proposal"]["space_id"] == str(space.id)
    assert second["proposal"]["space_id"] is None
    assert [line["can_wait"] for line in body["lines"]] == [False, True]
    assert body["reply"] is None  # the second vehicle has no space

    later = proposal_all(client, request_id, {"later": [1]})
    assert [line["index"] for line in later["lines"]] == [0]
    assert [v["index"] for v in later["later"]] == [1]
    reply = later["reply"]["body"]
    assert "59X1-111.11" in reply and "59X1-222.22" not in reply
    assert "The other vehicle in your request is not confirmed yet." in reply

    response = client.post(
        f"/api/v1/requests/{request_id}/approve-all",
        json=_approve_all_body(later),
        headers=HEADERS,
    )
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["sent"] is True
    # The second vehicle keeps the request open with staff, and is queued on its own, in
    # the request's place: ahead of the customer who joined after it.
    assert result["request"]["status"] == statuses.NEEDS_REVIEW
    assert [(e["status"], e["position"], e["plate"]) for e in result["request"]["waitlist"]] == [
        ("allocated", None, "59X111111"),
        ("waiting", 1, "59X122222"),
    ]
    with Session(client.app.state.engine) as session:
        set_tenant(session, BEBEE)
        from deeco.modules.parking.service import list_waitlist

        order = [e.plate for e in list_waitlist(session, BEBEE, VehicleType.SCOOTER)]
    assert order == ["59X122222", "59X199999"]
    [allocation] = allocations(client, request_id)
    assert allocation.space_id == space.id
    with Session(client.app.state.engine) as session:
        set_tenant(session, BEBEE)
        assert get_hold(session, BEBEE, space.hold.id).status == "converted"
    assert len(mailbox.sent) == 1


def test_a_vehicle_with_a_free_space_is_not_left_for_later(client, make_request) -> None:
    request_id = make_request(extracted=_two_scooters())
    _free_scooters(client)
    body = proposal_all(client, request_id, {"later": [1]})
    # A space is free for it, so it goes back on the approval.
    assert [line["index"] for line in body["lines"]] == [0, 1]
    assert body["later"] == []
    assert [line["can_wait"] for line in body["lines"]] == [False, False]
    assert "not confirmed yet" not in body["reply"]["body"]


def test_the_waiting_paragraph_in_both_languages() -> None:
    from deeco.modules.channels import templates

    assert templates.waiting_text("en", 0) == ""
    assert templates.waiting_text("en", 2).startswith("The other 2 vehicles in your request")
    assert templates.waiting_text("vi", 1).startswith("Xe còn lại trong yêu cầu")
    assert templates.waiting_text("vi", 3).startswith("3 xe còn lại trong yêu cầu")


def test_after_a_failed_send_the_reply_goes_out_with_the_rest_left_for_later(
    client, make_request, mailbox
) -> None:
    """Vehicle 1 approved, the reply failed: vehicle 2 (still no space) can wait, so only
    the reply is sent, once; the request page sees when the vehicle was approved."""
    request_id = make_request(extracted=_two_scooters())
    _hold_a_scooter_for(client, request_id)
    mailbox.fail_next = SendError("refused")
    first = client.post(
        f"/api/v1/requests/{request_id}/approve-all",
        json=_approve_all_body(proposal_all(client, request_id, {"later": [1]})),
        headers=HEADERS,
    ).json()
    assert first["sent"] is False
    assert first["request"]["allocations"][0]["approved_at"]

    body = proposal_all(client, request_id)
    assert body["lines"][0]["already_approved"] is not None
    assert [line["can_wait"] for line in body["lines"]] == [False, True]
    later = proposal_all(client, request_id, {"later": [1]})
    assert "The other vehicle in your request is not confirmed yet." in later["reply"]["body"]
    done = later["lines"][0]["already_approved"]
    payload = {
        "start_date": later["start_date"],
        "lines": [
            {
                "index": 0,
                "vehicle_id": done["vehicle_id"],
                "space_id": done["space_id"],
                "card_code": done["card_code"],
            }
        ],
        "reply_body": later["reply"]["body"],
        "idempotency_key": "approve-all-key-2",
    }
    result = client.post(
        f"/api/v1/requests/{request_id}/approve-all", json=payload, headers=HEADERS
    ).json()
    assert result["sent"] is True
    assert result["request"]["status"] == statuses.NEEDS_REVIEW
    assert len(allocations(client, request_id)) == 1
    assert len(mailbox.sent) == 1


def test_a_vehicle_left_for_later_is_not_queued_when_the_lease_is_full(
    client, make_request, mailbox
) -> None:
    """Acme may hold 3 scooter spaces and holds 2: after vehicle 1 it is full, so a freed
    space could not go to vehicle 2. It stays with staff, off the queue."""
    request_id = make_request(extracted=_two_scooters())
    _hold_a_scooter_for(client, request_id)
    later = proposal_all(client, request_id, {"later": [1]})
    result = client.post(
        f"/api/v1/requests/{request_id}/approve-all",
        json=_approve_all_body(later),
        headers=HEADERS,
    ).json()
    assert result["sent"] is True
    assert result["request"]["status"] == statuses.NEEDS_REVIEW
    assert [e["status"] for e in result["request"]["waitlist"]] == ["allocated"]
