"""#96: Cancel space (and Adjust space) from the review page: Parking saves the change and
returns the confirmation, written by code. DC-41 (one reply): the page then closes the
request without an email (`close-approved`). Staff may still send a reply by hand through
the staff reply (outcome `sent`): a failed send keeps the change; the same key again sends
once."""

import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from deeco.core.tenancy import set_tenant
from deeco.modules.channels import service, statuses
from deeco.modules.channels.adapters import SendError
from deeco.modules.channels.adapters.fake import FakeMailbox
from deeco.modules.channels.models import Request
from deeco.modules.channels.schemas import ChannelMessage
from deeco.modules.directory import service as directory
from deeco.modules.directory.schemas import VehicleCreate
from deeco.modules.parking import seed as parking_seed
from deeco.modules.parking.models import Allocation
from deeco.modules.parking.service import tenant_today

BEBEE = parking_seed.BEBEE_TENANT_ID
HEADERS = {"X-Tenant-Id": str(BEBEE)}
END = date(2027, 1, 31)


def sid(key: str) -> str:
    return str(parking_seed.seed_id(BEBEE, key))


@pytest.fixture
def mailbox(client: TestClient) -> FakeMailbox:
    box = FakeMailbox()
    client.app.state.mailboxes = lambda account: box
    return box


def _request(
    client: TestClient, kind: str, body: str, *, free_spaces: bool = False, sender: str = "Anh"
) -> str:
    """A request from Anh's address (Acme, C1-001 51A-123.45), in Vietnamese, waiting with
    staff; `sender` is the From display name (someone else may write from it)."""
    with Session(client.app.state.engine) as session:
        parking_seed.seed(session, free_spaces=free_spaces)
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
                external_message_id=f"msg-{kind}",
                external_thread_id=f"thread-{kind}",
                direction="in",
                sender_external_id="anh@acme.example",
                sender_name=sender,
                received_at=datetime.now(UTC),
                subject="Yêu cầu",
                body_text=body,
                external_ref=f"{kind}@acme.example",
            ),
        )
        request = session.get(Request, result.request_id)
        request.type, request.type_source, request.language = kind, "ai", "vi"
        request.status = statuses.NEEDS_REVIEW
        session.commit()
        return str(result.request_id)


@pytest.fixture
def cancel_request(client: TestClient) -> str:
    return _request(
        client, "cancel_space", f"Anh chị hủy giúp em chỗ xe 51A-123.45 từ {END:%d/%m/%Y} ạ."
    )


def _cancel(client: TestClient) -> dict:
    response = client.post(
        f"/api/v1/parking/allocations/{sid('allocation:c1-01')}/cancel",
        headers=HEADERS,
        json={"end_date": END.isoformat(), "company_id": sid("company:acme")},
    )
    assert response.status_code == 200, response.text
    return response.json()


def _send(client: TestClient, request_id: str, body: str, key: str):
    """What "Approve and send reply" does once every vehicle is saved."""
    return client.post(
        f"/api/v1/requests/{request_id}/reply",
        headers=HEADERS,
        json={"body": body, "outcome": "sent", "idempotency_key": key, "draft_id": None},
    )


def _close(client: TestClient, request_id: str):
    """What "Approve" on the review page does once every vehicle is saved (DC-41)."""
    return client.post(f"/api/v1/requests/{request_id}/close-approved", headers=HEADERS)


def _vietnamese(drafts: list[dict]) -> str:
    return next(d["body"] for d in drafts if d["language"] == "vi")


def test_cancel_then_approve_closes_the_request_and_sends_nothing(
    client, cancel_request, mailbox
) -> None:
    done = _cancel(client)
    assert {d["language"] for d in done["drafts"]} == {"vi", "en"}

    response = _close(client, cancel_request)

    assert response.status_code == 200, response.text
    assert response.json()["status"] == statuses.CLOSED
    assert response.json()["status_reason"] == statuses.REASON_APPROVED
    assert mailbox.sent == []
    # Again (a double click): the closed request is left as it is.
    again = _close(client, cancel_request)
    assert again.status_code == 200 and again.json()["status"] == statuses.CLOSED
    assert mailbox.sent == []


def test_staff_can_still_send_the_confirmation_by_hand(client, cancel_request, mailbox) -> None:
    done = _cancel(client)
    body = _vietnamese(done["drafts"])

    response = _send(client, cancel_request, body, f"change-confirm-{uuid.uuid4()}")

    assert response.status_code == 200, response.text
    assert response.json()["status"] == statuses.SENT
    assert len(mailbox.sent) == 1
    _, kind, reply, _ = mailbox.sent[0]
    assert kind == "reply" and "51A-123.45" in reply.body


def test_the_confirmation_greets_the_sender_and_names_the_owner(client, mailbox) -> None:
    """The reply greets whoever wrote the request (here a colleague writing from Anh's
    address), not the vehicle's owner; the owner is named in the text, in both languages."""
    request_id = _request(
        client, "cancel_space", "Hủy giúp chỗ xe 51A-123.45 ạ.", sender="Trần Quốc Bảo"
    )
    # The page shows the confirmation as it will be sent, with this name in the greeting.
    shown = client.get(f"/api/v1/requests/{request_id}", headers=HEADERS).json()
    assert shown["greeting_name"] == "Trần Quốc Bảo - Công ty TNHH Acme"
    drafts = {d["language"]: d["body"] for d in _cancel(client)["drafts"]}
    assert drafts["vi"].startswith("Kính gửi Quý khách,")
    assert drafts["en"].startswith("Dear Customer,")
    assert "(chủ xe: Nguyễn Văn Anh)" in drafts["vi"]
    assert "(owner: Nguyễn Văn Anh)" in drafts["en"]

    response = _send(client, request_id, drafts["vi"], f"change-confirm-{uuid.uuid4()}")

    assert response.status_code == 200, response.text
    sent = mailbox.sent[0][2].body
    assert sent.startswith("Kính gửi Trần Quốc Bảo - Công ty TNHH Acme,")
    assert "Kính gửi Nguyễn Văn Anh" not in sent and "(chủ xe: Nguyễn Văn Anh)" in sent


def test_a_failed_send_keeps_the_cancel_and_the_retry_sends_once(
    client, cancel_request, mailbox
) -> None:
    done = _cancel(client)
    body = _vietnamese(done["drafts"])
    key = f"change-confirm-{uuid.uuid4()}"
    mailbox.fail_next = SendError("invalid_recipient")

    failed = _send(client, cancel_request, body, key)

    assert failed.status_code == 422, failed.text
    assert mailbox.sent == []
    with Session(client.app.state.engine) as session:
        set_tenant(session, BEBEE)
        allocation = session.get(Allocation, uuid.UUID(sid("allocation:c1-01")))
        assert allocation.end_date == END  # the cancel stays saved
        assert session.get(Request, uuid.UUID(cancel_request)).status == statuses.NEEDS_REVIEW

    retry = _send(client, cancel_request, body, key)

    assert retry.status_code == 200, retry.text
    assert retry.json()["status"] == statuses.SENT
    assert len(mailbox.sent) == 1


def test_an_adjustment_then_approve_closes_the_request_and_sends_nothing(client, mailbox) -> None:
    """Adjust space: Anh moves from the car space C1-001 to a scooter space (S2-001)."""
    request_id = _request(
        client, "adjust_space", "Em muốn đổi chỗ ô tô sang chỗ xe máy ạ.", free_spaces=True
    )
    with Session(client.app.state.engine) as session:
        set_tenant(session, BEBEE)
        scooter = directory.create_vehicle(
            session,
            BEBEE,
            VehicleCreate(
                member_id=sid("member:anh"),
                plate="59-K1 777.88",
                vehicle_type="scooter",
                brand_model="Honda Lead",
            ),
            "staff",
        )
    swapped = client.post(
        f"/api/v1/parking/allocations/{sid('allocation:c1-01')}/swap",
        headers=HEADERS,
        json={
            "new_vehicle_type": "scooter",
            "new_vehicle_id": str(scooter.id),
            "zone_id": sid("zone:S2"),
            "effective_date": str(tenant_today() + timedelta(days=2)),
            "source_request_id": request_id,
        },
    )
    assert swapped.status_code == 201, swapped.text
    body = _vietnamese(swapped.json()["drafts"])
    assert body.startswith("Kính gửi Quý khách,") and "(chủ xe: Nguyễn Văn Anh)" in body

    response = _close(client, request_id)

    assert response.status_code == 200, response.text
    assert response.json()["status"] == statuses.CLOSED
    assert mailbox.sent == []
