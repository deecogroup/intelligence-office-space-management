"""US-07 (#48): approve an allocation from a New space request on Service requests.

Code proposes the vehicle, start date, free space, card and confirmation; staff approve. The
allocation is saved with its start date and card, the approval is audited and the
confirmation goes out in the customer's thread. Nothing is allocated without approval.
Uses the Parking seed (PostgreSQL): C1-05 is the only free car space, car-em
(51A-999.01) has no space, cards 0009 to 0012 are in stock, Anh is Acme's administrator.
"""

import os
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from deeco.core.tenancy import set_tenant
from deeco.modules.channels import service, statuses
from deeco.modules.channels.adapters import SendError
from deeco.modules.channels.adapters.fake import FakeMailbox
from deeco.modules.channels.models import ReplyDraft, Request, RequestMessage
from deeco.modules.channels.schemas import ChannelMessage
from deeco.modules.parking import seed as parking_seed
from deeco.modules.parking.models import Allocation, Card
from deeco.modules.parking.schemas import VehicleType
from deeco.modules.parking.service import join_waitlist, tenant_today

pytestmark = pytest.mark.skipif(
    not os.getenv("TEST_DATABASE_URL"), reason="Parking needs PostgreSQL: set TEST_DATABASE_URL"
)

BEBEE = parking_seed.BEBEE_TENANT_ID
HEADERS = {"X-Tenant-Id": str(BEBEE)}
SENDER = "anh@acme.example"
START = tenant_today() + timedelta(days=3)
C1_05 = str(parking_seed.seed_id(BEBEE, "space:C1-05"))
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
        "vehicle_id": body["vehicle"]["id"],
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
    for value in ("C1-05", START.strftime("%d/%m/%Y"), "0009", "51A-999.01"):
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
    assert result["allocation"]["space_number"] == "C1-05"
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
    assert "C1-05" in response.json()["detail"]
    assert allocations(client, second) == []
    assert len(mailbox.sent) == 1
    again = proposal(client, second, space_id=C1_05)
    assert again["space_taken"] is True
    assert any(c["key"] == "space" and c["level"] == "block" for c in again["checks"])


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
        request.waitlist_entry_id = joined.entry.id
        session.commit()
    assert proposal(client, request_id)  # the screen still opens for a waiting request

    result = approve(client, request_id, proposal(client, request_id)).json()
    assert result["sent"] is True
    waiting = result["request"]["waitlist"]
    assert (waiting["status"], waiting["position"]) == ("allocated", None)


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


def test_unknown_plate_blocks_until_staff_pick_a_vehicle(client, make_request) -> None:
    request_id = make_request(extracted=_extracted(plate="51A-000.00"))
    body = proposal(client, request_id)
    assert body["vehicle"] is None and body["reply"] is None
    assert any(c["key"] == "vehicle" and c["level"] == "block" for c in body["checks"])
    picked = proposal(client, request_id, vehicle_id=EM_CAR)
    assert picked["vehicle"]["id"] == EM_CAR and picked["reply"] is not None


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
    request_id = make_request(extracted=_extracted(plate="51A-000.00"))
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
    assert reply.body == DRAFT_BODY
    with Session(client.app.state.engine) as session:
        set_tenant(session, BEBEE)
        assert session.get(ReplyDraft, uuid.UUID(draft_id)).status == "sent"


def test_sender_check_is_in_english(client, make_request) -> None:
    # Binh is an Acme member, not an administrator: only administrators ask for a space.
    request_id = make_request(sender="binh@acme.example")
    [check] = [c for c in proposal(client, request_id)["checks"] if c["key"] == "sender"]
    assert check == {
        "key": "sender",
        "level": "block",
        "text": "Only a company administrator may ask for this.",
    }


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
