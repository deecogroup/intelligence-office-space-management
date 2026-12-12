"""#41: idempotent sending. One email per idempotency key: a double click, a retry or a
lost answer never sends twice, and a sent reply is stored in the request's thread."""

import base64
import email
from datetime import timedelta
from email import policy

import pytest
from sqlalchemy import select

from deeco.core.exceptions import BusinessRuleError
from deeco.modules.channels import outbound, service
from deeco.modules.channels.adapters import SendError, SendOutcomeUnknown, SendRateLimited
from deeco.modules.channels.adapters.fake import FakeMailbox
from deeco.modules.channels.adapters.gmail import GmailAdapter, reply_subject
from deeco.modules.channels.models import OutboundMessage, RequestMessage
from deeco.modules.channels.schemas import ChannelMessage

from .conftest import MAILBOX, T0
from .test_gmail import gmail_message

# `make_message`'s default sender.
CUSTOMER = "customer@tenant-co.example"

BODY = "Kính gửi Quý khách,\n\nBãi xe đã nhận yêu cầu đăng ký chỗ đậu xe máy.\n\nTrân trọng"


@pytest.fixture
def mailbox() -> FakeMailbox:
    return FakeMailbox()


@pytest.fixture
def inbound(account, session, make_message):
    """A customer email on a request, with thread headers as the Gmail adapter keeps them."""
    message = make_message(
        external_ref="cust-1@tenant-co.example",
        channel_data={"headers": {"references": "<older@tenant-co.example>"}},
    )
    result = service.ingest(session, account, message)
    stored = session.scalar(select(RequestMessage).where(RequestMessage.id == result.message_id))
    return stored


def _reply(session, account, mailbox, inbound, key="reply:draft-1", body=BODY):
    return outbound.send_reply(
        session,
        account,
        mailbox,
        request_id=inbound.request_id,
        reply_to_message_id=inbound.id,
        body=body,
        idempotency_key=key,
        actor="staff-1",
    )


def _row(session, key="reply:draft-1") -> OutboundMessage:
    session.expire_all()
    return session.scalar(select(OutboundMessage).where(OutboundMessage.idempotency_key == key))


# Replies


def test_reply_goes_to_the_sender_in_the_same_thread(account, session, mailbox, inbound) -> None:
    result = _reply(session, account, mailbox, inbound)
    assert result.status == "sent" and result.sent_now
    [(key, kind, reply, sent)] = mailbox.sent
    assert (key, kind) == ("reply:draft-1", "reply")
    assert reply.to == CUSTOMER
    assert reply.thread_id == inbound.external_thread_id
    assert reply.in_reply_to == "cust-1@tenant-co.example"
    assert reply.references == ["older@tenant-co.example"]
    row = _row(session)
    assert (row.status, row.attempts) == ("sent", 1)
    assert row.external_message_id == sent.external_message_id


def test_sent_reply_is_stored_in_the_thread_as_out(account, session, mailbox, inbound) -> None:
    result = _reply(session, account, mailbox, inbound)
    read = service.get_request(session, account.tenant_id, inbound.request_id)
    out = [m for m in read.messages if m.direction == "out"]
    assert len(out) == 1 and out[0].id == result.message_id
    stored = session.get(RequestMessage, result.message_id)
    assert (stored.sent_by, stored.outbound_message_id) == ("staff-1", result.outbound_id)
    assert stored.sender_external_id == MAILBOX
    # The thread keeps the email as sent: the greeting has the sender's name.
    [(_, _, reply, _)] = mailbox.sent
    assert stored.body_text == reply.body != BODY
    assert stored.body_text.startswith("Kính gửi Customer")


def test_same_key_twice_sends_one_email(account, session, mailbox, inbound) -> None:
    first = _reply(session, account, mailbox, inbound)
    second = _reply(session, account, mailbox, inbound)
    assert len(mailbox.sent) == 1
    assert (second.status, second.sent_now) == ("sent", False)
    assert (second.outbound_id, second.message_id) == (first.outbound_id, first.message_id)


def test_poller_seeing_the_sent_reply_adds_nothing(account, session, mailbox, inbound) -> None:
    result = _reply(session, account, mailbox, inbound)
    [(_, _, _, sent)] = mailbox.sent
    seen = service.ingest(
        session,
        account,
        ChannelMessage(
            channel="email",
            external_message_id=sent.external_message_id,
            external_thread_id=sent.external_thread_id,
            direction="out",
            sender_external_id=MAILBOX,
            received_at=sent.sent_at,
            body_text=BODY,
            is_reply=True,
        ),
    )
    assert seen.outcome == "duplicate"
    read = service.get_request(session, account.tenant_id, inbound.request_id)
    assert [m.id for m in read.messages if m.direction == "out"] == [result.message_id]


def test_a_send_in_flight_is_not_sent_again(account, session, mailbox, inbound) -> None:
    # Another call claimed the key and is waiting for Gmail.
    _reply(session, account, mailbox, inbound, key="reply:busy")
    row = _row(session, "reply:busy")
    row.status = "sending"
    session.commit()
    mailbox.sent.clear()
    again = _reply(session, account, mailbox, inbound, key="reply:busy")
    assert again.status == "sending"
    assert mailbox.sent == []


# Failures


def test_refused_send_fails_and_can_be_sent_again(account, session, mailbox, inbound) -> None:
    mailbox.fail_next = SendError("invalid_recipient")
    failed = _reply(session, account, mailbox, inbound)
    assert failed.status == "failed" and mailbox.sent == []
    assert _row(session).last_error == "invalid_recipient"
    retried = _reply(session, account, mailbox, inbound)
    assert retried.status == "sent" and len(mailbox.sent) == 1
    assert _row(session).attempts == 2


def test_rate_limit_is_reported_not_raised(account, session, mailbox, inbound) -> None:
    mailbox.fail_next = SendRateLimited()
    result = _reply(session, account, mailbox, inbound)
    assert result.status == "rate_limited"
    assert _row(session).status == "failed"


def test_lost_answer_is_resolved_without_a_second_send(account, session, mailbox, inbound) -> None:
    # Gmail accepted the send, but the answer timed out.
    mailbox.fail_next = SendOutcomeUnknown("timeout")
    lost = _reply(session, account, mailbox, inbound)
    assert lost.status == "unknown" and len(mailbox.sent) == 1
    retried = _reply(session, account, mailbox, inbound)
    assert retried.status == "sent"
    assert len(mailbox.sent) == 1  # Found in sent mail, not sent again.
    assert retried.message_id is not None


def test_lost_answer_that_never_left_is_sent_on_retry(account, session, mailbox, inbound) -> None:
    mailbox.fail_next = SendOutcomeUnknown("timeout")
    _reply(session, account, mailbox, inbound)
    mailbox.sent.clear()  # It never reached Gmail.
    retried = _reply(session, account, mailbox, inbound)
    assert retried.status == "sent" and len(mailbox.sent) == 1


def test_a_stale_sending_row_is_looked_up_before_sending(
    account, session, mailbox, inbound
) -> None:
    # The worker stopped while Gmail was sending: the row stays `sending`.
    _reply(session, account, mailbox, inbound)
    row = _row(session)
    row.status = "sending"
    row.last_attempt_at = row.last_attempt_at - outbound.STALE_SENDING - timedelta(seconds=1)
    session.commit()
    again = _reply(session, account, mailbox, inbound)
    assert again.status == "sent" and len(mailbox.sent) == 1


# Rules


def test_only_a_customer_message_can_be_answered(account, session, mailbox, inbound) -> None:
    sent = _reply(session, account, mailbox, inbound)
    with pytest.raises(BusinessRuleError):
        outbound.send_reply(
            session,
            account,
            mailbox,
            request_id=inbound.request_id,
            reply_to_message_id=sent.message_id,
            body=BODY,
            idempotency_key="reply:to-ourselves",
            actor="staff-1",
        )


def test_empty_reply_is_refused(account, session, mailbox, inbound) -> None:
    with pytest.raises(BusinessRuleError):
        _reply(session, account, mailbox, inbound, body="  ")
    assert mailbox.sent == []


def test_a_key_cannot_be_reused_for_another_message(account, session, mailbox, inbound) -> None:
    _reply(session, account, mailbox, inbound, key="shared")
    with pytest.raises(BusinessRuleError):
        outbound.send_new(
            session,
            account,
            mailbox,
            to=["staff@bebee.example"],
            subject="Notice",
            body="Text",
            idempotency_key="shared",
            actor="system",
        )


# New messages (US-16, US-20)


def test_send_new_once_per_key_and_not_stored_on_a_request(account, session, mailbox) -> None:
    def notice():
        return outbound.send_new(
            session,
            account,
            mailbox,
            to=["staff@bebee.example"],
            subject="Yêu cầu mới",
            body="Có yêu cầu mới.",
            idempotency_key="notice:request-1:created",
            actor="system",
        )

    first, second = notice(), notice()
    assert first.status == second.status == "sent"
    assert len(mailbox.sent) == 1 and mailbox.sent[0][1] == "new"
    assert first.message_id is None


# Gmail adapter (recorded API)


class RecordingGmail:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str, str | None]] = []
        self.listed: dict[str, dict] = {}

    def send_message(self, mailbox: str, raw: str, thread_id: str | None) -> dict:
        self.sent.append((mailbox, raw, thread_id))
        return {"id": f"g{len(self.sent)}", "threadId": thread_id or "new-thread"}

    def list_message_ids(self, mailbox: str, query: str):
        assert "in:sent" in query
        return list(self.listed)

    def get_message(self, mailbox: str, message_id: str) -> dict:
        return self.listed[message_id]


def _decoded(raw: str) -> email.message.EmailMessage:
    return email.message_from_bytes(base64.urlsafe_b64decode(raw), policy=policy.default)


def test_gmail_reply_keeps_thread_headers_diacritics_and_the_key(account, session, inbound) -> None:
    api = RecordingGmail()
    adapter = GmailAdapter(api)
    _reply(session, account, adapter, inbound)
    [(mailbox, raw, thread_id)] = api.sent
    assert (mailbox, thread_id) == (MAILBOX, inbound.external_thread_id)
    message = _decoded(raw)
    assert message["To"] == CUSTOMER
    assert message["Subject"] == f"Re: {inbound.subject}"
    assert message["In-Reply-To"] == "<cust-1@tenant-co.example>"
    assert message["References"] == "<older@tenant-co.example> <cust-1@tenant-co.example>"
    assert message["X-Parking-Send-Key"] == "reply:draft-1"
    assert message["X-Parking-Platform"] is None  # A reply is not a notice.
    # SMTP line endings on the wire; the text and its accents are intact.
    plain = message.get_body(preferencelist=("plain",))
    # "Kính gửi Quý khách," becomes the member and company; the rest is as written.
    sent = BODY.replace("Kính gửi Quý khách,", "Kính gửi Customer - Tenant Co,")
    assert plain.get_content().splitlines() == sent.splitlines()


def test_gmail_new_message_is_marked_as_our_notice(account, session) -> None:
    api = RecordingGmail()
    outbound.send_new(
        session,
        account,
        GmailAdapter(api),
        to=["a@bebee.example", "b@bebee.example"],
        subject="Thông báo",
        body="Nội dung",
        idempotency_key="notice:1",
        actor="system",
    )
    message = _decoded(api.sent[0][1])
    assert message["X-Parking-Platform"] == "notice"
    assert message["To"] == "a@bebee.example, b@bebee.example"


def test_gmail_finds_a_sent_message_by_its_key(account) -> None:
    api = RecordingGmail()
    api.listed["s1"] = gmail_message("s1", sender=MAILBOX, headers={"X-Parking-Send-Key": "other"})
    api.listed["s2"] = gmail_message(
        "s2", sender=MAILBOX, headers={"X-Parking-Send-Key": "reply:draft-1"}
    )
    adapter = GmailAdapter(api)
    found = adapter.find_sent(account, "reply:draft-1", since=T0 - timedelta(days=1))
    assert found is not None and found.external_message_id == "s2"
    assert adapter.find_sent(account, "missing", since=T0 - timedelta(days=1)) is None


def test_reply_subject_is_not_stacked() -> None:
    assert reply_subject("Đăng ký") == "Re: Đăng ký"
    assert reply_subject("Re: Đăng ký") == "Re: Đăng ký"
    assert reply_subject(None) == "Re:"


def test_losing_the_race_for_a_new_key_never_sends(
    account, session, mailbox, inbound, monkeypatch
) -> None:
    # Another call inserted the key and is sending; this call missed it on its first look.
    _reply(session, account, mailbox, inbound, key="reply:race")
    row = _row(session, "reply:race")
    row.status = "sending"
    session.commit()
    mailbox.sent.clear()
    real_locked, looks = outbound._locked, []

    def first_look_misses(*args):
        looks.append(args)
        return None if len(looks) == 1 else real_locked(*args)

    monkeypatch.setattr(outbound, "_locked", first_look_misses)
    result = _reply(session, account, mailbox, inbound, key="reply:race")
    assert result.status == "sending"
    assert mailbox.sent == []
