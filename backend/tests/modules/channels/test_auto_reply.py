"""DC-41: the AI's reply goes to the customer without staff; approving stays with staff."""

from datetime import UTC, datetime, timedelta

import pytest

from deeco.core.config import Settings
from deeco.modules.channels import auto_reply, events, service, statuses, templates
from deeco.modules.channels.adapters import SendError
from deeco.modules.channels.adapters.fake import FakeMailbox
from deeco.modules.channels.models import ReplyDraft

DRAFT = "Kính gửi Quý khách,\n\nBãi xe đã nhận yêu cầu.\n\nTrân trọng"


@pytest.fixture
def mailbox() -> FakeMailbox:
    return FakeMailbox()


def _draft(
    session,
    account,
    request_id,
    message_id,
    *,
    instruction="acknowledge",
    trigger="auto",
    language="vi",
):
    draft = ReplyDraft(
        tenant_id=account.tenant_id,
        request_id=request_id,
        message_id=message_id,
        language=language,
        trigger=trigger,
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
    return draft.id


def _request_with_draft(session, account, make_message, **fields):
    result = service.ingest(session, account, make_message(external_ref="cust-1@tenant-co.example"))
    service.set_request_status(
        session, account.tenant_id, result.request_id, statuses.AI_DRAFT_READY, "system"
    )
    session.commit()
    draft_id = _draft(session, account, result.request_id, result.message_id, **fields)
    return result.request_id, draft_id


def _send(session, account, mailbox, request_id, draft_id):
    return auto_reply.send_draft(
        session, account.tenant_id, request_id, draft_id, lambda acct: mailbox
    )


def test_acknowledgement_is_sent_and_the_request_stays_with_staff(
    account, session, make_message, mailbox
) -> None:
    request_id, draft_id = _request_with_draft(session, account, make_message)
    assert _send(session, account, mailbox, request_id, draft_id) == "sent"
    assert len(mailbox.sent) == 1
    read = service.get_request(session, account.tenant_id, request_id)
    # Staff still approve the allocation, so the request stays in their queue.
    assert read.status == statuses.NEEDS_REVIEW
    assert [d.status for d in read.drafts if d.id == draft_id] == ["sent"]
    out = [m for m in read.messages if m.direction == "out"]
    assert [m.sent_by for m in out] == ["system"]


def test_question_for_details_is_sent_and_waits_for_the_customer(
    account, session, make_message, mailbox
) -> None:
    request_id, draft_id = _request_with_draft(
        session, account, make_message, instruction="ask_missing_details"
    )
    assert _send(session, account, mailbox, request_id, draft_id) == "sent"
    read = service.get_request(session, account.tenant_id, request_id)
    assert read.status == statuses.NEEDS_INFO


def test_sending_twice_sends_one_email(account, session, make_message, mailbox) -> None:
    request_id, draft_id = _request_with_draft(session, account, make_message)
    _send(session, account, mailbox, request_id, draft_id)
    assert _send(session, account, mailbox, request_id, draft_id) is None
    assert len(mailbox.sent) == 1


def test_a_draft_staff_asked_for_is_not_sent(account, session, make_message, mailbox) -> None:
    request_id, draft_id = _request_with_draft(session, account, make_message, trigger="staff")
    assert _send(session, account, mailbox, request_id, draft_id) is None
    assert mailbox.sent == []


def test_an_email_already_answered_gets_no_second_automatic_reply(
    account, session, make_message, mailbox
) -> None:
    request_id, first = _request_with_draft(session, account, make_message)
    _send(session, account, mailbox, request_id, first)
    # Drafted again for the same email (for example "Ask the AI again"): staff decide.
    service.set_request_status(
        session, account.tenant_id, request_id, statuses.AI_DRAFT_READY, "system"
    )
    session.commit()
    message_id = service.get_request(session, account.tenant_id, request_id).messages[0].id
    second = _draft(session, account, request_id, message_id)
    assert _send(session, account, mailbox, request_id, second) is None
    assert len(mailbox.sent) == 1


def test_failed_send_leaves_the_draft_for_staff_and_is_retried(
    account, session, make_message, mailbox, engine
) -> None:
    request_id, draft_id = _request_with_draft(session, account, make_message)
    mailbox.fail_next = SendError("invalid_recipient")
    assert _send(session, account, mailbox, request_id, draft_id) == "failed"
    read = service.get_request(session, account.tenant_id, request_id)
    assert read.status == statuses.AI_DRAFT_READY
    assert [d.status for d in read.drafts if d.id == draft_id] == ["current"]

    assert auto_reply.run_once(engine, lambda acct: mailbox) == 1
    assert len(mailbox.sent) == 1
    session.expire_all()  # the retry ran in its own session
    assert service.get_request(session, account.tenant_id, request_id).status == (
        statuses.NEEDS_REVIEW
    )
    # Nothing left to retry.
    assert auto_reply.run_once(engine, lambda acct: mailbox) == 0


def test_old_failed_drafts_are_not_retried(account, session, make_message, mailbox, engine) -> None:
    request_id, draft_id = _request_with_draft(session, account, make_message)
    mailbox.fail_next = SendError("invalid_recipient")
    _send(session, account, mailbox, request_id, draft_id)
    later = datetime.now(UTC) + auto_reply.RETRY_WITHIN + timedelta(hours=1)
    assert auto_reply.run_once(engine, lambda acct: mailbox, now=later) == 0
    assert mailbox.sent == []


def test_draft_written_event_sends_the_reply(
    account, session, make_message, mailbox, engine
) -> None:
    request_id, draft_id = _request_with_draft(session, account, make_message)
    unsubscribe = auto_reply.register(engine, lambda acct: mailbox, Settings())
    try:
        events.publish(events.DraftWritten(account.tenant_id, request_id, draft_id))
    finally:
        unsubscribe()
    assert len(mailbox.sent) == 1


def test_switched_off_nothing_is_sent(account, session, make_message, mailbox, engine) -> None:
    request_id, draft_id = _request_with_draft(session, account, make_message)
    unsubscribe = auto_reply.register(
        engine, lambda acct: mailbox, Settings(auto_send_ai_replies=False)
    )
    try:
        events.publish(events.DraftWritten(account.tenant_id, request_id, draft_id))
    finally:
        unsubscribe()
    assert mailbox.sent == []


@pytest.mark.parametrize("language", ["vi", "en"])
def test_the_reply_says_the_ai_wrote_and_sent_it(
    account, session, make_message, mailbox, language
) -> None:
    request_id, draft_id = _request_with_draft(session, account, make_message, language=language)
    _send(session, account, mailbox, request_id, draft_id)
    read = service.get_request(session, account.tenant_id, request_id)
    sent = [m.body_text for m in read.messages if m.direction == "out"]
    # The thread keeps the email as sent (the greeting has the sender's name).
    assert sent == [email.body for _, _, email, _ in mailbox.sent]
    assert sent[0].endswith(f"{DRAFT.split(',', 1)[1]}\n\n*{templates.AI_NOTICE[language]}*")


def test_the_notice_is_english_for_other_languages() -> None:
    expected = f"Hello\n\n*{templates.AI_NOTICE['en']}*"
    assert templates.with_ai_notice("Hello\n", "fr") == expected
