"""#94: approve a vehicle change from its request and send the confirmation in one step,
as New space does (US-07). The preview shows the confirmation before approving; a failed
send keeps the change and the same call again only sends."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from deeco.core.tenancy import set_tenant
from deeco.modules.channels import service, statuses
from deeco.modules.channels.adapters import SendError
from deeco.modules.channels.adapters.fake import FakeMailbox
from deeco.modules.channels.analysis import DateValue, Extracted, PlateValue
from deeco.modules.channels.models import Request
from deeco.modules.channels.schemas import ChannelMessage
from deeco.modules.directory import service as directory
from deeco.modules.directory.schemas import VehicleCreate
from deeco.modules.parking import seed as parking_seed
from deeco.modules.parking.models import AllocationVehicle
from deeco.modules.parking.service import tenant_today

BEBEE = parking_seed.BEBEE_TENANT_ID
HEADERS = {"X-Tenant-Id": str(BEBEE)}
NEW_PLATE = "59-K1 777.88"


def sid(key: str) -> str:
    return str(parking_seed.seed_id(BEBEE, key))


@pytest.fixture
def mailbox(client: TestClient) -> FakeMailbox:
    box = FakeMailbox()
    client.app.state.mailboxes = lambda account: box
    return box


@pytest.fixture
def change_request(client: TestClient) -> tuple[str, str]:
    """Giang's Change vehicle email (S1-001, card 0004) for a Honda Lead already added to
    Directory: (request id, new vehicle id)."""
    engine = client.app.state.engine
    today = tenant_today()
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
        result = service.ingest(
            session,
            account,
            ChannelMessage(
                channel="email",
                external_message_id="msg-vc",
                external_thread_id="thread-vc",
                direction="in",
                sender_external_id="giang@acme.example",
                sender_name="Giang",
                received_at=datetime.now(UTC),
                subject="Đổi xe",
                body_text=f"Em đổi xe sang Honda Lead biển {NEW_PLATE} từ ngày {today:%d/%m/%Y}.",
                external_ref="vc@acme.example",
            ),
        )
        normalized = directory.normalize_plate(NEW_PLATE)
        request = session.get(Request, result.request_id)
        request.type, request.type_source, request.language = "change_vehicle", "ai", "vi"
        request.extracted = Extracted(
            vehicle_type=None,
            plate=PlateValue(text=NEW_PLATE, normalized=normalized, verified=True),
            vehicle_model="Honda Lead",
            start_date=DateValue(text=f"{today:%d/%m/%Y}", value=today, source="text"),
            end_date=None,
            notice_number=None,
            missing_fields=[],
            unclear=False,
            not_found=[],
        ).model_dump(mode="json")
        session.commit()
        service.set_request_status(
            session, BEBEE, result.request_id, statuses.AI_DRAFT_READY, "system"
        )
        session.commit()
        vehicle = directory.create_vehicle(
            session,
            BEBEE,
            VehicleCreate(
                member_id=sid("member:giang"),
                plate=NEW_PLATE,
                vehicle_type="scooter",
                brand_model="Honda Lead",
            ),
            "staff",
        )
        return str(result.request_id), str(vehicle.id)


def proposal(client: TestClient, request_id: str) -> dict:
    response = client.get(f"/api/v1/requests/{request_id}/vehicle-change", headers=HEADERS)
    assert response.status_code == 200, response.text
    return response.json()


def approve(client: TestClient, request_id: str, body: dict, key: str, **overrides):
    payload = {
        "allocation_id": body["allocation_id"],
        "new_vehicle_id": body["new_vehicle"]["vehicle_id"],
        "effective_date": body["effective_date"],
        "card_action": "keep",
        "reply_body": body["review"]["drafts"][0]["body"],
        "idempotency_key": key,
        **overrides,
    }
    return client.post(
        f"/api/v1/requests/{request_id}/vehicle-change/approve", json=payload, headers=HEADERS
    )


def changes(client: TestClient) -> int:
    with Session(client.app.state.engine) as session:
        set_tenant(session, BEBEE)
        return session.scalar(select(func.count()).select_from(AllocationVehicle))


def test_the_preview_shows_the_confirmation_before_approving(
    client, change_request, mailbox
) -> None:
    request_id, _ = change_request
    body = proposal(client, request_id)
    assert body["ready"] is True
    drafts = body["review"]["drafts"]
    assert [d["language"] for d in drafts] == ["vi", "en"]
    text = drafts[0]["body"]
    assert "S1-001" in text and NEW_PLATE in text
    assert "0004" in text  # the card kept
    assert mailbox.sent == []


def test_approve_and_send_saves_the_change_and_sends_once(client, change_request, mailbox) -> None:
    request_id, vehicle_id = change_request
    body = proposal(client, request_id)
    before = changes(client)
    response = approve(client, request_id, body, key="vc-key-0001")
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["sent"] is True
    assert result["change"]["new_vehicle"]["vehicle_id"] == vehicle_id
    assert result["request"]["status"] == statuses.SENT
    assert changes(client) == before + 1
    assert len(mailbox.sent) == 1
    # Approving again once sent: the request is closed, as for New space; nothing is
    # changed or sent twice.
    again = approve(client, request_id, body, key="vc-key-0001")
    assert again.status_code == 422 and "closed" in again.json()["detail"]
    assert changes(client) == before + 1
    assert len(mailbox.sent) == 1


def test_a_future_date_is_approved_now_and_booked(client, change_request, mailbox) -> None:
    """#84 (staging request #53): the customer gives a later date. Staff approve now; the
    reply says what happens on that date, and the request shows the change as booked."""
    request_id, _ = change_request
    day = tenant_today() + timedelta(days=10)
    with Session(client.app.state.engine) as session:
        set_tenant(session, BEBEE)
        request = session.get(Request, uuid.UUID(request_id))
        extracted = Extracted.model_validate(request.extracted)
        extracted.start_date = DateValue(text=f"{day:%d/%m/%Y}", value=day, source="text")
        request.extracted = extracted.model_dump(mode="json")
        session.commit()
    body = proposal(client, request_id)
    assert body["ready"] is True and body["steps"] == []
    draft = body["review"]["drafts"][0]["body"]
    assert f"từ ngày {day:%d/%m/%Y}" in draft and "sẽ thay cho" in draft
    result = approve(client, request_id, body, key="vc-key-0010").json()
    assert result["sent"] is True and result["change"]["booked"] is True
    [done] = proposal(client, request_id)["done_changes"]
    assert done["booked"] is True and done["effective_date"] == day.isoformat()


def test_a_failed_send_keeps_the_change_and_retry_only_sends(
    client, change_request, mailbox
) -> None:
    request_id, _ = change_request
    body = proposal(client, request_id)
    before = changes(client)
    mailbox.fail_next = SendError("invalid_recipient")
    failed = approve(client, request_id, body, key="vc-key-0002").json()
    assert failed["sent"] is False and failed["send_error"]
    assert failed["change"]["already_saved"] is False
    assert changes(client) == before + 1
    assert mailbox.sent == []
    retry = approve(client, request_id, body, key="vc-key-0002").json()
    assert retry["sent"] is True and retry["change"]["already_saved"] is True
    assert changes(client) == before + 1
    assert len(mailbox.sent) == 1


def test_a_space_the_request_is_not_about_is_refused(client, change_request, mailbox) -> None:
    """Bình's C1-002 is not Giang's: refused, nothing saved or sent."""
    request_id, _ = change_request
    body = proposal(client, request_id)
    before = changes(client)
    response = approve(
        client, request_id, body, key="vc-key-0003", allocation_id=sid("allocation:c1-02")
    )
    assert response.status_code in (400, 422), response.text
    assert changes(client) == before
    assert mailbox.sent == []


def test_the_admin_portal_change_sends_nothing(client, change_request, mailbox) -> None:
    """The same change from the admin portal (no request) still only saves."""
    request_id, vehicle_id = change_request
    body = proposal(client, request_id)
    response = client.post(
        f"/api/v1/parking/allocations/{body['allocation_id']}/vehicle-change",
        json={"new_vehicle_id": vehicle_id, "effective_date": body["effective_date"]},
        headers=HEADERS,
    )
    assert response.status_code == 200, response.text
    assert response.json()["drafts"]
    assert mailbox.sent == []


def test_a_closed_request_is_refused(client, change_request, mailbox) -> None:
    request_id, _ = change_request
    body = proposal(client, request_id)
    with Session(client.app.state.engine) as session:
        set_tenant(session, BEBEE)
        service.set_request_status(session, BEBEE, uuid.UUID(request_id), statuses.SENT, "staff")
        session.commit()
    response = approve(client, request_id, body, key="vc-key-0004")
    assert response.status_code in (400, 422), response.text
    assert mailbox.sent == []
