"""#60: a Directory change that makes a sender known continues their waiting requests, with
no "Check the sender again". Directory notes the address and hands it over after the commit
(`directory.service.on_sender_known`); Channels re-checks the requests waiting on it."""

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from deeco.core.tenancy import set_tenant
from deeco.modules.channels import events, service, statuses
from deeco.modules.channels.schemas import ChannelMessage
from deeco.modules.directory import service as directory
from deeco.modules.directory.schemas import CompanyCreate, MemberCreate, MemberIdentityCreate

STRANGER = "stranger@elsewhere.example"


@pytest.fixture
def matching() -> Iterator[None]:
    """As in the API: Channels listens to Directory changes."""
    stop = service.match_senders_on_directory_changes()
    yield
    stop()


def _waiting(session: Session, account, make_message, sender: str = STRANGER) -> uuid.UUID:
    result = service.ingest(session, account, make_message(sender_external_id=sender))
    assert service.get_request(session, account.tenant_id, result.request_id).status == (
        statuses.UNKNOWN_SENDER
    )
    return result.request_id


def _status(session: Session, account, request_id: uuid.UUID) -> str:
    session.expire_all()
    return service.get_request(session, account.tenant_id, request_id).status


def _company(session: Session, tenant_id: uuid.UUID, name: str = "Elsewhere Co"):
    return directory.create_company(session, tenant_id, CompanyCreate(name=name), "staff-1")


def test_creating_the_member_continues_their_waiting_requests(
    account, session, make_message, published, matching
) -> None:
    first = _waiting(session, account, make_message)
    second = _waiting(session, account, make_message)
    other = _waiting(session, account, make_message, sender="other@elsewhere.example")

    company = _company(session, account.tenant_id)
    member = directory.create_member(
        session,
        account.tenant_id,
        MemberCreate(
            company_id=company.id, full_name="New Member", email="Stranger@Elsewhere.example"
        ),
        "staff-1",
    )

    matched = [e for e in published if isinstance(e, events.SenderMatched)]
    assert [e.request_id for e in matched] == [first, second]
    assert {e.member_id for e in matched} == {member.id}
    assert _status(session, account, first) == statuses.NEW
    assert _status(session, account, other) == statuses.UNKNOWN_SENDER


def test_adding_the_address_to_a_member_continues_the_request(
    account, session, make_message, add_member, matching
) -> None:
    request_id = _waiting(session, account, make_message)
    member = add_member(session, account.tenant_id, "Orchid", "mai@orchid.example")
    directory.add_identity(
        session,
        account.tenant_id,
        member.id,
        MemberIdentityCreate(channel="email", external_id=STRANGER),
        "staff-1",
    )
    assert _status(session, account, request_id) == statuses.NEW


def test_giving_a_member_the_email_continues_the_request(
    account, session, make_message, matching
) -> None:
    from deeco.modules.directory.schemas import MemberUpdate

    request_id = _waiting(session, account, make_message)
    company = _company(session, account.tenant_id)
    member = directory.create_member(
        session,
        account.tenant_id,
        MemberCreate(company_id=company.id, full_name="No Email Yet"),
        "staff-1",
    )
    assert _status(session, account, request_id) == statuses.UNKNOWN_SENDER
    directory.update_member(
        session, account.tenant_id, member.id, MemberUpdate(email=STRANGER), "staff-1"
    )
    assert _status(session, account, request_id) == statuses.NEW


def test_reactivating_the_member_continues_the_request(
    account, session, make_message, add_member, matching
) -> None:
    member = add_member(session, account.tenant_id, "Elsewhere Co", STRANGER)
    directory.deactivate_member(session, account.tenant_id, member.id, "left", "staff-1")
    request_id = _waiting(session, account, make_message)
    directory.reactivate_member(session, account.tenant_id, member.id, "staff-1")
    assert _status(session, account, request_id) == statuses.NEW


def test_a_change_that_does_not_commit_continues_nothing(
    account, session, make_message, matching
) -> None:
    request_id = _waiting(session, account, make_message)
    company = _company(session, account.tenant_id)
    directory._add_member(
        session,
        account.tenant_id,
        MemberCreate(company_id=company.id, full_name="Not Saved", email=STRANGER),
        "staff-1",
    )
    session.rollback()
    # A later commit of something else does not bring the dropped note back.
    _company(session, account.tenant_id, "Another Co")
    assert _status(session, account, request_id) == statuses.UNKNOWN_SENDER


def test_without_a_subscriber_directory_changes_nothing_in_channels(
    account, session, make_message, add_member
) -> None:
    request_id = _waiting(session, account, make_message)
    add_member(session, account.tenant_id, "Elsewhere Co", STRANGER)
    assert _status(session, account, request_id) == statuses.UNKNOWN_SENDER


def test_a_failing_subscriber_never_fails_the_directory_change(
    account, session, make_message
) -> None:
    def broken(*args) -> None:
        raise RuntimeError("boom")

    stop = directory.on_sender_known(broken)
    try:
        company = _company(session, account.tenant_id)
        member = directory.create_member(
            session,
            account.tenant_id,
            MemberCreate(company_id=company.id, full_name="Saved", email=STRANGER),
            "staff-1",
        )
    finally:
        stop()
    assert directory.get_member(session, account.tenant_id, member.id) is not None


def test_adding_a_member_in_the_staff_app_continues_the_request(client: TestClient) -> None:
    """The API subscribes at startup, so the Directory screens continue waiting requests."""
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
        request_id = service.ingest(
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
        ).request_id
        company = _company(session, tenant_id)

    created = client.post(
        "/api/v1/directory/members",
        json={"company_id": str(company.id), "full_name": "New Member", "email": STRANGER},
        headers=headers,
    )
    assert created.status_code in (200, 201), created.text
    detail = client.get(f"/api/v1/requests/{request_id}", headers=headers).json()
    assert (detail["status"], detail["member_id"]) == ("new", created.json()["id"])
