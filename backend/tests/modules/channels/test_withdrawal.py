"""US-31 (#91): close a request the customer withdraws.

The AI reads a reply that takes the request back (`withdrawn`), or a `decline` of spaces
held before DC-41 (code now confirms a hold itself, so no answer is read). No ordinary
reply goes out; the request waits with staff. "Close as withdrawn" sends the fixed closing
email naming the mailbox, releases held spaces, leaves the waitlist and closes the request.
"""

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from deeco.core.exceptions import BusinessRuleError
from deeco.core.tenancy import set_tenant
from deeco.modules.channels import (
    drafting,
    llm,
    request_waitlist,
    service,
    statuses,
    templates,
    withdrawal,
)
from deeco.modules.channels.adapters import SendError
from deeco.modules.channels.adapters.fake import FakeMailbox
from deeco.modules.channels.mock_llm import FixedTransport, MockTransport
from deeco.modules.channels.models import ReplyDraft, Request
from deeco.modules.channels.schemas import ChannelMessage
from deeco.modules.parking import service as parking

from .conftest import CUSTOMER, MAILBOX, T0
from .test_holds import ACK, SETTINGS, START, _extracted, _held_request, _reply
from .test_llm import answer
from .test_llm import run as analyze
from .test_offers import waiting_customer
from .test_waitlist_per_vehicle import wired  # noqa: F401  (fixture)


@pytest.fixture
def mailbox() -> FakeMailbox:
    return FakeMailbox()


def _closing_emails(mailbox: FakeMailbox) -> list:
    return [m for key, _, m, _ in mailbox.sent if key.startswith("withdrawn:")]


def _close(session, account, request_id, mailbox):
    return withdrawal.close_withdrawn(
        session, account.tenant_id, request_id, actor="staff-1", adapter_for=lambda a: mailbox
    )


# The email


def test_closing_email_thanks_the_customer_and_names_the_mailbox() -> None:
    en = templates.request_withdrawn("en", mailbox="parking@bebee.example")
    assert "Thank you for your request" in en.body
    assert "we have now closed it" in en.body
    assert "please email us at **parking@bebee.example**" in en.body
    vi = templates.request_withdrawn("vi", mailbox="parking@bebee.example")
    assert "Cảm ơn Quý khách" in vi.body and "đã đóng yêu cầu này" in vi.body
    assert "**parking@bebee.example**" in vi.body
    # Any other language gets English.
    assert templates.request_withdrawn("other", mailbox="x@y.example").language == "en"


# The AI's reading


def test_withdrawn_is_read_only_on_a_reply(session: Session) -> None:
    first, _ = analyze(session, FixedTransport(answer(withdrawn=True)))
    assert first.extracted.withdrawn is False
    reply, _ = analyze(
        session,
        FixedTransport(answer(withdrawn=True)),
        thread_context=[llm.PriorMessage("in", "I would like a scooter space.")],
    )
    assert reply.extracted.withdrawn is True


def test_a_cancellation_reply_with_its_end_date_is_not_a_withdrawal(session: Session) -> None:
    # "Dạ xe 51A-123.45, hủy giúp em từ 01/01/2027": the reply goes on with the
    # cancellation, even when the model reads "hủy" as taking the request back.
    thread = [llm.PriorMessage("in", "Em muốn hủy chỗ đỗ ô tô ạ.")]
    body = "Dạ xe 51A-123.45, anh chị hủy giúp em từ 01/01/2027 ạ."
    reply, _ = analyze(
        session,
        FixedTransport(
            answer(
                type="cancel_space",
                plate_text="51A-123.45",
                start_date_text=None,
                end_date_text="01/01/2027",
                withdrawn=True,
            )
        ),
        body=body,
        thread_context=thread,
        fixed_type="cancel_space",
    )
    assert reply.extracted.withdrawn is False


def test_a_cancellation_taken_back_is_still_a_withdrawal(session: Session) -> None:
    reply, _ = analyze(
        session,
        FixedTransport(
            answer(
                type="cancel_space",
                plate_text=None,
                start_date_text=None,
                end_date_text=None,
                withdrawn=True,
            )
        ),
        body="Sorry, please don't cancel it. We will keep the space after all.",
        thread_context=[llm.PriorMessage("in", "Please cancel our car parking space.")],
        fixed_type="cancel_space",
    )
    assert reply.extracted.withdrawn is True


def test_mock_reads_a_withdrawal_only_in_a_thread() -> None:
    def withdrawn(body: str, thread: bool) -> bool:
        prior = [llm.PriorMessage("in", "Register a car space please.")] if thread else []
        text, _ = llm.build_input("Re: parking", body, prior, START)
        response = MockTransport().create(
            messages=[{"role": "user", "content": text}],
            tool_choice={"type": "tool", "name": "record_request"},
        )
        return response.content[0].input["withdrawn"]

    assert withdrawn("Sorry, we no longer need the space.", thread=True)
    assert withdrawn("Dạ thôi em không cần nữa ạ.", thread=True)
    assert not withdrawn("Sorry, we no longer need the space.", thread=False)
    assert not withdrawn("The plate is 51A-123.45.", thread=True)


# No ordinary reply


def _withdrawn_request(session, account, make_message) -> uuid.UUID:
    result = service.ingest(session, account, make_message())
    request = session.get(Request, result.request_id)
    request.type, request.type_source, request.language = "new_space", "ai", "en"
    request.extracted = {**_extracted(), "withdrawn": True}
    session.commit()
    return result.request_id


def test_a_withdrawn_request_gets_no_draft_and_waits_with_staff(
    account, session, make_message
) -> None:
    request_id = _withdrawn_request(session, account, make_message)
    draft = drafting.draft_request(
        session,
        account.tenant_id,
        request_id,
        settings=SETTINGS,
        trigger="reply",
        transport=FixedTransport(),
    )
    assert draft is None
    assert session.scalars(select(ReplyDraft)).all() == []
    read = service.get_request(session, account.tenant_id, request_id)
    assert read.status == statuses.NEEDS_REVIEW and read.withdrawn
    assert read.history[-1].reason == statuses.REASON_CUSTOMER_WITHDREW


def test_staff_may_still_draft_a_reply_themselves(account, session, make_message) -> None:
    request_id = _withdrawn_request(session, account, make_message)
    draft = drafting.draft_request(
        session,
        account.tenant_id,
        request_id,
        settings=SETTINGS,
        trigger="staff",
        actor="staff-1",
        transport=FixedTransport({"body": ACK}),
    )
    assert draft is not None and draft.status == "current"


def test_a_withdrawal_on_held_spaces_gets_no_draft(account, session, make_message, mailbox) -> None:
    """DC-41: code confirms the hold itself, so the reply is not read as a hold answer; the
    request analysis reads the withdrawal (US-31) and no reply goes out."""
    request_id = _held_request(session, account, make_message, mailbox)
    _reply(session, account, make_message, request_id, "No thanks, we found another place.")
    request = session.get(Request, request_id)
    request.extracted = {**_extracted(), "withdrawn": True}
    session.commit()
    draft = drafting.draft_request(
        session,
        account.tenant_id,
        request_id,
        settings=SETTINGS,
        trigger="reply",
        transport=FixedTransport(),
    )
    assert draft is None
    read = service.get_request(session, account.tenant_id, request_id)
    assert read.withdrawn and read.hold is not None
    # The spaces stay held until staff close the request.
    assert parking.check_availability(session, account.tenant_id, "car", START).free_count == 1
    assert len(mailbox.sent) == 1


# Close as withdrawn


def test_close_sends_the_email_releases_the_spaces_and_closes(
    account, session, make_message, mailbox
) -> None:
    request_id = _held_request(session, account, make_message, mailbox)
    _reply(session, account, make_message, request_id, "No thanks, we found another place.")
    shown = withdrawal.preview_withdrawn(session, account.tenant_id, request_id)

    read = _close(session, account, request_id, mailbox)

    assert (read.status, read.status_reason) == (statuses.CLOSED, "customer_withdrew")
    assert read.status_group == statuses.GROUP_CLOSED and not read.withdrawn
    assert read.history[-1].created_by == "staff-1"
    assert read.hold is None
    assert parking.check_availability(session, account.tenant_id, "car", START).free_count == 2
    [email] = _closing_emails(mailbox)
    assert email.to == CUSTOMER
    assert f"please email us at **{MAILBOX}**" in email.body
    # The greeting is made personal by code, as for every customer reply: the sender's
    # display name ("Customer") and company, in the email and in the thread staff see.
    assert email.body.startswith("Dear Customer - Tenant Co,")
    stored = [m for m in read.messages if m.direction == "out"][-1]
    assert stored.body_text == email.body
    # Staff read the same email before closing.
    assert shown.body == email.body

    with pytest.raises(BusinessRuleError, match="already closed"):
        _close(session, account, request_id, mailbox)
    assert len(_closing_emails(mailbox)) == 1


def test_close_writes_in_vietnamese_to_a_vietnamese_customer(
    account, session, make_message, mailbox
) -> None:
    result = service.ingest(session, account, make_message())
    session.get(Request, result.request_id).language = "vi"
    session.commit()
    _close(session, account, result.request_id, mailbox)
    [email] = _closing_emails(mailbox)
    assert "Theo mong muốn của Quý khách" in email.body and MAILBOX in email.body


def test_a_failed_send_changes_nothing(account, session, make_message, mailbox) -> None:
    result = service.ingest(session, account, make_message())
    mailbox.fail_next = SendError("refused")
    with pytest.raises(BusinessRuleError, match="not sent"):
        _close(session, account, result.request_id, mailbox)
    assert service.get_request(session, account.tenant_id, result.request_id).status_group != (
        statuses.GROUP_CLOSED
    )
    read = _close(session, account, result.request_id, mailbox)
    assert read.status == statuses.CLOSED and len(_closing_emails(mailbox)) == 1


@pytest.mark.usefixtures("auto_join_waitlist")
def test_close_takes_the_request_off_the_waitlist(
    session: Session,
    account,
    wired,  # noqa: F811
    mailbox,
) -> None:
    request_id, _ = waiting_customer(session, account, wired)
    read = _close(session, account, request_id, mailbox)
    [entry] = read.waitlist
    assert entry.position is None
    [left] = request_waitlist.entries(session, account.tenant_id, request_id)
    assert left.status_reason == request_waitlist.CUSTOMER_WITHDREW_REASON


# API


def test_close_as_withdrawn_through_the_api(client: TestClient, add_member) -> None:
    mailbox = FakeMailbox()
    client.app.state.mailboxes = lambda account: mailbox
    tenant_id = uuid.uuid4()
    address = f"parking-{tenant_id.hex[:6]}@bebee.example"
    with Session(client.app.state.engine) as session:
        set_tenant(session, tenant_id)
        account = service.create_channel_account(
            session,
            tenant_id,
            channel="email",
            external_id=address,
            display_name="Parking",
            secret_ref=None,
            actor="system",
        )
        add_member(session, tenant_id, "Tenant Co", CUSTOMER)
        request_id = service.ingest(
            session,
            account,
            ChannelMessage(
                channel="email",
                external_message_id="withdraw-1",
                external_thread_id="withdraw-thread-1",
                direction="in",
                sender_external_id=CUSTOMER,
                received_at=T0,
                subject="Parking",
                body_text="We no longer need it.",
            ),
        ).request_id
    headers = {"X-Tenant-Id": str(tenant_id)}
    closed = client.post(f"/api/v1/requests/{request_id}/withdraw", headers=headers)
    assert closed.status_code == 200, closed.text
    assert closed.json()["status"] == statuses.CLOSED
    assert address in _closing_emails(mailbox)[0].body
    again = client.post(f"/api/v1/requests/{request_id}/withdraw", headers=headers)
    assert again.status_code == 422
