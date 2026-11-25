"""US-17 (#58): staff edit the AI draft or write a reply, send it from the app in the same
thread, and see who sent it; "Handle manually" closes a request with a required note."""

import uuid
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from deeco.core.exceptions import BusinessRuleError, ConflictError
from deeco.core.tenancy import set_tenant
from deeco.modules.channels import replies, replying, service, statuses
from deeco.modules.channels.adapters import SendError
from deeco.modules.channels.adapters.fake import FakeMailbox
from deeco.modules.channels.models import OutboundMessage, ReplyDraft
from deeco.modules.channels.schemas import ChannelMessage

from .conftest import CUSTOMER, T0

DRAFT = "Kính gửi Quý khách,\n\nBãi xe đã nhận yêu cầu.\n\nTrân trọng"
EDITED = (
    "Kính gửi anh Bảo,\n\nBãi xe đã nhận yêu cầu, chúng tôi sẽ trả lời trong hôm nay.\n\nTrân trọng"
)


@pytest.fixture
def mailbox() -> FakeMailbox:
    return FakeMailbox()


def _request_with_draft(session, account, make_message, *, instruction="acknowledge"):
    result = service.ingest(session, account, make_message(external_ref="cust-1@tenant-co.example"))
    service.set_request_status(
        session, account.tenant_id, result.request_id, statuses.AI_DRAFT_READY, "system"
    )
    draft = ReplyDraft(
        tenant_id=account.tenant_id,
        request_id=result.request_id,
        message_id=result.message_id,
        language="vi",
        trigger="auto",
        instruction=instruction,
        status="current",
        subject="Re: Đăng ký chỗ đậu xe",
        body=DRAFT,
        prompt_version="draft_reply.v1",
        created_by="system",
        created_at=datetime.now(UTC),
    )
    session.add(draft)
    session.commit()
    return result.request_id, draft.id


def _send(session, account, mailbox, request_id, **fields):
    params = {
        "body": EDITED,
        "outcome": "waiting_for_reply",
        "idempotency_key": "editor-1-key",
        "actor": "staff-bao",
        "adapter_for": lambda acct: mailbox,
    }
    return replying.send_staff_reply(session, account.tenant_id, request_id, **{**params, **fields})


# Edit the AI draft or write from scratch; send in the same thread


def test_edited_draft_is_sent_once_in_the_thread(account, session, make_message, mailbox) -> None:
    request_id, draft_id = _request_with_draft(session, account, make_message)
    read = _send(session, account, mailbox, request_id, draft_id=draft_id)
    [(_, kind, reply, _)] = mailbox.sent
    assert (kind, reply.to, reply.body) == ("reply", CUSTOMER, EDITED)
    assert reply.in_reply_to == "cust-1@tenant-co.example"
    assert reply.subject  # the original subject; the adapter adds "Re:"
    assert read.status == statuses.WAITING_FOR_REPLY
    out = [m for m in read.messages if m.direction == "out"]
    assert len(out) == 1
    assert (out[0].body_text, out[0].sent_by) == (EDITED, "staff-bao")
    assert (out[0].reply_draft_id, out[0].edited_from_draft) == (draft_id, True)
    assert [d.status for d in read.drafts if d.id == draft_id] == ["sent"]


def test_draft_sent_unchanged_is_marked_not_edited(account, session, make_message, mailbox) -> None:
    request_id, draft_id = _request_with_draft(session, account, make_message)
    read = _send(session, account, mailbox, request_id, draft_id=draft_id, body=DRAFT)
    assert [m.edited_from_draft for m in read.messages if m.direction == "out"] == [False]


def test_reply_written_from_scratch(account, session, make_message, mailbox) -> None:
    result = service.ingest(session, account, make_message())
    read = _send(session, account, mailbox, result.request_id, body="Chúng tôi sẽ gọi lại.")
    [out] = [m for m in read.messages if m.direction == "out"]
    assert (out.body_text, out.reply_draft_id, out.edited_from_draft) == (
        "Chúng tôi sẽ gọi lại.",
        None,
        None,
    )


def test_double_click_sends_one_email(account, session, make_message, mailbox) -> None:
    request_id, draft_id = _request_with_draft(session, account, make_message)
    first = _send(session, account, mailbox, request_id, draft_id=draft_id)
    second = _send(session, account, mailbox, request_id, draft_id=draft_id)
    assert len(mailbox.sent) == 1
    assert len([m for m in second.messages if m.direction == "out"]) == 1
    assert second.status == first.status
    assert len(second.history) == len(first.history)


# Status after sending


def test_final_reply_moves_to_sent(account, session, make_message, mailbox) -> None:
    request_id, draft_id = _request_with_draft(session, account, make_message)
    read = _send(session, account, mailbox, request_id, draft_id=draft_id, outcome="sent")
    assert read.status == statuses.SENT
    assert read.closed_at is not None
    assert read.history[-1].reason == statuses.REASON_REPLY_SENT
    assert read.history[-1].created_by == "staff-bao"


def test_question_for_missing_details_waits_in_needs_info(
    account, session, make_message, mailbox
) -> None:
    request_id, draft_id = _request_with_draft(
        session, account, make_message, instruction=replies.ASK_MISSING_DETAILS
    )
    read = _send(session, account, mailbox, request_id, draft_id=draft_id)
    assert read.status == statuses.NEEDS_INFO
    assert read.history[-1].reason == statuses.REASON_DETAILS_REQUESTED


def test_reply_to_an_unknown_sender_is_allowed(account, session, make_message, mailbox) -> None:
    result = service.ingest(
        session, account, make_message(sender_external_id="new@elsewhere.example")
    )
    assert service.get_request(session, account.tenant_id, result.request_id).status == (
        statuses.UNKNOWN_SENDER
    )
    read = _send(
        session, account, mailbox, result.request_id, body="Could you tell us your company?"
    )
    assert mailbox.sent[0][2].to == "new@elsewhere.example"
    assert read.status == statuses.WAITING_FOR_REPLY


# Failures change nothing


def test_failed_send_leaves_the_request_as_it_was(account, session, make_message, mailbox) -> None:
    request_id, draft_id = _request_with_draft(session, account, make_message)
    mailbox.fail_next = SendError("invalid_recipient")
    with pytest.raises(BusinessRuleError):
        _send(session, account, mailbox, request_id, draft_id=draft_id)
    read = service.get_request(session, account.tenant_id, request_id)
    assert read.status == statuses.AI_DRAFT_READY
    assert [d.status for d in read.drafts if d.id == draft_id] == ["current"]
    # Trying again with the same key sends it.
    assert _send(session, account, mailbox, request_id, draft_id=draft_id).status == (
        statuses.WAITING_FOR_REPLY
    )
    assert len(mailbox.sent) == 1


def test_mailbox_without_sign_in_is_refused(account, session, make_message) -> None:
    result = service.ingest(session, account, make_message())
    with pytest.raises(replying.MailboxNotConfigured):
        _send(session, account, None, result.request_id, adapter_for=lambda acct: None)


def test_an_older_draft_cannot_be_sent(account, session, make_message, mailbox) -> None:
    request_id, draft_id = _request_with_draft(session, account, make_message)
    draft = session.get(ReplyDraft, draft_id)
    draft.status = "replaced"
    session.commit()
    with pytest.raises(ConflictError):
        _send(session, account, mailbox, request_id, draft_id=draft_id)
    assert mailbox.sent == []


def test_empty_reply_is_refused(account, session, make_message, mailbox) -> None:
    result = service.ingest(session, account, make_message())
    with pytest.raises(BusinessRuleError):
        _send(session, account, mailbox, result.request_id, body="   ")
    assert mailbox.sent == []


# Handle manually


def test_handle_manually_needs_a_note(account, session, make_message) -> None:
    result = service.ingest(session, account, make_message())
    with pytest.raises(BusinessRuleError):
        replying.handle_manually(session, account.tenant_id, result.request_id, note=" ", actor="s")
    assert service.get_request(session, account.tenant_id, result.request_id).status == statuses.NEW


def test_handle_manually_closes_with_the_note(account, session, make_message) -> None:
    result = service.ingest(session, account, make_message())
    read = replying.handle_manually(
        session,
        account.tenant_id,
        result.request_id,
        note="Called the customer.",
        actor="staff-bao",
    )
    assert (read.status, read.handled_note) == (statuses.HANDLED_MANUALLY, "Called the customer.")
    assert read.status_group == statuses.GROUP_CLOSED
    assert (read.history[-1].reason, read.history[-1].created_by) == (
        statuses.REASON_HANDLED_MANUALLY,
        "staff-bao",
    )
    with pytest.raises(BusinessRuleError):
        replying.handle_manually(session, account.tenant_id, result.request_id, note="x", actor="s")


# API


def test_reply_and_handle_manually_through_the_api(client: TestClient, add_member) -> None:
    mailbox = FakeMailbox()
    client.app.state.mailboxes = lambda account: mailbox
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
        ids = [
            service.ingest(
                session,
                account,
                ChannelMessage(
                    channel="email",
                    external_message_id=f"api-{n}",
                    external_thread_id=f"api-thread-{n}",
                    direction="in",
                    sender_external_id=CUSTOMER,
                    received_at=T0,
                    subject="Parking",
                    body_text="Xin chào",
                ),
            ).request_id
            for n in (1, 2)
        ]
    headers = {"X-Tenant-Id": str(tenant_id)}
    body = {"body": "Thanks, noted.", "outcome": "sent", "idempotency_key": "api-key-0001"}
    sent = client.post(f"/api/v1/requests/{ids[0]}/reply", json=body, headers=headers)
    assert sent.status_code == 200, sent.text
    assert sent.json()["status"] == statuses.SENT
    again = client.post(f"/api/v1/requests/{ids[0]}/reply", json=body, headers=headers)
    assert again.status_code == 200 and len(mailbox.sent) == 1

    refused = client.post(
        f"/api/v1/requests/{ids[1]}/handle-manually", json={"note": ""}, headers=headers
    )
    assert refused.status_code == 422
    handled = client.post(
        f"/api/v1/requests/{ids[1]}/handle-manually", json={"note": "Phoned them."}, headers=headers
    )
    assert handled.status_code == 200, handled.text
    assert handled.json()["handled_note"] == "Phoned them."

    client.app.state.mailboxes = lambda account: None
    unset = client.post(
        f"/api/v1/requests/{ids[0]}/reply",
        json={**body, "idempotency_key": "api-key-0002"},
        headers=headers,
    )
    assert unset.status_code == 422
    assert "sign-in is not set up" in unset.json()["detail"]
    with Session(client.app.state.engine) as session:
        set_tenant(session, tenant_id)
        assert len(session.scalars(select(OutboundMessage)).all()) == 1
