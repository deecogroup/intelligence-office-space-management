"""DC-82 (US-02 follow-up): staff block an unknown sender; later mail from the address, or
its whole domain, is ignored at ingest."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from deeco.core.exceptions import BusinessRuleError, ConflictError, NotFoundError
from deeco.core.tenancy import set_tenant
from deeco.modules.channels import blocked_senders, events, replying, service, statuses
from deeco.modules.channels.models import InboundIgnored, Request
from deeco.modules.channels.schemas import ChannelMessage

from .conftest import T0

SPAM = "news@spam.example"
STAFF = "staff-1"
# Unblocking reopens what the sender wrote in the past 30 days, counted from here.
SOON = T0 + timedelta(days=1)


def _of(published: list, event_type: type) -> list:
    return [e for e in published if isinstance(e, event_type)]


def _ignored_reasons(session: Session) -> list[str]:
    return list(session.scalars(select(InboundIgnored.reason)).all())


def _requests(session: Session) -> int:
    return len(session.scalars(select(Request.id)).all())


# Block from the stall.


def test_block_from_stall_closes_the_request_and_ignores_later_mail(
    account, session, published, make_message
) -> None:
    first = service.ingest(session, account, make_message(sender_external_id=SPAM))
    before = service.get_request(session, account.tenant_id, first.request_id)
    assert before.status == statuses.UNKNOWN_SENDER
    assert "block_sender" in [a.key for a in before.stall.actions]

    closed = blocked_senders.block_request_sender(
        session,
        account.tenant_id,
        first.request_id,
        scope="address",
        note="Newsletter",
        actor=STAFF,
    )
    assert closed.status == statuses.HANDLED_MANUALLY
    assert closed.handled_note == "Sender blocked: Newsletter"
    [row] = blocked_senders.list_blocked(session, account.tenant_id)
    assert (row.value, row.kind, row.note, row.created_by) == (SPAM, "address", "Newsletter", STAFF)

    published.clear()
    result = service.ingest(session, account, make_message(sender_external_id="NEWS@Spam.example"))
    assert result.outcome == "ignored"
    assert _ignored_reasons(session) == [service.BLOCKED_SENDER]
    assert _requests(session) == 1
    # No request, so no AI step and no staff email is set off.
    assert published == []


def test_block_needs_an_unknown_sender_request(account, session, make_message, add_member) -> None:
    add_member(session, account.tenant_id, "Acme", "anh@acme.example")
    known = service.ingest(session, account, make_message(sender_external_id="anh@acme.example"))
    with pytest.raises(BusinessRuleError):
        blocked_senders.block_request_sender(
            session, account.tenant_id, known.request_id, scope="address", note=None, actor=STAFF
        )
    assert blocked_senders.list_blocked(session, account.tenant_id) == []


def test_block_from_stall_without_note_and_already_blocked(account, session, make_message) -> None:
    blocked_senders.block(session, account.tenant_id, "@spam.example", note=None, actor=STAFF)
    # Mail that came before the block is still a stalled request; blocking it only closes it.
    request = service.get_request(
        session,
        account.tenant_id,
        service.ingest(
            session, account, make_message(sender_external_id="new@other.example")
        ).request_id,
    )
    closed = blocked_senders.block_request_sender(
        session, account.tenant_id, request.id, scope="domain", note=None, actor=STAFF
    )
    assert closed.handled_note == "Sender blocked"
    values = sorted(r.value for r in blocked_senders.list_blocked(session, account.tenant_id))
    assert values == ["other.example", "spam.example"]


# Ingest ignores a blocked address and a blocked domain.


def test_blocked_domain_ignores_every_address_at_it(account, session, make_message) -> None:
    blocked_senders.block(session, account.tenant_id, "@Spam.example", note="Vendor", actor=STAFF)
    for sender in ("a@spam.example", "B@SPAM.EXAMPLE"):
        assert service.ingest(
            session, account, make_message(sender_external_id=sender)
        ).outcome == ("ignored")
    # Another domain, or a subdomain, is not blocked.
    for sender in ("a@notspam.example", "a@mail.spam.example"):
        assert service.ingest(
            session, account, make_message(sender_external_id=sender)
        ).outcome == ("created")


def test_reply_in_an_existing_thread_from_a_blocked_sender_is_ignored(
    account, session, make_message
) -> None:
    first = service.ingest(
        session, account, make_message(sender_external_id=SPAM, external_thread_id="t-spam")
    )
    blocked_senders.block_request_sender(
        session, account.tenant_id, first.request_id, scope="address", note=None, actor=STAFF
    )
    reply = service.ingest(
        session,
        account,
        make_message(sender_external_id=SPAM, external_thread_id="t-spam", is_reply=True),
    )
    assert reply.outcome == "ignored"
    request = service.get_request(session, account.tenant_id, first.request_id)
    assert len(request.messages) == 1
    assert request.status == statuses.HANDLED_MANUALLY


def test_active_member_mail_is_never_ignored(account, session, make_message, add_member) -> None:
    blocked_senders.block(session, account.tenant_id, "spam.example", note=None, actor=STAFF)
    # A member added after the domain was blocked still gets through.
    add_member(session, account.tenant_id, "Spam Co", "boss@spam.example")
    result = service.ingest(session, account, make_message(sender_external_id="boss@spam.example"))
    assert result.outcome == "created"


# Unblock.


def test_unblock_affects_only_new_mail(account, session, make_message) -> None:
    row = blocked_senders.block(session, account.tenant_id, SPAM, note=None, actor=STAFF)
    assert service.ingest(session, account, make_message(sender_external_id=SPAM)).outcome == (
        "ignored"
    )
    blocked_senders.unblock(session, account.tenant_id, row.id, actor=STAFF)
    assert blocked_senders.list_blocked(session, account.tenant_id) == []
    assert service.ingest(session, account, make_message(sender_external_id=SPAM)).outcome == (
        "created"
    )
    # The ignored email stays ignored.
    assert _ignored_reasons(session) == [service.BLOCKED_SENDER]
    assert _requests(session) == 1


def test_unblock_puts_the_blocked_request_back_in_unknown_sender(
    account, session, make_message
) -> None:
    first = service.ingest(session, account, make_message(sender_external_id=SPAM))
    other = service.ingest(session, account, make_message(sender_external_id="x@ok.example"))
    blocked_senders.block_request_sender(
        session, account.tenant_id, first.request_id, scope="address", note="Spam", actor=STAFF
    )
    service.get_request(session, account.tenant_id, other.request_id)
    [row] = blocked_senders.list_blocked(session, account.tenant_id)

    result = blocked_senders.unblock(session, account.tenant_id, row.id, actor=STAFF, now=SOON)
    assert result.reopened_request_ids == [first.request_id]
    request = service.get_request(session, account.tenant_id, first.request_id)
    assert request.status == statuses.UNKNOWN_SENDER
    assert request.status_reason == statuses.REASON_NO_MEMBER_MATCH
    assert request.handled_note is None
    assert request.stall is not None
    # Unblocking twice finds nothing.
    with pytest.raises(NotFoundError):
        blocked_senders.unblock(session, account.tenant_id, row.id, actor=STAFF, now=SOON)


def test_unblock_keeps_requests_closed_by_hand_or_still_blocked(
    account, session, make_message
) -> None:
    by_address = service.ingest(session, account, make_message(sender_external_id=SPAM))
    by_domain = service.ingest(
        session, account, make_message(sender_external_id="other@spam.example")
    )
    by_hand = service.ingest(session, account, make_message(sender_external_id="hand@spam.example"))
    replying.handle_manually(
        session, account.tenant_id, by_hand.request_id, note="Called them", actor=STAFF
    )
    blocked_senders.block_request_sender(
        session, account.tenant_id, by_address.request_id, scope="address", note=None, actor=STAFF
    )
    blocked_senders.block_request_sender(
        session, account.tenant_id, by_domain.request_id, scope="domain", note=None, actor=STAFF
    )
    rows = {r.value: r for r in blocked_senders.list_blocked(session, account.tenant_id)}

    # The domain still blocks the address: its request stays closed.
    kept = blocked_senders.unblock(session, account.tenant_id, rows[SPAM].id, actor=STAFF, now=SOON)
    assert kept.reopened_request_ids == []
    # The domain goes: both blocked requests come back; the one closed by hand does not.
    back = blocked_senders.unblock(
        session, account.tenant_id, rows["spam.example"].id, actor=STAFF, now=SOON
    )
    assert back.reopened_request_ids == [by_address.request_id, by_domain.request_id]
    closed = service.get_request(session, account.tenant_id, by_hand.request_id)
    assert closed.status == statuses.HANDLED_MANUALLY


def test_unblock_continues_a_request_whose_sender_is_a_member_by_now(
    account, session, published, make_message, add_member
) -> None:
    first = service.ingest(session, account, make_message(sender_external_id="new@acme.example"))
    blocked_senders.block_request_sender(
        session, account.tenant_id, first.request_id, scope="address", note=None, actor=STAFF
    )
    member = add_member(session, account.tenant_id, "Acme", "new@acme.example")
    [row] = blocked_senders.list_blocked(session, account.tenant_id)
    published.clear()
    blocked_senders.unblock(session, account.tenant_id, row.id, actor=STAFF, now=SOON)
    request = service.get_request(session, account.tenant_id, first.request_id)
    assert request.status == statuses.NEW
    assert request.member_id == member.id
    assert [e.request_id for e in _of(published, events.SenderMatched)] == [first.request_id]


def test_unblock_reopens_only_the_past_month(account, session, make_message) -> None:
    old = service.ingest(
        session,
        account,
        make_message(sender_external_id=SPAM, received_at=T0 - timedelta(days=31)),
    )
    recent = service.ingest(
        session, account, make_message(sender_external_id="b@spam.example", received_at=T0)
    )
    row = blocked_senders.block(session, account.tenant_id, "@spam.example", note=None, actor=STAFF)
    assert row.closed_request_ids == [old.request_id, recent.request_id]

    result = blocked_senders.unblock(session, account.tenant_id, row.id, actor=STAFF, now=SOON)
    assert result.reopened_request_ids == [recent.request_id]
    still = service.get_request(session, account.tenant_id, old.request_id)
    assert still.status == statuses.HANDLED_MANUALLY
    assert still.status_reason == statuses.REASON_SENDER_BLOCKED


# Blocking closes the open requests from the sender.


def test_block_closes_the_open_requests_from_the_domain(account, session, make_message) -> None:
    first = service.ingest(session, account, make_message(sender_external_id=SPAM))
    second = service.ingest(session, account, make_message(sender_external_id="B@Spam.example"))
    by_hand = service.ingest(session, account, make_message(sender_external_id="c@spam.example"))
    replying.handle_manually(
        session, account.tenant_id, by_hand.request_id, note="Called them", actor=STAFF
    )
    others = [
        service.ingest(session, account, make_message(sender_external_id=sender)).request_id
        for sender in ("a@notspam.example", "a@mail.spam.example", "a@spam_example")
    ]

    row = blocked_senders.block(
        session, account.tenant_id, "@spam.example", note="Ads", actor=STAFF
    )
    assert row.value == "spam.example"
    assert row.closed_request_ids == [first.request_id, second.request_id]
    for request_id in row.closed_request_ids:
        request = service.get_request(session, account.tenant_id, request_id)
        assert request.status == statuses.HANDLED_MANUALLY
        assert request.status_reason == statuses.REASON_SENDER_BLOCKED
        assert request.handled_note == "Sender blocked: Ads"
    # Closed by hand keeps its note; other domains and subdomains stay open.
    kept = service.get_request(session, account.tenant_id, by_hand.request_id)
    assert kept.handled_note == "Called them"
    for request_id in others:
        request = service.get_request(session, account.tenant_id, request_id)
        assert request.status == statuses.UNKNOWN_SENDER


def test_block_from_stall_closes_the_senders_other_requests(
    account, session, make_message, add_member
) -> None:
    blocked_senders.block(session, account.tenant_id, "@spam.example", note=None, actor=STAFF)
    # A member added after the domain was blocked; their request is not closed.
    add_member(session, account.tenant_id, "Spam Co", "boss@spam.example")
    member = service.ingest(session, account, make_message(sender_external_id="boss@spam.example"))
    first = service.ingest(session, account, make_message(sender_external_id="a@other.example"))
    second = service.ingest(session, account, make_message(sender_external_id="b@other.example"))

    blocked_senders.block_request_sender(
        session, account.tenant_id, first.request_id, scope="domain", note=None, actor=STAFF
    )
    request = service.get_request(session, account.tenant_id, second.request_id)
    assert request.status == statuses.HANDLED_MANUALLY
    assert request.status_reason == statuses.REASON_SENDER_BLOCKED

    # The domain was already blocked: blocking from a request there skips the member.
    third = service.ingest(session, account, make_message(sender_external_id="c@spam.example"))
    assert third.outcome == "ignored"
    still = service.get_request(session, account.tenant_id, member.request_id)
    assert statuses.STATUS_GROUP[still.status] != statuses.GROUP_CLOSED


# Member addresses cannot be blocked.


def test_active_member_address_or_domain_cannot_be_blocked(
    account, session, make_message, add_member
) -> None:
    add_member(session, account.tenant_id, "Acme", "anh@acme.example")
    with pytest.raises(BusinessRuleError, match="active member"):
        blocked_senders.block(
            session, account.tenant_id, "ANH@acme.example", note=None, actor=STAFF
        )
    with pytest.raises(BusinessRuleError, match="Active members"):
        blocked_senders.block(session, account.tenant_id, "@acme.example", note=None, actor=STAFF)
    # Another address at the domain is fine.
    blocked_senders.block(session, account.tenant_id, "spam@acme.example", note=None, actor=STAFF)
    # The stall's "whole domain" choice is refused the same way.
    stalled = service.ingest(session, account, make_message(sender_external_id="x@acme.example"))
    with pytest.raises(BusinessRuleError, match="Active members"):
        blocked_senders.block_request_sender(
            session, account.tenant_id, stalled.request_id, scope="domain", note=None, actor=STAFF
        )
    request = service.get_request(session, account.tenant_id, stalled.request_id)
    assert request.status == statuses.UNKNOWN_SENDER


def test_find_block_for_the_member_form_warning(account, session) -> None:
    blocked_senders.block(session, account.tenant_id, "@spam.example", note=None, actor=STAFF)
    match = blocked_senders.find_block(session, account.tenant_id, " New@Spam.example ")
    assert match is not None and match.value == "spam.example"
    assert blocked_senders.find_block(session, account.tenant_id, "new@ok.example") is None


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Name@Example.com ", ("address", "name@example.com")),
        ("@Example.com", ("domain", "example.com")),
        ("example.com", ("domain", "example.com")),
    ],
)
def test_parse(raw: str, expected: tuple[str, str]) -> None:
    assert blocked_senders.parse(raw) == expected


@pytest.mark.parametrize("raw", ["", "  ", "a b@x.com", "@nodot", "a@@x.com", "@x.com.", "@"])
def test_parse_refuses(raw: str) -> None:
    with pytest.raises(BusinessRuleError):
        blocked_senders.parse(raw)


def test_block_twice_is_a_conflict(account, session) -> None:
    blocked_senders.block(session, account.tenant_id, SPAM, note=None, actor=STAFF)
    with pytest.raises(ConflictError):
        blocked_senders.block(session, account.tenant_id, SPAM.upper(), note=None, actor=STAFF)


def test_unknown_sender_event_not_raised_for_blocked(account, session, published, make_message):
    blocked_senders.block(session, account.tenant_id, SPAM, note=None, actor=STAFF)
    service.ingest(session, account, make_message(sender_external_id=SPAM))
    assert _of(published, events.SenderUnknown) == []


# API.


def test_block_sender_endpoints(client: TestClient, add_member) -> None:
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
                sender_external_id=SPAM,
                received_at=datetime(2026, 11, 24, 8, 0, tzinfo=UTC),
                body_text="Big sale!",
            ),
        )
        add_member(session, tenant_id, "Acme", "anh@acme.example")

    url = f"/api/v1/requests/{result.request_id}/block-sender"
    body = client.post(url, json={"scope": "domain", "note": " Spam "}, headers=headers).json()
    assert body["status"] == "handled_manually"
    assert body["handled_note"] == "Sender blocked: Spam"

    listed = client.get("/api/v1/requests/blocked-senders", headers=headers).json()
    assert [(r["value"], r["kind"], r["note"]) for r in listed] == [
        ("spam.example", "domain", "Spam")
    ]

    match = client.get(
        "/api/v1/requests/blocked-senders/match",
        params={"email": "x@spam.example"},
        headers=headers,
    )
    assert match.json()["value"] == "spam.example"
    none = client.get(
        "/api/v1/requests/blocked-senders/match", params={"email": "x@ok.example"}, headers=headers
    )
    assert none.json() is None

    added = client.post(
        "/api/v1/requests/blocked-senders", json={"value": "bad@ok.example"}, headers=headers
    )
    assert added.status_code == 201
    assert added.json()["kind"] == "address"
    assert added.json()["closed_request_ids"] == []
    refused = client.post(
        "/api/v1/requests/blocked-senders", json={"value": "anh@acme.example"}, headers=headers
    )
    assert refused.status_code == 422
    twice = client.post(
        "/api/v1/requests/blocked-senders", json={"value": "BAD@ok.example"}, headers=headers
    )
    assert twice.status_code == 409

    gone = client.delete(f"/api/v1/requests/blocked-senders/{added.json()['id']}", headers=headers)
    assert gone.status_code == 200
    assert gone.json() == {"reopened_request_ids": []}
    missing = client.delete(f"/api/v1/requests/blocked-senders/{uuid.uuid4()}", headers=headers)
    assert missing.status_code == 404
    listed = client.get("/api/v1/requests/blocked-senders", headers=headers).json()
    assert [r["value"] for r in listed] == ["spam.example"]
