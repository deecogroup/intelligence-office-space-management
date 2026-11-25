"""The service request queue (#38, staff app UI guide): several statuses and types at once,
"No type yet", search, counts per status and type, and the company and AI summary on each
row."""

import uuid

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from deeco.core.tenancy import set_tenant
from deeco.modules.channels import service, statuses
from deeco.modules.channels.models import Request
from deeco.modules.channels.schemas import ChannelMessage

from .conftest import CUSTOMER, T0

STRANGER = "stranger@elsewhere.example"


def _request(session, account, make_message, *, type=None, status=None, sender=CUSTOMER, **f):
    result = service.ingest(session, account, make_message(sender_external_id=sender, **f))
    row = session.get(Request, result.request_id)
    if type:
        row.type, row.summary_en = type, f"Summary of {type}"
    if status and status != row.status:
        service.set_request_status(session, account.tenant_id, row.id, status, "test")
    session.commit()
    return row.id


def _ids(items) -> set:
    return {i.id for i in items}


def test_several_statuses_and_types_at_once(account, session, make_message) -> None:
    space = _request(session, account, make_message, type="new_space")
    fee = _request(session, account, make_message, type="fee_dispute", status="ai_draft_ready")
    other = _request(session, account, make_message, type="other", status="sent")
    tenant = account.tenant_id
    found = service.list_requests(session, tenant, status=["new", "ai_draft_ready"])
    assert _ids(found) == {space, fee}
    found = service.list_requests(session, tenant, types=["fee_dispute", "other"])
    assert _ids(found) == {fee, other}
    found = service.list_requests(session, tenant, status=["sent"], types=["new_space"])
    assert found == []


def test_no_type_yet_is_a_type_filter(account, session, make_message) -> None:
    unlabelled = _request(session, account, make_message)
    labelled = _request(session, account, make_message, type="other")
    tenant = account.tenant_id
    assert _ids(service.list_requests(session, tenant, types=[service.NO_TYPE])) == {unlabelled}
    both = service.list_requests(session, tenant, types=[service.NO_TYPE, "other"])
    assert _ids(both) == {unlabelled, labelled}


def test_search_by_number_sender_and_company(account, session, make_message, add_member) -> None:
    member = add_member(session, account.tenant_id, "Lotus Trading", "quang@lotus.example")
    by_company = _request(session, account, make_message, sender=member.email)
    stranger = _request(session, account, make_message, sender=STRANGER, sender_name="Minh Tran")
    tenant = account.tenant_id
    number = session.get(Request, stranger).request_number
    assert _ids(service.list_requests(session, tenant, search="lotus")) == {by_company}
    assert _ids(service.list_requests(session, tenant, search="ELSEWHERE")) == {stranger}
    assert _ids(service.list_requests(session, tenant, search="minh")) == {stranger}
    assert _ids(service.list_requests(session, tenant, search=f"#{number}")) == {stranger}


def test_rows_carry_company_name_and_ai_summary(account, session, make_message) -> None:
    _request(session, account, make_message, type="new_space")
    _request(session, account, make_message, sender=STRANGER)
    rows = {r.sender_external_id: r for r in service.list_requests(session, account.tenant_id)}
    assert rows[CUSTOMER].company_name == "Tenant Co"
    assert rows[CUSTOMER].summary_en == "Summary of new_space"
    assert rows[STRANGER].company_name is None
    assert rows[STRANGER].status == statuses.UNKNOWN_SENDER


def test_counts_per_status_and_type(account, session, make_message) -> None:
    _request(session, account, make_message, type="new_space")
    _request(session, account, make_message, type="new_space")
    _request(session, account, make_message, type="fee_dispute", status="ai_draft_ready")
    _request(session, account, make_message, sender=STRANGER)
    counts = {
        (c.status, c.type): c.count for c in service.count_requests(session, account.tenant_id)
    }
    assert counts == {
        ("new", "new_space"): 2,
        ("ai_draft_ready", "fee_dispute"): 1,
        ("unknown_sender", None): 1,
    }


def test_counts_follow_the_search(account, session, make_message) -> None:
    _request(session, account, make_message, type="new_space")
    _request(session, account, make_message, sender=STRANGER)
    counts = service.count_requests(session, account.tenant_id, search="elsewhere")
    assert [(c.status, c.type, c.count) for c in counts] == [("unknown_sender", None, 1)]


def test_queue_filters_through_the_api(client: TestClient, add_member) -> None:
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
        add_member(session, tenant_id, "Tenant Co", CUSTOMER)
        for n in range(3):
            service.ingest(
                session,
                account,
                ChannelMessage(
                    channel="email",
                    external_message_id=f"q{n}",
                    external_thread_id=f"qt{n}",
                    direction="in",
                    sender_external_id=STRANGER if n == 0 else CUSTOMER,
                    received_at=T0,
                    body_text="Xin đăng ký chỗ đậu xe.",
                ),
            )
    headers = {"X-Tenant-Id": str(tenant_id)}
    both = client.get("/api/v1/requests?status=new&status=unknown_sender", headers=headers)
    assert both.status_code == 200, both.text
    assert len(both.json()) == 3
    unlabelled = client.get("/api/v1/requests?type=none", headers=headers).json()
    assert len(unlabelled) == 3
    assert client.get("/api/v1/requests?type=parking", headers=headers).status_code == 422
    counts = client.get("/api/v1/requests/counts", headers=headers).json()
    assert sum(c["count"] for c in counts) == 3
    assert {c["status"] for c in counts} == {"new", "unknown_sender"}
