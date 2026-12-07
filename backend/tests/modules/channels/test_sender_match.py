"""US-02 (#43): each request is linked to the member and company who sent it; an unknown
sender's request waits in `unknown_sender` and the flow stops until staff link it."""

import uuid
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from deeco.core.config import Settings
from deeco.core.tenancy import set_tenant
from deeco.modules.channels import drafting, events, labelling, service, statuses
from deeco.modules.channels.mock_llm import FixedTransport, MockTransport
from deeco.modules.channels.models import RequestMessage
from deeco.modules.channels.schemas import ChannelMessage
from deeco.modules.directory import service as directory

STRANGER = "stranger@elsewhere.example"
SETTINGS = Settings(_env_file=None, anthropic_api_key="test-key")


def _of(published: list, event_type: type) -> list:
    return [e for e in published if isinstance(e, event_type)]


# Look up the sender's email in the Directory.


def test_known_member_in_capitals_is_matched_to_member_and_company(
    account, session, published, make_message, add_member
) -> None:
    member = add_member(session, account.tenant_id, "Acme", "anh@acme.example")
    # Adapters lower-case the `From` address; Directory also ignores case and spaces.
    result = service.ingest(
        session, account, make_message(sender_external_id="  ANH@Acme.example ")
    )
    request = service.get_request(session, account.tenant_id, result.request_id)
    assert request.status == statuses.NEW
    assert (request.member_id, request.company_id) == (member.id, member.company_id)
    assert _of(published, events.RequestCreated)[0].status == statuses.NEW
    assert _of(published, events.SenderUnknown) == []


def test_member_of_two_companies_is_matched_by_the_address_they_wrote_from(
    account, session, make_message, add_member
) -> None:
    # One email per member (US-19): someone in two companies has a member row in each.
    at_acme = add_member(session, account.tenant_id, "Acme", "binh@acme.example")
    at_beta = add_member(session, account.tenant_id, "Beta", "binh@beta.example")
    for member in (at_acme, at_beta):
        result = service.ingest(session, account, make_message(sender_external_id=member.email))
        request = service.get_request(session, account.tenant_id, result.request_id)
        assert (request.member_id, request.company_id) == (member.id, member.company_id)


def test_member_of_another_tenant_is_unknown(
    engine, account, session, make_message, add_member
) -> None:
    other_tenant = uuid.uuid4()
    with Session(engine) as other:
        set_tenant(other, other_tenant)
        add_member(other, other_tenant, "Acme", "chi@acme.example")
    result = service.ingest(session, account, make_message(sender_external_id="chi@acme.example"))
    request = service.get_request(session, account.tenant_id, result.request_id)
    assert request.status == statuses.UNKNOWN_SENDER
    assert request.member_id is None


# Mark unknown senders and skip the AI draft; notify staff.


def test_unknown_sender_waits_and_staff_are_notified(
    account, session, published, make_message
) -> None:
    result = service.ingest(session, account, make_message(sender_external_id=STRANGER))
    request = service.get_request(session, account.tenant_id, result.request_id)
    assert request.status == statuses.UNKNOWN_SENDER
    assert request.status_reason == statuses.REASON_NO_MEMBER_MATCH
    assert (request.member_id, request.company_id) == (None, None)
    # The raw sender is always kept.
    assert request.sender_external_id == STRANGER
    # Labelling and drafting only pick up `new`; US-16 sends the email on SenderUnknown.
    assert _of(published, events.RequestCreated)[0].status == statuses.UNKNOWN_SENDER
    unknown = _of(published, events.SenderUnknown)
    assert [(e.request_id, e.reason) for e in unknown] == [
        (result.request_id, statuses.REASON_NO_MEMBER_MATCH)
    ]


def test_deactivated_member_is_treated_as_unknown(
    account, session, published, make_message, add_member
) -> None:
    member = add_member(session, account.tenant_id, "Acme", "dung@acme.example")
    directory.deactivate_member(session, account.tenant_id, member.id, "Moved out", "test")
    result = service.ingest(session, account, make_message(sender_external_id=member.email))
    request = service.get_request(session, account.tenant_id, result.request_id)
    assert request.status == statuses.UNKNOWN_SENDER
    assert request.status_reason == statuses.REASON_MEMBER_DEACTIVATED
    assert request.member_id is None
    unknown = _of(published, events.SenderUnknown)
    assert [e.reason for e in unknown] == [statuses.REASON_MEMBER_DEACTIVATED]
    # Staff are offered to reactivate the member, not to add a new one.
    sender = request.deactivated_sender
    assert sender is not None
    assert (sender.member_id, sender.company_name) == (member.id, "Acme")
    assert (sender.member_deactivated, sender.company_deactivated) == (True, False)
    assert request.stall is not None
    assert [a.key for a in request.stall.actions] == ["reactivate_member", "block_sender"]


def test_unknown_address_is_offered_add_as_member(account, session, make_message) -> None:
    result = service.ingest(session, account, make_message(sender_external_id=STRANGER))
    request = service.get_request(session, account.tenant_id, result.request_id)
    assert request.deactivated_sender is None
    assert request.stall is not None
    assert [a.key for a in request.stall.actions] == ["add_member", "block_sender"]


def test_member_of_a_deactivated_company_is_named(
    account, session, make_message, add_member
) -> None:
    member = add_member(session, account.tenant_id, "Acme", "em@acme.example")
    directory.deactivate_member(session, account.tenant_id, member.id, "Lease ended", "test")
    directory.deactivate_company(
        session, account.tenant_id, member.company_id, "Lease ended", "test"
    )
    result = service.ingest(session, account, make_message(sender_external_id=member.email))
    request = service.get_request(session, account.tenant_id, result.request_id)
    assert request.status_reason == statuses.REASON_MEMBER_DEACTIVATED
    assert request.deactivated_sender is not None
    assert request.deactivated_sender.company_deactivated is True


def test_reactivated_member_resumes_the_request(account, session, make_message, add_member) -> None:
    member = add_member(session, account.tenant_id, "Acme", "giang@acme.example")
    directory.deactivate_member(session, account.tenant_id, member.id, "Moved out", "test")
    result = service.ingest(session, account, make_message(sender_external_id=member.email))
    directory.reactivate_member(session, account.tenant_id, member.id, "test")
    session.commit()
    request = service.match_sender(session, account.tenant_id, result.request_id, actor="staff")
    assert request.status == statuses.NEW
    assert request.member_id == member.id
    assert request.deactivated_sender is None


def test_reason_follows_the_directory_when_read(account, session, make_message, add_member) -> None:
    # No member when the email arrived; a deactivated one with the address since: the read
    # shows the reason and button Directory gives now.
    result = service.ingest(session, account, make_message(sender_external_id=STRANGER))
    member = add_member(session, account.tenant_id, "Acme", STRANGER)
    directory.deactivate_member(session, account.tenant_id, member.id, "Moved out", "test")
    session.commit()
    request = service.get_request(session, account.tenant_id, result.request_id)
    assert request.status == statuses.UNKNOWN_SENDER
    assert request.status_reason == statuses.REASON_MEMBER_DEACTIVATED
    assert request.stall is not None
    assert [a.key for a in request.stall.actions] == ["reactivate_member", "block_sender"]


def test_forwarded_email_belongs_to_the_forwarder(account, session, make_message) -> None:
    # A member's address inside the body is never used: the forwarder is the sender.
    message = make_message(
        sender_external_id=STRANGER,
        body_text="---------- Forwarded message ---------\nFrom: customer@tenant-co.example",
    )
    result = service.ingest(session, account, message)
    request = service.get_request(session, account.tenant_id, result.request_id)
    assert request.status == statuses.UNKNOWN_SENDER


def test_unknown_sender_wins_over_no_text(account, session, make_message) -> None:
    result = service.ingest(
        session, account, make_message(sender_external_id=STRANGER, body_text="")
    )
    request = service.get_request(session, account.tenant_id, result.request_id)
    assert request.status == statuses.UNKNOWN_SENDER


def test_reply_on_an_unknown_sender_request_keeps_it_waiting(
    account, session, make_message
) -> None:
    first = service.ingest(
        session, account, make_message(sender_external_id=STRANGER, external_thread_id="t-u")
    )
    service.ingest(
        session,
        account,
        make_message(sender_external_id=STRANGER, external_thread_id="t-u", is_reply=True),
    )
    request = service.get_request(session, account.tenant_id, first.request_id)
    assert request.status == statuses.UNKNOWN_SENDER
    assert len(request.messages) == 2


def test_matched_identity_is_not_recorded_on_the_message_yet(
    account, session, make_message
) -> None:
    # CONFIRM(#23, Vy): Directory does not return the identity id; see `_match_sender`.
    result = service.ingest(session, account, make_message())
    stored = session.scalar(select(RequestMessage).where(RequestMessage.id == result.message_id))
    assert stored.member_identity_id is None


# The request resumes when the sender becomes known.


def test_staff_check_again_after_linking_resumes_the_request(
    account, session, published, make_message, add_member
) -> None:
    result = service.ingest(session, account, make_message(sender_external_id=STRANGER))
    member = add_member(session, account.tenant_id, "Elsewhere", STRANGER)
    request = service.match_sender(session, account.tenant_id, result.request_id, "staff-1")
    assert request.status == statuses.NEW
    assert request.status_reason is None
    assert (request.member_id, request.company_id) == (member.id, member.company_id)
    assert request.history[-1].reason == statuses.REASON_SENDER_MATCHED
    assert request.history[-1].created_by == "staff-1"
    matched = _of(published, events.SenderMatched)
    assert [(e.request_id, e.member_id, e.status) for e in matched] == [
        (result.request_id, member.id, statuses.NEW)
    ]


def test_check_again_without_a_match_changes_nothing(
    account, session, published, make_message
) -> None:
    result = service.ingest(session, account, make_message(sender_external_id=STRANGER))
    before = service.get_request(session, account.tenant_id, result.request_id)
    after = service.match_sender(session, account.tenant_id, result.request_id, "staff-1")
    assert after.status == statuses.UNKNOWN_SENDER
    assert len(after.history) == len(before.history)
    assert _of(published, events.SenderMatched) == []


def test_check_again_on_a_known_sender_request_changes_nothing(
    account, session, published, make_message
) -> None:
    result = service.ingest(session, account, make_message())
    request = service.match_sender(session, account.tenant_id, result.request_id, "staff-1")
    assert request.status == statuses.NEW
    assert _of(published, events.SenderMatched) == []


def test_request_without_text_resumes_as_no_text(
    account, session, make_message, add_member
) -> None:
    result = service.ingest(
        session, account, make_message(sender_external_id=STRANGER, body_text="")
    )
    add_member(session, account.tenant_id, "Elsewhere", STRANGER)
    request = service.match_sender(session, account.tenant_id, result.request_id, "staff-1")
    assert request.status == statuses.NO_TEXT
    assert request.status_reason == statuses.REASON_EMPTY_BODY


def test_directory_change_resumes_every_request_from_that_sender(
    account, session, published, make_message, add_member
) -> None:
    waiting = [
        service.ingest(session, account, make_message(sender_external_id=STRANGER)).request_id
        for _ in range(2)
    ]
    other = service.ingest(
        session, account, make_message(sender_external_id="other@elsewhere.example")
    )
    add_member(session, account.tenant_id, "Elsewhere", STRANGER)
    resumed = service.match_senders(
        session, account.tenant_id, "email", " Stranger@Elsewhere.example", "system"
    )
    assert resumed == waiting
    assert [e.request_id for e in _of(published, events.SenderMatched)] == waiting
    still = service.get_request(session, account.tenant_id, other.request_id)
    assert still.status == statuses.UNKNOWN_SENDER
    # Another channel's id never matches an email request.
    assert service.match_senders(session, account.tenant_id, "zalo", STRANGER, "system") == []


def test_match_sender_endpoint(client: TestClient, add_member) -> None:
    tenant_id = uuid.uuid4()
    headers = {"X-Tenant-Id": str(tenant_id)}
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
        result = service.ingest(
            session,
            account,
            ChannelMessage(
                channel="email",
                external_message_id="m1",
                external_thread_id="t1",
                direction="in",
                sender_external_id=STRANGER,
                received_at=datetime(2026, 11, 24, 8, 0, tzinfo=UTC),
                body_text="Xin đăng ký chỗ đậu xe.",
            ),
        )
        url = f"/api/v1/requests/{result.request_id}/match-sender"
        assert client.post(url, headers=headers).json()["status"] == "unknown_sender"
        member = add_member(session, tenant_id, "Elsewhere", STRANGER)
    body = client.post(url, headers=headers).json()
    assert body["status"] == "new"
    assert body["member_id"] == str(member.id)
    assert body["company_id"] == str(member.company_id)
    missing = client.post(f"/api/v1/requests/{uuid.uuid4()}/match-sender", headers=headers)
    assert missing.status_code == 404


# The flow after the match: labelling (US-03) and drafting (US-04) run only for known senders.


@pytest.fixture
def wired(engine: Engine, request):
    """Labelling and drafting subscribed to ingest with the given transport."""
    transport = request.param
    stops = [
        labelling.register(engine, SETTINGS, transport=transport),
        drafting.register(engine, SETTINGS, transport=transport),
    ]
    yield transport
    for stop in stops:
        stop()


@pytest.mark.parametrize("wired", [FixedTransport()], indirect=True)
def test_unknown_sender_gets_no_ai_label_or_draft(wired, account, session, make_message) -> None:
    result = service.ingest(session, account, make_message(sender_external_id=STRANGER))
    request = service.get_request(session, account.tenant_id, result.request_id)
    assert request.status == statuses.UNKNOWN_SENDER
    assert request.type is None
    assert request.drafts == []
    assert wired.calls == []  # The email never reached the AI.


@pytest.mark.parametrize("wired", [MockTransport()], indirect=True)
def test_matched_sender_continues_to_labelling_and_draft(
    wired, account, session, make_message, add_member
) -> None:
    result = service.ingest(
        session,
        account,
        make_message(
            sender_external_id=STRANGER,
            body_text="Xin đăng ký một chỗ đậu xe máy từ 15/12/2026, biển số 59X1-123.45.",
        ),
    )
    add_member(session, account.tenant_id, "Elsewhere", STRANGER)
    service.match_sender(session, account.tenant_id, result.request_id, "staff-1")
    session.expire_all()
    request = service.get_request(session, account.tenant_id, result.request_id)
    assert request.type == "new_space"
    assert request.status == statuses.AI_DRAFT_READY
    assert [d.status for d in request.drafts] == ["current"]
