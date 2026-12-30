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


def _first_request(client: TestClient, tenant_id: uuid.UUID) -> dict:
    rows = client.get("/api/v1/requests", headers={"X-Tenant-Id": str(tenant_id)}).json()
    return min(rows, key=lambda r: r["request_number"])


def test_staff_relabel_through_the_api(client: TestClient, add_member) -> None:
    tenant_id = _seed(client, add_member)
    headers = {"X-Tenant-Id": str(tenant_id)}
    first = _first_request(client, tenant_id)
    assert first["type"] is None

    response = client.post(
        f"/api/v1/requests/{first['id']}/relabel",
        json={"type": "fee_dispute", "reason": "The customer asks about a fee."},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["type"], body["type_source"]) == ("fee_dispute", "staff")
    assert body["corrections"][0]["created_by"] == "dev-staff"
    # No API key in tests: extraction for the new type failed and is recorded.
    assert body["ai_results"][0]["status"] == "error"
    assert _first_request(client, tenant_id)["type"] == "fee_dispute"


def test_relabel_needs_a_known_type_but_no_reason(client: TestClient, add_member) -> None:
    tenant_id = _seed(client, add_member)
    headers = {"X-Tenant-Id": str(tenant_id)}
    first = _first_request(client, tenant_id)
    url = f"/api/v1/requests/{first['id']}/relabel"
    assert (
        client.post(url, json={"type": "parking", "reason": "x"}, headers=headers).status_code
        == 422
    )
    for body in ({"type": "other"}, {"type": "fee_dispute", "reason": " "}):
        response = client.post(url, json=body, headers=headers)
        assert response.status_code == 200, response.text
        assert response.json()["corrections"][-1]["reason"] is None


def test_retry_label_only_for_not_labelled(client: TestClient, add_member) -> None:
    tenant_id = _seed(client, add_member)
    first = _first_request(client, tenant_id)
    response = client.post(
        f"/api/v1/requests/{first['id']}/retry-label", headers={"X-Tenant-Id": str(tenant_id)}
    )
    assert response.status_code == 422
    assert "not labelled" in response.json()["detail"]


def test_label_corrections_export_is_json_lines(client: TestClient, add_member) -> None:
    import json

    tenant_id = _seed(client, add_member)
    headers = {"X-Tenant-Id": str(tenant_id)}
    first = _first_request(client, tenant_id)
    client.post(
        f"/api/v1/requests/{first['id']}/relabel",
        json={"type": "new_space", "reason": "Asks for a space."},
        headers=headers,
    )
    response = client.get("/api/v1/requests/label-corrections/export", headers=headers)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/x-ndjson")
    [line] = response.text.splitlines()
    case = json.loads(line)
    assert (case["source"], case["expected"]["type"]) == ("staff_correction", "new_space")


def test_staff_actions_need_a_signed_in_user(migrated_database_url: str) -> None:
    from deeco.core.config import Settings
    from deeco.main import create_app

    app = create_app(
        Settings(_env_file=None, app_env="production", database_url=migrated_database_url)
    )
    with TestClient(app) as anonymous:
        headers = {"X-Tenant-Id": str(uuid.uuid4())}
        response = anonymous.post(
            f"/api/v1/requests/{uuid.uuid4()}/relabel",
            json={"type": "other", "reason": "x"},
            headers=headers,
        )
        assert response.status_code == 401
        assert (
            anonymous.get("/api/v1/requests/label-corrections/export", headers=headers).status_code
            == 401
        )


def test_staff_draft_and_switch_language_through_the_api(client: TestClient, add_member) -> None:
    tenant_id = _seed(client, add_member)
    headers = {"X-Tenant-Id": str(tenant_id)}
    first = _first_request(client, tenant_id)
    client.post(
        f"/api/v1/requests/{first['id']}/relabel",
        json={"type": "new_space", "reason": "A new space."},
        headers=headers,
    )
    # The rule-based mock instead of Claude.
    settings = client.app.state.settings
    client.app.state.settings = settings.model_copy(update={"mock_llm": True})
    try:
        response = client.post(f"/api/v1/requests/{first['id']}/draft", headers=headers)
        assert response.status_code == 200, response.text
        [draft] = response.json()["drafts"]
        # No language found yet (extraction failed): English, with the note to staff.
        assert (draft["language"], draft["language_note"]) == ("en", "language_not_supported")
        assert response.json()["status"] == "ai_draft_ready"

        url = f"/api/v1/requests/{first['id']}/draft/language"
        response = client.post(url, json={"language": "vi"}, headers=headers)
        assert response.status_code == 200, response.text
        newest, earlier = response.json()["drafts"]
        assert (newest["language"], newest["status"], newest["created_by"]) == (
            "vi",
            "current",
            "dev-staff",
        )
        # The greeting names the sender (From name) and company (code fills it, not the AI).
        assert newest["body"].startswith("Kính gửi Customer 1 - Company 1,")
        assert (earlier["language"], earlier["status"]) == ("en", "replaced")

        assert client.post(url, json={"language": "vi"}, headers=headers).status_code == 422
        assert client.post(url, json={"language": "fr"}, headers=headers).status_code == 422
    finally:
        client.app.state.settings = settings


def test_no_draft_before_the_request_has_a_type(client: TestClient, add_member) -> None:
    tenant_id = _seed(client, add_member)
    first = _first_request(client, tenant_id)
    response = client.post(
        f"/api/v1/requests/{first['id']}/draft", headers={"X-Tenant-Id": str(tenant_id)}
    )
    assert response.status_code == 422
    assert "no type" in response.json()["detail"]


def test_availability_check_through_the_api_needs_a_new_space_request(
    client: TestClient, add_member
) -> None:
    tenant_id = _seed(client, add_member)
    headers = {"X-Tenant-Id": str(tenant_id)}
    first = client.get("/api/v1/requests", headers=headers).json()[0]
    # Not labelled yet: only New space requests are checked (US-05).
    response = client.post(f"/api/v1/requests/{first['id']}/availability", headers=headers)
    assert response.status_code == 422
    detail = client.get(f"/api/v1/requests/{first['id']}", headers=headers).json()
    assert (detail["availability"], detail["availability_pending"]) == (None, None)
