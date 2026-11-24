import uuid
from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from deeco.core.tenancy import set_tenant
from deeco.modules.channels import service
from deeco.modules.channels.schemas import ChannelMessage

T0 = datetime(2026, 11, 23, 8, 0, tzinfo=UTC)


def _message(n: int, **fields) -> ChannelMessage:
    return ChannelMessage(
        **{
            "channel": "email",
            "external_message_id": f"m{n}",
            "external_thread_id": f"t{n}",
            "direction": "in",
            "sender_external_id": f"customer{n}@tenant-co.example",
            "sender_name": f"Customer {n}",
            "received_at": T0 + timedelta(minutes=n),
            "subject": f"Request {n}",
            "body_text": "Xin đăng ký chỗ đậu xe.",
            **fields,
        }
    )


def _seed(client: TestClient, add_member) -> uuid.UUID:
    tenant_id = uuid.uuid4()
    with Session(client.app.state.engine) as session:
        set_tenant(session, tenant_id)
        account = service.create_channel_account(
            session,
            tenant_id,
            channel="email",
            external_id=f"parking-{tenant_id.hex[:6]}@bebee.example",
            display_name="Parking",
            secret_ref=None,
            actor="system",
        )
        for n in (1, 2):
            add_member(session, tenant_id, f"Company {n}", f"customer{n}@tenant-co.example")
        service.ingest(session, account, _message(1))
        service.ingest(session, account, _message(2, body_text=""))
        service.ingest(session, account, _message(3, external_thread_id="t1", is_reply=True))
    return tenant_id


def test_request_list_shows_status_received_time_and_sender(client: TestClient, add_member) -> None:
    tenant_id = _seed(client, add_member)
    response = client.get("/api/v1/requests", headers={"X-Tenant-Id": str(tenant_id)})
    assert response.status_code == 200
    items = response.json()
    assert [i["request_number"] for i in items] == [1, 2]
    first = items[0]
    assert first["status"] == "new"
    assert first["status_group"] == "needs_staff"
    assert first["sender_external_id"] == "customer1@tenant-co.example"
    assert first["subject"] == "Request 1"
    assert first["message_count"] == 2
    assert first["received_at"].startswith("2026-11-23T08:01")
    assert items[1]["status"] == "no_text"
    assert items[1]["has_text"] is False


def test_request_list_filters_by_group_and_tenant(client: TestClient, add_member) -> None:
    tenant_id = _seed(client, add_member)
    headers = {"X-Tenant-Id": str(tenant_id)}
    assert client.get("/api/v1/requests?group=closed", headers=headers).json() == []
    assert len(client.get("/api/v1/requests?status=no_text", headers=headers).json()) == 1
    assert client.get("/api/v1/requests?group=bogus", headers=headers).status_code == 422
    other = {"X-Tenant-Id": str(uuid.uuid4())}
    assert client.get("/api/v1/requests", headers=other).json() == []


def test_request_detail_has_messages_and_history(client: TestClient, add_member) -> None:
    tenant_id = _seed(client, add_member)
    headers = {"X-Tenant-Id": str(tenant_id)}
    request_id = client.get("/api/v1/requests", headers=headers).json()[0]["id"]
    detail = client.get(f"/api/v1/requests/{request_id}", headers=headers).json()
    assert [m["sender_external_id"] for m in detail["messages"]] == [
        "customer1@tenant-co.example",
        "customer3@tenant-co.example",
    ]
    assert [h["to_status"] for h in detail["history"]] == ["new"]
    missing = client.get(f"/api/v1/requests/{uuid.uuid4()}", headers=headers)
    assert missing.status_code == 404
