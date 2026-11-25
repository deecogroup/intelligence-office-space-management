"""US-18 (#59): a request with no staff action for the set time gets a reminder email to
staff, the reminder repeats once, and then the request is flagged Overdue on the queue."""

import uuid
from datetime import UTC, datetime, time, timedelta

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from deeco.core.tenancy import set_tenant
from deeco.modules.channels import labelling, reminders, replying, service, statuses
from deeco.modules.channels.adapters import SendError
from deeco.modules.channels.adapters.fake import FakeMailbox
from deeco.modules.channels.models import Request
from deeco.modules.channels.schemas import ChannelMessage

from .conftest import CUSTOMER, MAILBOX, T0

NO_QUIET = reminders.QuietHours(start=time(0, 0), end=time(0, 0))
FIRST = timedelta(minutes=reminders.DEFAULT_FIRST_AFTER_MINUTES)
REPEAT = timedelta(minutes=reminders.DEFAULT_REPEAT_AFTER_MINUTES)


def _remind(session, account, mailbox, now, **kwargs):
    kwargs.setdefault("quiet", NO_QUIET)
    return reminders.remind_tenant(session, account, mailbox, now=now, **kwargs)


def _request(session, account, request_id) -> Request:
    session.expire_all()
    return session.scalar(
        select(Request).where(Request.tenant_id == account.tenant_id, Request.id == request_id)
    )


def _new(session, account, make_message, **fields):
    result = service.ingest(session, account, make_message(**fields))
    session.commit()
    since = _request(session, account, result.request_id).waiting_on_staff_since
    return result.request_id, reminders._utc(since)


# The reminder and the repeat


def test_untouched_request_gets_one_reminder(account, session, make_message) -> None:
    mailbox = FakeMailbox()
    request_id, since = _new(session, account, make_message)
    assert _remind(session, account, mailbox, since + FIRST - timedelta(minutes=1)) == []

    [sent] = _remind(session, account, mailbox, since + FIRST, app_base_url="https://app.example")
    assert (sent.request_id, sent.number, sent.overdue) == (request_id, 1, False)
    [(_, kind, email, _)] = mailbox.sent
    assert kind == "new" and email.to == [MAILBOX]
    number = _request(session, account, request_id).request_number
    assert f"#{number}" in email.subject
    assert f"https://app.example/requests?request={request_id}" in email.body
    # Staff email: no customer address or text.
    assert CUSTOMER not in email.body and "đăng ký" not in email.body.lower()

    # The job runs again: no second email for the same reminder.
    assert _remind(session, account, mailbox, since + FIRST + timedelta(minutes=5)) == []
    assert len(mailbox.sent) == 1
    assert _request(session, account, request_id).reminder_count == 1


def test_second_reminder_flags_the_request_overdue(account, session, make_message) -> None:
    mailbox = FakeMailbox()
    request_id, since = _new(session, account, make_message)
    _remind(session, account, mailbox, since + FIRST)
    assert _remind(session, account, mailbox, since + FIRST + REPEAT - timedelta(minutes=1)) == []

    [sent] = _remind(session, account, mailbox, since + FIRST + REPEAT)
    assert (sent.number, sent.overdue) == (2, True)
    assert "Overdue" in mailbox.sent[-1][2].subject
    # Never a third.
    assert _remind(session, account, mailbox, since + FIRST + 5 * REPEAT) == []
    assert len(mailbox.sent) == 2

    read = service.get_request(session, account.tenant_id, request_id)
    assert (read.overdue, read.reminder_count) == (True, 2)
    [row] = service.list_requests(session, account.tenant_id, overdue=True)
    assert row.id == request_id and row.overdue
    assert service.list_requests(session, account.tenant_id, overdue=False) == []
    counts = service.count_requests(session, account.tenant_id)
    assert [(c.overdue, c.count) for c in counts] == [(True, 1)]


# What resets the clock, and what does not


def test_staff_reply_means_no_reminder(account, session, make_message) -> None:
    mailbox = FakeMailbox()
    request_id, since = _new(session, account, make_message)
    replying.send_staff_reply(
        session,
        account.tenant_id,
        request_id,
        body="We are on it.",
        outcome="waiting_for_reply",
        idempotency_key="reply-key-1",
        actor="staff-bao",
        adapter_for=lambda acct: mailbox,
    )
    assert _request(session, account, request_id).waiting_on_staff_since is None
    assert _remind(session, account, mailbox, since + FIRST + REPEAT) == []
    assert [kind for _, kind, _, _ in mailbox.sent] == ["reply"]


def test_staff_action_clears_overdue_and_restarts_the_clock(account, session, make_message) -> None:
    mailbox = FakeMailbox()
    request_id, since = _new(session, account, make_message)
    _remind(session, account, mailbox, since + FIRST)
    _remind(session, account, mailbox, since + FIRST + REPEAT)
    assert service.get_request(session, account.tenant_id, request_id).overdue

    labelling.relabel_request(
        session,
        account.tenant_id,
        request_id,
        to_type="other",
        reason="Not about parking",
        actor="staff-bao",
        settings=_mock_settings(),
    )
    request = _request(session, account, request_id)
    assert (request.reminder_count, request.last_reminder_at) == (0, None)
    assert not service.get_request(session, account.tenant_id, request_id).overdue
    restarted = reminders._utc(request.waiting_on_staff_since)
    assert restarted > since + FIRST
    assert _remind(session, account, mailbox, restarted + FIRST - timedelta(minutes=1)) == []
    assert len(_remind(session, account, mailbox, restarted + FIRST)) == 1


def test_customer_follow_up_does_not_reset_the_clock(account, session, make_message) -> None:
    mailbox = FakeMailbox()
    request_id, since = _new(session, account, make_message, external_thread_id="t-stale")
    service.ingest(
        session,
        account,
        make_message(
            external_thread_id="t-stale",
            is_reply=True,
            subject="Re: Đăng ký",
            received_at=T0 + timedelta(hours=3),
        ),
    )
    session.commit()
    assert reminders._utc(_request(session, account, request_id).waiting_on_staff_since) == since
    assert len(_remind(session, account, mailbox, since + FIRST)) == 1


def test_needs_info_waits_on_the_customer(account, session, make_message) -> None:
    mailbox = FakeMailbox()
    request_id, since = _new(session, account, make_message)
    service.set_request_status(
        session, account.tenant_id, request_id, statuses.NEEDS_INFO, "staff-bao"
    )
    session.commit()
    assert _remind(session, account, mailbox, since + FIRST + REPEAT) == []
    assert mailbox.sent == []

    # The customer replies: the request is back with staff and the clock starts again.
    service.set_request_status(
        session, account.tenant_id, request_id, statuses.NEEDS_REVIEW, "system"
    )
    session.commit()
    back = reminders._utc(_request(session, account, request_id).waiting_on_staff_since)
    assert _remind(session, account, mailbox, back + FIRST - timedelta(minutes=1)) == []
    assert len(_remind(session, account, mailbox, back + FIRST)) == 1


def test_stalled_request_counts_as_waiting_on_staff(account, session, make_message) -> None:
    mailbox = FakeMailbox()
    request_id, since = _new(session, account, make_message, sender_external_id="who@x.example")
    assert _request(session, account, request_id).status == statuses.UNKNOWN_SENDER
    assert len(_remind(session, account, mailbox, since + FIRST)) == 1


def test_closed_and_handled_manually_are_never_reminded(account, session, make_message) -> None:
    mailbox = FakeMailbox()
    handled, since = _new(session, account, make_message)
    closed, _ = _new(session, account, make_message)
    replying.handle_manually(
        session, account.tenant_id, handled, note="Phoned them.", actor="staff-bao"
    )
    service.set_request_status(session, account.tenant_id, closed, statuses.CLOSED, "staff-bao")
    session.commit()
    assert _remind(session, account, mailbox, since + 10 * FIRST) == []


# Settings, quiet hours and failures


def test_times_are_set_per_request_type(account, session, make_message) -> None:
    mailbox = FakeMailbox()
    reminders.set_setting(
        session,
        account.tenant_id,
        "default",
        first_after_minutes=60,
        repeat_after_minutes=30,
        actor="staff-bao",
    )
    reminders.set_setting(
        session,
        account.tenant_id,
        "fee_dispute",
        first_after_minutes=15,
        repeat_after_minutes=15,
        actor="staff-bao",
    )
    plain, since = _new(session, account, make_message)
    dispute, _ = _new(session, account, make_message)
    session.get(Request, dispute).type = "fee_dispute"
    session.get(Request, dispute).waiting_on_staff_since = since
    session.commit()

    assert [
        s.request_id for s in _remind(session, account, mailbox, since + timedelta(minutes=15))
    ] == [dispute]
    assert [
        s.request_id for s in _remind(session, account, mailbox, since + timedelta(hours=1))
    ] == [
        plain,
        dispute,
    ]

    settings = {s.request_type: s for s in reminders.list_settings(session, account.tenant_id)}
    assert (settings["default"].first_after_minutes, settings["default"].inherited) == (60, False)
    assert (settings["new_space"].first_after_minutes, settings["new_space"].inherited) == (
        60,
        True,
    )
    reminders.set_setting(
        session,
        account.tenant_id,
        "fee_dispute",
        first_after_minutes=None,
        repeat_after_minutes=None,
        actor="staff-bao",
    )
    settings = {s.request_type: s for s in reminders.list_settings(session, account.tenant_id)}
    assert settings["fee_dispute"].inherited


def test_no_reminders_in_the_quiet_period(account, session, make_message) -> None:
    mailbox = FakeMailbox()
    _, since = _new(session, account, make_message)
    quiet = reminders.QuietHours(start=time(20, 0), end=time(7, 0), utc_offset_hours=7)
    night = datetime(2026, 11, 23, 16, 0, tzinfo=UTC)  # 23:00 in Vietnam
    morning = datetime(2026, 11, 24, 0, 0, tzinfo=UTC)  # 07:00 in Vietnam
    assert night > since + FIRST
    assert _remind(session, account, mailbox, night, quiet=quiet) == []
    assert len(_remind(session, account, mailbox, morning, quiet=quiet)) == 1


def test_failed_send_is_retried_and_sends_once(account, session, make_message) -> None:
    mailbox = FakeMailbox()
    request_id, since = _new(session, account, make_message)
    mailbox.fail_next = SendError("refused")
    assert _remind(session, account, mailbox, since + FIRST) == []
    assert _request(session, account, request_id).reminder_count == 0
    assert len(_remind(session, account, mailbox, since + FIRST + timedelta(minutes=5))) == 1
    assert len(mailbox.sent) == 1


def test_run_once_reminds_each_tenant_with_a_mailbox(engine, account, session, make_message):
    mailbox = FakeMailbox()
    _, since = _new(session, account, make_message)
    sent = reminders.run_once(
        engine, lambda acct: mailbox, quiet=NO_QUIET, app_base_url=None, now=since + FIRST
    )
    assert len(sent) == 1
    assert (
        reminders.run_once(
            engine, lambda acct: None, quiet=NO_QUIET, app_base_url=None, now=since + FIRST + REPEAT
        )
        == []
    )


def test_reminder_settings_and_overdue_filter_through_the_api(client: TestClient) -> None:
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
        service.ingest(
            session,
            account,
            ChannelMessage(
                channel="email",
                external_message_id="api-stale-1",
                external_thread_id="api-stale-thread-1",
                direction="in",
                sender_external_id=CUSTOMER,
                received_at=T0,
                subject="Parking",
                body_text="Xin chào",
            ),
        )
        session.commit()

    listed = client.get("/api/v1/requests/reminder-settings", headers=headers)
    assert listed.status_code == 200, listed.text
    assert listed.json()[0] == {
        "request_type": "default",
        "first_after_minutes": reminders.DEFAULT_FIRST_AFTER_MINUTES,
        "repeat_after_minutes": reminders.DEFAULT_REPEAT_AFTER_MINUTES,
        "inherited": True,
    }
    put = client.put(
        "/api/v1/requests/reminder-settings/new_space",
        json={"first_after_minutes": 120, "repeat_after_minutes": 60},
        headers=headers,
    )
    assert put.status_code == 200, put.text
    new_space = next(s for s in put.json() if s["request_type"] == "new_space")
    assert (new_space["first_after_minutes"], new_space["inherited"]) == (120, False)
    half = client.put(
        "/api/v1/requests/reminder-settings/new_space",
        json={"first_after_minutes": 120},
        headers=headers,
    )
    assert half.status_code == 422
    unknown = client.put(
        "/api/v1/requests/reminder-settings/nonsense",
        json={"first_after_minutes": 1, "repeat_after_minutes": 1},
        headers=headers,
    )
    assert unknown.status_code == 422

    rows = client.get("/api/v1/requests", params={"overdue": "false"}, headers=headers).json()
    assert [(r["overdue"], r["reminder_count"]) for r in rows] == [(False, 0)]
    assert client.get("/api/v1/requests", params={"overdue": "true"}, headers=headers).json() == []


def _mock_settings():
    from deeco.core.config import Settings

    return Settings(_env_file=None, mock_llm=True)
