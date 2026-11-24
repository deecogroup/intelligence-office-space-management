"""#38: the stall guide and `resume_request`, which continues a stalled request from the
step that stopped it and does nothing when the request is no longer stalled."""

import uuid
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from deeco.core.config import Settings
from deeco.core.tenancy import set_tenant
from deeco.main import create_app
from deeco.modules.channels import resume, service, stall_guide, statuses
from deeco.modules.channels.mock_llm import FixedTransport
from deeco.modules.channels.schemas import ChannelMessage

from .conftest import CUSTOMER, T0

SETTINGS = Settings(_env_file=None, anthropic_api_key="test-key")
STRANGER = "stranger@elsewhere.example"
EMAIL = "Xin đăng ký một chỗ đậu xe máy từ 15/12/2026."


def analysed(**fields) -> dict:
    return {
        "type": "new_space",
        "summary": "Đăng ký chỗ xe máy.",
        "summary_en": "Scooter space from 15 December.",
        "language": "vi",
        "vehicle_type": "scooter",
        "vehicle_owner_text": None,
        "vehicle_model_text": None,
        "plate_text": None,
        "start_date_text": "15/12/2026",
        "end_date_text": None,
        "relative_start_date": None,
        "relative_end_date": None,
        "notice_number": None,
        "missing_fields": [],
        "unclear": False,
        **fields,
    }


def _resume(session: Session, account, request_id: uuid.UUID, transport=None):
    return resume.resume_request(
        session,
        account.tenant_id,
        request_id,
        actor="staff-1",
        settings=SETTINGS,
        transport=transport or FixedTransport(),
    )


# The registry


def test_every_stall_status_has_a_guide_and_waits_for_staff() -> None:
    stalls = (
        statuses.NO_TEXT,
        statuses.UNKNOWN_SENDER,
        statuses.NOT_LABELLED,
        statuses.NOT_AUTHORISED,
    )
    assert set(stall_guide.STALLS) == set(stalls)
    for status in stalls:
        guide = stall_guide.get_stall_guide(status)
        assert guide is not None and guide.status == status
        assert guide.title and guide.guide and guide.reasons
        assert statuses.STATUS_GROUP[status] == statuses.GROUP_NEEDS_STAFF
    assert stall_guide.get_stall_guide(statuses.NEW) is None


def test_every_stall_reason_has_a_line_for_staff() -> None:
    reasons = {
        statuses.NO_TEXT: {statuses.REASON_EMPTY_BODY},
        statuses.UNKNOWN_SENDER: {
            statuses.REASON_NO_MEMBER_MATCH,
            statuses.REASON_MEMBER_DEACTIVATED,
        },
        statuses.NOT_LABELLED: {statuses.REASON_AI_TIMEOUT, statuses.REASON_AI_INVALID},
        statuses.NOT_AUTHORISED: {statuses.REASON_ROLE_NOT_ALLOWED},
    }
    for status, expected in reasons.items():
        assert set(stall_guide.STALLS[status].reasons) == expected


def test_every_button_calls_an_existing_endpoint() -> None:
    paths = create_app(Settings(_env_file=None)).openapi()["paths"]
    for guide in stall_guide.STALLS.values():
        for action in guide.actions:
            path = f"/api/v1/requests/{{request_id}}{action.path}"
            assert action.method.lower() in paths.get(path, {}), action.key


def test_request_shows_its_stall_guide(account, session, make_message) -> None:
    stalled = service.ingest(session, account, make_message(sender_external_id=STRANGER))
    known = service.ingest(session, account, make_message())
    read = service.get_request(session, account.tenant_id, stalled.request_id)
    assert read.stall is not None
    assert read.stall.status == statuses.UNKNOWN_SENDER
    assert read.status_reason in read.stall.reasons
    assert service.get_request(session, account.tenant_id, known.request_id).stall is None


# resume_request


def test_resume_on_a_request_that_is_not_stalled_changes_nothing(
    account, session, make_message
) -> None:
    result = service.ingest(session, account, make_message())
    before = service.get_request(session, account.tenant_id, result.request_id)
    after = _resume(session, account, result.request_id)
    assert after.status == statuses.NEW
    assert len(after.history) == len(before.history)


def test_unknown_sender_resumes_and_is_labelled_once_the_member_exists(
    account, session, make_message, add_member
) -> None:
    result = service.ingest(
        session, account, make_message(sender_external_id=STRANGER, body_text=EMAIL)
    )
    # Still unknown: nothing changes and the AI is not called.
    transport = FixedTransport()
    assert _resume(session, account, result.request_id, transport).status == (
        statuses.UNKNOWN_SENDER
    )
    assert transport.calls == []

    add_member(session, account.tenant_id, "Elsewhere", STRANGER)
    read = _resume(session, account, result.request_id, FixedTransport(analysed()))
    assert (read.status, read.type, read.stall) == (statuses.NEW, "new_space", None)
    assert statuses.REASON_SENDER_MATCHED in [h.reason for h in read.history]

    # Safe to run twice: no second AI call, no new history.
    again = _resume(session, account, result.request_id)
    assert len(again.history) == len(read.history)


def test_not_labelled_resumes_by_asking_the_ai_again(account, session, make_message) -> None:
    result = service.ingest(session, account, make_message(body_text=EMAIL))
    service.set_request_status(
        session,
        account.tenant_id,
        result.request_id,
        statuses.NOT_LABELLED,
        "system",
        status_reason=statuses.REASON_AI_TIMEOUT,
    )
    session.commit()
    read = _resume(session, account, result.request_id, FixedTransport(analysed()))
    assert (read.status, read.type) == (statuses.NEW, "new_space")
    assert read.history[-1].reason == statuses.REASON_LABEL_RETRIED


def test_no_text_waits_until_a_message_with_text_arrives(account, session, make_message) -> None:
    result = service.ingest(session, account, make_message(body_text=""))
    assert _resume(session, account, result.request_id).status == statuses.NO_TEXT


def test_not_authorised_has_no_resolver_yet(account, session, make_message) -> None:
    result = service.ingest(session, account, make_message())
    service.set_request_status(
        session,
        account.tenant_id,
        result.request_id,
        statuses.NOT_AUTHORISED,
        "system",
        status_reason=statuses.REASON_ROLE_NOT_ALLOWED,
    )
    session.commit()
    assert _resume(session, account, result.request_id).status == statuses.NOT_AUTHORISED


# The no_text resolver in the worker


@pytest.fixture
def resolver(engine: Engine) -> Iterator[FixedTransport]:
    transport = FixedTransport(analysed())
    stop = resume.register(engine, SETTINGS, transport=transport)
    yield transport
    stop()


def test_customer_reply_with_text_continues_a_no_text_request(
    resolver, account, session, make_message
) -> None:
    first = make_message(body_text="")
    result = service.ingest(session, account, first)
    assert result.request_id is not None
    service.ingest(
        session,
        account,
        make_message(
            external_thread_id=first.external_thread_id,
            is_reply=True,
            subject=f"Re: {first.subject}",
            body_text=EMAIL,
        ),
    )
    session.expire_all()
    read = service.get_request(session, account.tenant_id, result.request_id)
    assert (read.status, read.type) == (statuses.NEW, "new_space")
    assert statuses.REASON_TEXT_RECEIVED in [h.reason for h in read.history]


def test_reply_without_text_keeps_the_request_waiting(
    resolver, account, session, make_message
) -> None:
    first = make_message(body_text="")
    result = service.ingest(session, account, first)
    service.ingest(
        session,
        account,
        make_message(external_thread_id=first.external_thread_id, is_reply=True, body_text=""),
    )
    session.expire_all()
    assert service.get_request(session, account.tenant_id, result.request_id).status == (
        statuses.NO_TEXT
    )
    assert resolver.calls == []


# API


def test_stall_guide_and_resume_through_the_api(client: TestClient, add_member) -> None:
    guide = client.get("/api/v1/requests/stall-guide")
    assert guide.status_code == 200
    assert {g["status"] for g in guide.json()} == set(stall_guide.STALLS)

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
        result = service.ingest(
            session,
            account,
            ChannelMessage(
                channel="email",
                external_message_id=f"api-{tenant_id.hex}",
                external_thread_id=f"api-thread-{tenant_id.hex}",
                direction="in",
                sender_external_id=CUSTOMER,
                received_at=T0,
                subject="Parking",
                body_text="",
            ),
        )
    headers = {"X-Tenant-Id": str(tenant_id)}
    response = client.post(f"/api/v1/requests/{result.request_id}/resume", headers=headers)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == statuses.NO_TEXT
    assert body["stall"]["title"] == "No text"
