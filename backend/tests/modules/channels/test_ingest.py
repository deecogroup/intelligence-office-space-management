"""US-01 (#42): every email to the parking mailbox becomes exactly one request."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from deeco.modules.channels import events, service, statuses
from deeco.modules.channels.adapters.fake import FakeMailbox
from deeco.modules.channels.models import InboundIgnored, Request, RequestMessage
from deeco.modules.channels.poller import PollSettings, poll_account

MAILBOX = "parking@bebee.example"
T0 = datetime(2026, 11, 23, 8, 0, tzinfo=UTC)


def count(session: Session, model) -> int:
    session.rollback()
    return session.scalar(select(func.count()).select_from(model))


@pytest.fixture
def mailbox() -> FakeMailbox:
    return FakeMailbox()


@pytest.fixture
def settings() -> PollSettings:
    return PollSettings(start_at=T0)


# Each new email creates exactly one request, even if the mailbox is read twice.


def test_same_email_from_two_polls_creates_one_request(
    engine, account, session, mailbox, settings, make_message
) -> None:
    mailbox.deliver(MAILBOX, make_message())
    first = poll_account(engine, mailbox, account, settings)
    second = poll_account(engine, mailbox, account, settings)
    assert (first.created, second.created, second.duplicate) == (1, 0, 1)
    assert count(session, Request) == 1
    assert count(session, RequestMessage) == 1


def test_ingesting_the_same_message_twice_is_a_no_op(account, session, make_message) -> None:
    message = make_message()
    assert service.ingest(session, account, message).outcome == "created"
    assert service.ingest(session, account, message).outcome == "duplicate"
    assert count(session, Request) == 1


def test_crash_before_cursor_is_saved_creates_no_duplicate(
    engine, account, session, mailbox, settings, make_message
) -> None:
    message = make_message()
    mailbox.deliver(MAILBOX, message)
    # The worker stored the request, then died before saving the cursor.
    service.ingest(session, account, message)
    assert service.get_poll_cursor(session, account) is None
    summary = poll_account(engine, mailbox, account, settings)
    assert (summary.created, summary.duplicate) == (0, 1)
    assert count(session, Request) == 1


def test_message_inside_the_overlap_window_is_read_once(
    engine, account, session, mailbox, settings, make_message
) -> None:
    mailbox.deliver(MAILBOX, make_message(received_at=T0 + timedelta(minutes=30)))
    poll_account(engine, mailbox, account, settings)
    cursor = service.get_poll_cursor(session, account)
    assert cursor == T0 + timedelta(minutes=30)
    # Arrived late in the provider's index, with a receive time before the cursor.
    mailbox.deliver(MAILBOX, make_message(received_at=cursor - timedelta(minutes=5)))
    summary = poll_account(engine, mailbox, account, settings)
    assert (summary.created, summary.duplicate) == (1, 1)
    poll_account(engine, mailbox, account, settings)
    assert count(session, Request) == 2


def test_mail_before_go_live_is_never_read(
    engine, account, session, mailbox, settings, make_message
) -> None:
    mailbox.deliver(MAILBOX, make_message(received_at=T0 - timedelta(days=2)))
    poll_account(engine, mailbox, account, settings)
    assert count(session, Request) == 0


def test_batches_continue_until_the_mailbox_is_empty(
    engine, account, session, mailbox, make_message
) -> None:
    for _ in range(7):
        mailbox.deliver(MAILBOX, make_message())
    summary = poll_account(engine, mailbox, account, PollSettings(start_at=T0, batch_size=3))
    assert summary.created == 7
    assert mailbox.poll_calls == 3


def test_requests_are_numbered_per_tenant(account, session, make_message) -> None:
    for _ in range(3):
        service.ingest(session, account, make_message())
    numbers = session.scalars(select(Request.request_number).order_by(Request.request_number))
    assert list(numbers) == [1, 2, 3]


def test_email_with_several_topics_creates_one_request(account, session, make_message) -> None:
    body = "Hủy chỗ xe 51A-123.45 và đăng ký chỗ mới cho xe máy."
    service.ingest(session, account, make_message(body_text=body))
    assert count(session, Request) == 1


# A reply in the same email thread is added to the existing request, not a new one.


def test_reply_in_thread_joins_the_request(account, session, published, make_message) -> None:
    first = service.ingest(session, account, make_message(external_thread_id="t-1"))
    reply = service.ingest(
        session, account, make_message(external_thread_id="t-1", is_reply=True, subject="Re: Xe")
    )
    assert reply.outcome == "added"
    assert reply.request_id == first.request_id
    assert count(session, Request) == 1
    assert count(session, RequestMessage) == 2
    added = published[-1]
    assert isinstance(added, events.RequestMessageAdded)
    assert (added.direction, added.reopened) == ("in", False)


def test_same_thread_without_reply_markers_is_a_new_request(account, session, make_message) -> None:
    service.ingest(session, account, make_message(external_thread_id="t-1"))
    result = service.ingest(session, account, make_message(external_thread_id="t-1"))
    assert result.outcome == "created"
    assert count(session, Request) == 2


def test_reply_after_request_is_closed_reopens_it(
    account, session, published, make_message
) -> None:
    created = service.ingest(session, account, make_message(external_thread_id="t-1"))
    service.set_request_status(
        session, account.tenant_id, created.request_id, statuses.CLOSED, "staff"
    )
    session.commit()
    result = service.ingest(session, account, make_message(external_thread_id="t-1", is_reply=True))
    assert result.reopened
    request = service.get_request(session, account.tenant_id, created.request_id)
    assert request.status == statuses.NEEDS_REVIEW
    assert request.closed_at is None
    assert [h.to_status for h in request.history] == ["new", "closed", "needs_review"]
    assert request.history[-1].reason == statuses.REASON_CUSTOMER_REPLIED
    event = published[-1]
    assert (event.reopened, event.from_status, event.status) == (True, "closed", "needs_review")


def test_reply_joins_the_request_holding_the_message_it_answers(
    account, session, make_message
) -> None:
    """One thread, two requests: a reply to the older email goes to the older request."""
    older = service.ingest(
        session, account, make_message(external_thread_id="t-1", external_ref="a@m")
    )
    newer = service.ingest(
        session, account, make_message(external_thread_id="t-1", external_ref="b@m")
    )
    assert older.request_id != newer.request_id
    reply = service.ingest(
        session,
        account,
        make_message(external_thread_id="t-1", is_reply=True, reply_to_refs=["a@m"]),
    )
    assert reply.request_id == older.request_id


def test_reply_matches_an_earlier_reference_when_in_reply_to_is_unknown(
    account, session, make_message
) -> None:
    older = service.ingest(
        session, account, make_message(external_thread_id="t-1", external_ref="a@m")
    )
    service.ingest(session, account, make_message(external_thread_id="t-1", external_ref="b@m"))
    reply = service.ingest(
        session,
        account,
        make_message(
            external_thread_id="t-1", is_reply=True, reply_to_refs=["not-stored@m", "a@m"]
        ),
    )
    assert reply.request_id == older.request_id


def test_reply_without_a_known_reference_joins_the_latest_request_in_the_thread(
    account, session, make_message
) -> None:
    service.ingest(session, account, make_message(external_thread_id="t-1", external_ref="a@m"))
    newer = service.ingest(
        session, account, make_message(external_thread_id="t-1", external_ref="b@m")
    )
    reply = service.ingest(
        session, account, make_message(external_thread_id="t-1", is_reply=True, subject="Re: Xe")
    )
    assert reply.request_id == newer.request_id


@pytest.mark.parametrize("waiting", [statuses.NEEDS_INFO, statuses.WAITING_FOR_REPLY])
def test_customer_reply_on_a_waiting_request_goes_back_to_staff(
    account, session, make_message, waiting
) -> None:
    created = service.ingest(session, account, make_message(external_thread_id="t-1"))
    service.set_request_status(session, account.tenant_id, created.request_id, waiting, "staff")
    session.commit()
    service.ingest(session, account, make_message(external_thread_id="t-1", is_reply=True))
    request = service.get_request(session, account.tenant_id, created.request_id)
    assert request.status == statuses.NEEDS_REVIEW


# Mail sent by BeBee's own mailbox is stored in the thread but never creates a request.


def test_staff_reply_from_the_mailbox_is_stored_in_the_thread(
    account, session, make_message
) -> None:
    created = service.ingest(session, account, make_message(external_thread_id="t-1"))
    result = service.ingest(
        session,
        account,
        make_message(
            external_thread_id="t-1", direction="out", sender_external_id=MAILBOX, is_reply=True
        ),
    )
    assert (result.outcome, result.request_id) == ("added", created.request_id)
    request = service.get_request(session, account.tenant_id, created.request_id)
    assert [m.direction for m in request.messages] == ["in", "out"]
    assert request.status == statuses.NEW
    assert count(session, Request) == 1


def test_own_mail_outside_a_request_thread_creates_no_request(
    account, session, make_message
) -> None:
    result = service.ingest(
        session, account, make_message(direction="out", sender_external_id=MAILBOX)
    )
    assert result.outcome == "ignored"
    assert count(session, Request) == 0


# Automatic replies (out of office, delivery failures) are ignored.


@pytest.mark.parametrize("reason", ["auto_submitted", "bounce_sender", "auto_subject"])
def test_automatic_reply_creates_no_request_and_is_recorded_once(
    account, session, make_message, reason
) -> None:
    message = make_message(ignored_reason=reason)
    assert service.ingest(session, account, message).outcome == "ignored"
    assert service.ingest(session, account, message).outcome == "duplicate"
    assert count(session, Request) == 0
    assert count(session, InboundIgnored) == 1
    assert session.scalar(select(InboundIgnored.reason)) == reason


# Emails with only attachments or an empty body are still created, shown as "No text".


def test_email_without_text_is_created_as_no_text(account, session, make_message) -> None:
    result = service.ingest(session, account, make_message(body_text="  \n "))
    request = service.get_request(session, account.tenant_id, result.request_id)
    assert request.status == statuses.NO_TEXT
    assert request.status_reason == statuses.REASON_EMPTY_BODY
    assert not request.messages[0].has_text


# Raise the request-created event for staff notification (US-16).


def test_request_created_event_is_published_after_commit(
    engine, account, session, published, make_message
) -> None:
    seen_in_db = []

    def handler(event: events.RequestCreated) -> None:
        with Session(engine) as other:
            from deeco.core.tenancy import set_tenant

            set_tenant(other, event.tenant_id)
            seen_in_db.append(other.get(Request, event.request_id) is not None)

    events.subscribe(events.RequestCreated, handler)
    try:
        result = service.ingest(session, account, make_message())
    finally:
        events.unsubscribe(events.RequestCreated, handler)
    created = [e for e in published if isinstance(e, events.RequestCreated)]
    assert [e.request_id for e in created] == [result.request_id]
    assert created[0].status == statuses.NEW
    assert seen_in_db == [True]


def test_failing_event_handler_does_not_undo_the_request(account, session, make_message) -> None:
    def broken(event) -> None:
        raise RuntimeError("notifier down")

    events.subscribe(events.RequestCreated, broken)
    try:
        assert service.ingest(session, account, make_message()).outcome == "created"
    finally:
        events.unsubscribe(events.RequestCreated, broken)
    assert count(session, Request) == 1


def test_poll_error_is_recorded_without_message_text(account, session) -> None:
    assert service.record_poll_error(session, account, "TimeoutError") == 1
    assert service.record_poll_error(session, account, "TimeoutError") == 2
