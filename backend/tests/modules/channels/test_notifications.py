"""US-16 (#57): staff emails when a request needs staff.

An ordinary new request and a customer's follow-up send none (DC-57).

Labelling runs with a fixed AI answer and the staff emails go to a fake mailbox, wired as
in the worker. The waitlist notice (US-08) and the stale reminders (US-18) have their own
tests; here they are checked only for using the recipient list.
"""

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import anthropic
import httpx2
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from deeco.core.config import Settings
from deeco.core.tenancy import set_tenant
from deeco.modules.channels import labelling, notifications, outbound, reminders, service, waitlist
from deeco.modules.channels.adapters import SendError
from deeco.modules.channels.adapters.fake import FakeMailbox
from deeco.modules.channels.mock_llm import FixedTransport
from deeco.modules.channels.models import OutboundMessage, StaffNotification
from deeco.modules.channels.schemas import ChannelMessage, StaffRecipientInput

from .conftest import CUSTOMER, MAILBOX, T0
from .test_availability import analysed

SETTINGS = Settings(
    _env_file=None, anthropic_api_key="test-key", app_base_url="https://staff.example"
)
CAR_EMAIL = "Please register a car space for 51A-123.45 (Toyota Vios) from 15/12/2026."
TIMEOUT = anthropic.APITimeoutError(
    request=httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
)


@pytest.fixture
def mailbox() -> FakeMailbox:
    return FakeMailbox()


@pytest.fixture
def wired(engine: Engine, mailbox: FakeMailbox) -> Iterator[FixedTransport]:
    """Labelling and the staff emails, as in the worker."""
    transport = FixedTransport()
    stops = [
        labelling.register(engine, SETTINGS, transport=transport),
        notifications.register(engine, lambda account: mailbox, SETTINGS),
    ]
    yield transport
    for stop in stops:
        stop()


_n = iter(range(1, 10_000))


def email(
    body: str = CAR_EMAIL, *, sender: str = CUSTOMER, thread: str | None = None
) -> ChannelMessage:
    n = next(_n)
    return ChannelMessage(
        channel="email",
        external_message_id=f"sn-{n}",
        external_thread_id=thread or f"sn-thread-{n}",
        direction="in",
        sender_external_id=sender,
        received_at=T0 + timedelta(minutes=n),
        subject="Parking",
        body_text=body,
        is_reply=thread is not None,
    )


def ingest(session: Session, account, message: ChannelMessage) -> uuid.UUID:
    request_id = service.ingest(session, account, message).request_id
    assert request_id is not None
    return request_id


def staff_emails(mailbox: FakeMailbox) -> list:
    return [message for _, kind, message, _ in mailbox.sent if kind == "new"]


def set_list(session: Session, tenant_id: uuid.UUID, *emails: str, inactive=()) -> None:
    items = [StaffRecipientInput(email=e) for e in emails]
    items += [StaffRecipientInput(email=e, active=False) for e in inactive]
    notifications.set_recipients(session, tenant_id, items, actor="staff-1")


def rows(session: Session, tenant_id: uuid.UUID) -> list[StaffNotification]:
    session.expire_all()
    return list(
        session.scalars(
            select(StaffNotification)
            .where(StaffNotification.tenant_id == tenant_id)
            .order_by(StaffNotification.created_at)
        )
    )


# New request


def test_an_ordinary_new_request_sends_no_staff_email(
    session: Session, account, wired, mailbox
) -> None:
    wired.items.append(analysed())
    request_id = ingest(session, account, email())
    assert service.get_request(session, account.tenant_id, request_id).type == "new_space"
    assert staff_emails(mailbox) == []
    assert rows(session, account.tenant_id) == []


def test_the_email_has_number_type_company_summary_and_link(
    session: Session, account, wired
) -> None:
    wired.items.append(
        analysed(
            language="vi",
            summary="Đăng ký chỗ ô tô từ 15/12.",
            summary_en="Car space from 15 December.",
        )
    )
    request_id = ingest(session, account, email())
    request = notifications._request(session, account.tenant_id, request_id)
    _, body = notifications.new_request_email(session, request, "https://staff.example")
    assert "Type: New space" in body
    assert "Company: Tenant Co" in body
    # The summary stays in the customer's language, with the English line.
    assert "Summary: Đăng ký chỗ ô tô từ 15/12." in body
    assert "In English: Car space from 15 December." in body
    assert f"https://staff.example/requests?request={request_id}" in body
    # Never the sender's address (PDPL).
    assert CUSTOMER not in body


def test_an_english_summary_is_not_repeated(session: Session, account, wired) -> None:
    wired.items.append(analysed(summary="Car space.", summary_en="Car space."))
    request_id = ingest(session, account, email())
    request = notifications._request(session, account.tenant_id, request_id)
    _, body = notifications.new_request_email(session, request, None)
    assert "Summary: Car space." in body
    assert "In English" not in body


def test_when_labelling_fails_the_email_says_not_labelled(
    session: Session, account, wired, mailbox, monkeypatch
) -> None:
    monkeypatch.setattr("deeco.modules.channels.llm.time.sleep", lambda s: None)
    wired.items += [TIMEOUT, TIMEOUT, TIMEOUT]
    request_id = ingest(session, account, email())
    read = service.get_request(session, account.tenant_id, request_id)

    [notice] = staff_emails(mailbox)
    assert notice.subject == f"New request #{read.request_number} needs staff: Not labelled"
    assert "Type: Not labelled" in notice.body
    assert "Status: Not labelled." in notice.body

    # A later successful retry labels it; staff already heard, so nothing more is sent.
    wired.items.append(analysed())
    labelling.retry_labelling(
        session,
        account.tenant_id,
        request_id,
        actor="staff-1",
        settings=SETTINGS,
        transport=wired,
    )
    assert len(staff_emails(mailbox)) == 1


def test_an_unknown_sender_is_emailed_at_once_and_not_again_once_fixed(
    session: Session, account, wired, mailbox, add_member
) -> None:
    stranger = "stranger@elsewhere.example"
    request_id = ingest(session, account, email(sender=stranger))
    read = service.get_request(session, account.tenant_id, request_id)

    [notice] = staff_emails(mailbox)
    # No list set up yet: the parking mailbox gets it, as before US-16.
    assert notice.to == [MAILBOX]
    assert notice.subject == f"New request #{read.request_number} needs staff: Unknown sender"
    assert "Status: Unknown sender. No member has this address." in notice.body
    assert "Company: sender not matched" in notice.body
    assert "Summary: none yet" in notice.body
    assert stranger not in notice.body

    # Staff add the member; the request is matched and labelled. No second email.
    add_member(session, account.tenant_id, "Elsewhere Co", stranger)
    wired.items.append(analysed())
    service.match_sender(session, account.tenant_id, request_id, "staff-1")
    assert service.get_request(session, account.tenant_id, request_id).type == "new_space"
    assert len(staff_emails(mailbox)) == 1


def test_an_email_without_text_is_emailed_at_once(
    session: Session, account, wired, mailbox
) -> None:
    ingest(session, account, email(body=""))
    [notice] = staff_emails(mailbox)
    assert "needs staff: No text" in notice.subject
    assert "Status: No text. The email body is empty." in notice.body
    assert wired.calls == []  # not sent to the AI


def test_a_stalled_request_whose_handler_never_ran_is_emailed_by_the_retry(
    engine: Engine, session: Session, account, mailbox
) -> None:
    # No handlers wired: as if the worker stopped right after ingest.
    stalled = ingest(session, account, email(body=""))
    ingest(session, account, email())  # an ordinary request, never emailed
    assert staff_emails(mailbox) == []
    soon = datetime.now(UTC) + timedelta(minutes=1)
    assert notifications.run_once(engine, lambda a: mailbox, app_base_url=None, now=soon) == []

    later = datetime.now(UTC) + notifications.NEW_REQUEST_WAIT + timedelta(minutes=1)
    [done] = notifications.run_once(engine, lambda a: mailbox, app_base_url=None, now=later)
    assert done.status == "sent"
    [notice] = staff_emails(mailbox)
    assert "needs staff: No text" in notice.subject
    assert notifications.run_once(engine, lambda a: mailbox, app_base_url=None, now=later) == []
    # Only the stalled one.
    assert [r.request_id for r in rows(session, account.tenant_id)] == [stalled]


# Follow-ups


def test_customer_follow_ups_send_no_staff_email(session: Session, account, wired, mailbox) -> None:
    wired.items += [analysed(), analysed(plate_text="51A-999.99")]
    first = email()
    request_id = ingest(session, account, first)
    reply = email("Sorry, the plate is 51A-999.99.", thread=first.external_thread_id)
    assert ingest(session, account, reply) == request_id

    # A follow-up on a stalled request: staff already have the needs-staff email.
    stranger = "stranger@elsewhere.example"
    other = email(sender=stranger)
    ingest(session, account, other)
    ingest(session, account, email("Hello?", sender=stranger, thread=other.external_thread_id))

    [notice] = staff_emails(mailbox)
    assert "needs staff: Unknown sender" in notice.subject


# Sending once, and the list


def test_a_failed_send_is_retried_and_delivered_exactly_once(
    engine: Engine, session: Session, account, wired, mailbox
) -> None:
    mailbox.fail_next = SendError("refused")
    ingest(session, account, email(body=""))
    assert staff_emails(mailbox) == []
    [row] = rows(session, account.tenant_id)
    assert (row.status, row.attempts) == ("pending", 1)

    [done] = notifications.run_once(engine, lambda a: mailbox, app_base_url=None)
    assert done.status == "sent"
    assert notifications.run_once(engine, lambda a: mailbox, app_base_url=None) == []
    # The same event raised again sends nothing either.
    request_id = rows(session, account.tenant_id)[0].request_id
    notifications.notify_new_request(
        session, account.tenant_id, request_id, lambda a: mailbox, app_base_url=None
    )
    assert len(staff_emails(mailbox)) == 1


def test_a_send_that_keeps_failing_is_given_up(
    engine: Engine, session: Session, account, wired, mailbox
) -> None:
    mailbox.fail_next = SendError("refused")
    ingest(session, account, email(body=""))
    for _ in range(notifications.MAX_ATTEMPTS - 1):
        mailbox.fail_next = SendError("refused")
        notifications.run_once(engine, lambda a: mailbox, app_base_url=None)
    [row] = rows(session, account.tenant_id)
    assert (row.status, row.attempts) == ("failed", notifications.MAX_ATTEMPTS)
    assert notifications.run_once(engine, lambda a: mailbox, app_base_url=None) == []


def test_a_changed_list_is_used_for_the_next_event(
    session: Session, account, wired, mailbox
) -> None:
    set_list(session, account.tenant_id, "Desk@BeBee.example", "ops@bebee.example")
    ingest(session, account, email(body=""))
    assert staff_emails(mailbox)[0].to == ["desk@bebee.example", "ops@bebee.example"]

    set_list(session, account.tenant_id, "ops@bebee.example", inactive=["desk@bebee.example"])
    ingest(session, account, email(body=""))
    assert staff_emails(mailbox)[1].to == ["ops@bebee.example"]

    # Nobody active: back to the parking mailbox.
    set_list(session, account.tenant_id, inactive=["ops@bebee.example"])
    ingest(session, account, email(body=""))
    assert staff_emails(mailbox)[2].to == [MAILBOX]


def test_stale_reminders_go_to_the_list(session: Session, account, mailbox) -> None:
    set_list(session, account.tenant_id, "desk@bebee.example")
    ingest(session, account, email())
    sent = reminders.remind_tenant(
        session,
        account,
        mailbox,
        now=T0 + timedelta(days=1),
        quiet=reminders.QuietHours(start=T0.time(), end=T0.time()),
    )
    assert len(sent) == 1
    [reminder] = staff_emails(mailbox)
    assert reminder.to == ["desk@bebee.example"]


def test_the_list_rejects_an_address_twice(session: Session, account) -> None:
    from deeco.core.exceptions import BusinessRuleError

    with pytest.raises(BusinessRuleError):
        set_list(session, account.tenant_id, "a@bebee.example", "A@bebee.example")


# API


def test_staff_recipients_api(client: TestClient) -> None:
    tenant_id = uuid.uuid4()
    with Session(client.app.state.engine) as session:
        set_tenant(session, tenant_id)
        service.create_channel_account(
            session,
            tenant_id,
            channel="email",
            external_id="parking@bebee.example",
            display_name="Parking",
            secret_ref=None,
            actor="system",
        )
    headers = {"X-Tenant-Id": str(tenant_id)}
    url = "/api/v1/requests/staff-recipients"

    assert client.get(url, headers=headers).json() == {
        "recipients": [],
        "fallback": "parking@bebee.example",
    }
    body = {
        "recipients": [
            {"email": "Desk@BeBee.example", "label": " Parking desk "},
            {"email": "night@bebee.example", "active": False},
        ]
    }
    saved = client.put(url, json=body, headers=headers).json()
    assert [(r["email"], r["label"], r["active"]) for r in saved["recipients"]] == [
        ("desk@bebee.example", "Parking desk", True),
        ("night@bebee.example", None, False),
    ]
    assert client.get(url, headers=headers).json() == saved

    bad = client.put(url, json={"recipients": [{"email": "not-an-address"}]}, headers=headers)
    assert bad.status_code == 422
    twice = {"recipients": [{"email": "a@bebee.example"}, {"email": "A@bebee.example"}]}
    assert client.put(url, json=twice, headers=headers).status_code in (400, 409, 422)
    # Another tenant sees none of it.
    other = client.get(url, headers={"X-Tenant-Id": str(uuid.uuid4())}).json()
    assert other == {"recipients": [], "fallback": None}


def test_staff_emails_go_out_from_the_mailbox_that_has_a_client(
    session: Session, account, mailbox
) -> None:
    # A local database: the demo mailbox (`account`, older, nobody signed in) and the
    # Gmail mailbox signed in later. Only the Gmail one has a client.
    gmail = service.create_channel_account(
        session,
        account.tenant_id,
        channel="email",
        external_id="gmail-test@bebee.example",
        display_name="Gmail test",
        secret_ref=None,
        actor="system",
    )

    def only_gmail(a):
        return mailbox if a.id == gmail.id else None

    request_id = ingest(session, account, email(body=""))
    done = notifications.notify_new_request(
        session, account.tenant_id, request_id, only_gmail, app_base_url=None
    )
    assert done is not None and done.status == "sent"
    [notice] = staff_emails(mailbox)
    # No list yet: the fallback is the mailbox that sends, not the demo one.
    assert notice.to == ["gmail-test@bebee.example"]
    listed = notifications.list_recipients(session, account.tenant_id, only_gmail)
    assert listed.fallback == "gmail-test@bebee.example"


# Replies to staff emails


def reply_in(thread: str, body: str = "On it.", sender: str = "colleague@bebee.example"):
    n = next(_n)
    return ChannelMessage(
        channel="email",
        external_message_id=f"sn-reply-{n}",
        external_thread_id=thread,
        direction="in",
        sender_external_id=sender,
        received_at=T0 + timedelta(minutes=n),
        subject="Re: New request",
        body_text=body,
        is_reply=True,
    )


def test_a_reply_to_a_staff_email_is_not_a_new_request(
    session: Session, account, wired, mailbox
) -> None:
    ingest(session, account, email(body=""))
    [(_, _, notice, sent)] = [s for s in mailbox.sent if s[1] == "new"]
    before = len(service.list_requests(session, account.tenant_id))

    result = service.ingest(session, account, reply_in(sent.external_thread_id))

    assert result.outcome == "ignored"
    assert len(service.list_requests(session, account.tenant_id)) == before
    assert len(staff_emails(mailbox)) == 1  # and no staff email about it


def test_a_customer_reply_to_a_customer_notice_still_becomes_a_request(
    session: Session, account, mailbox
) -> None:
    # A monthly payment notice (US-20) is sent the same way, with its own key.
    sent = outbound.send_new(
        session,
        account,
        mailbox,
        to=[CUSTOMER],
        subject="Thông báo phí gửi xe tháng 12",
        body="…",
        idempotency_key="billing-notice:test-1",
        actor="system",
    )
    thread = session.get(OutboundMessage, sent.outbound_id).external_thread_id
    result = service.ingest(session, account, reply_in(thread, "Phí này sai.", sender=CUSTOMER))
    assert result.outcome == "created"


def test_every_staff_email_key_is_known_to_ingest() -> None:
    some = uuid.uuid4()
    keys = [
        notifications.new_request_key(some),
        notifications.follow_up_key(some),
        waitlist.staff_key(some),
        reminders.reminder_key(some, T0, 1),
    ]
    for key in keys:
        assert key.startswith(service.STAFF_EMAIL_KEYS), key
    assert not waitlist.customer_key(some).startswith(service.STAFF_EMAIL_KEYS)
