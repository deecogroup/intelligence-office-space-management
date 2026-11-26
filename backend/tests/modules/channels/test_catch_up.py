"""The worker catches up on AI steps whose event was raised in the API (until #21).

A sender matched from the staff app raises `SenderMatched` where no labelling handler
listens, so the request waited in `new`. The catch-up labels it, then drafts.
"""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from deeco.core.config import Settings
from deeco.modules.channels import catch_up, drafting, labelling, service, statuses
from deeco.modules.channels.mock_llm import FixedTransport, MockTransport

STRANGER = "stranger@elsewhere.example"
SETTINGS = Settings(_env_file=None, anthropic_api_key="test-key")
EMAIL = "Xin đăng ký một chỗ đậu xe máy từ 15/12/2026, biển số 59X1-123.45."


def later() -> datetime:
    """A pass after the grace period."""
    return datetime.now(UTC) + catch_up.GRACE + timedelta(seconds=5)


@pytest.fixture
def worker_drafting(engine: Engine):
    """The worker's drafting handler; labelling stays unsubscribed, as in the API."""
    transport = MockTransport()
    stop = drafting.register(engine, SETTINGS, transport=transport)
    yield transport
    stop()


def matched_in_the_api(session: Session, account, make_message, add_member) -> uuid.UUID:
    """An unknown sender matched by staff: back in `new`, and nobody labelled it."""
    result = service.ingest(
        session, account, make_message(sender_external_id=STRANGER, body_text=EMAIL)
    )
    add_member(session, account.tenant_id, "Elsewhere", STRANGER)
    service.match_sender(session, account.tenant_id, result.request_id, "staff-1")
    assert result.request_id is not None
    return result.request_id


def test_a_request_matched_in_the_api_is_labelled_and_drafted(
    session: Session, account, make_message, add_member, worker_drafting
) -> None:
    request_id = matched_in_the_api(session, account, make_message, add_member)
    read = service.get_request(session, account.tenant_id, request_id)
    assert (read.status, read.type, read.ai_pending) == (statuses.NEW, None, "reading")

    picked = catch_up.catch_up_tenant(
        session, account.tenant_id, settings=SETTINGS, now=later(), transport=MockTransport()
    )

    assert picked == 1
    session.expire_all()
    read = service.get_request(session, account.tenant_id, request_id)
    assert read.type == "new_space"
    assert read.status == statuses.AI_DRAFT_READY
    assert [d.status for d in read.drafts] == ["current"]
    assert read.ai_pending is None
    # Done: the next pass picks nothing.
    assert catch_up.catch_up_tenant(session, account.tenant_id, settings=SETTINGS, now=later()) == 0


def test_nothing_is_picked_within_the_grace_period(
    session: Session, account, make_message, add_member
) -> None:
    matched_in_the_api(session, account, make_message, add_member)
    transport = FixedTransport()
    picked = catch_up.catch_up_tenant(
        session, account.tenant_id, settings=SETTINGS, transport=transport
    )
    assert picked == 0
    assert transport.calls == []  # The worker's own handler may still be on it.


def test_an_unknown_sender_is_never_sent_to_the_ai(session: Session, account, make_message) -> None:
    service.ingest(session, account, make_message(sender_external_id=STRANGER, body_text=EMAIL))
    transport = FixedTransport()
    picked = catch_up.catch_up_tenant(
        session, account.tenant_id, settings=SETTINGS, now=later(), transport=transport
    )
    assert picked == 0
    assert transport.calls == []


def test_a_labelled_request_without_a_draft_gets_one(
    session: Session, account, make_message, add_member
) -> None:
    request_id = matched_in_the_api(session, account, make_message, add_member)
    # Labelled in the API ("Ask the AI again"): `RequestLabelled` reached no drafting handler.
    labelling.label_request(
        session, account.tenant_id, request_id, settings=SETTINGS, transport=MockTransport()
    )
    session.expire_all()
    read = service.get_request(session, account.tenant_id, request_id)
    assert (read.status, read.type, read.drafts) == (statuses.NEW, "new_space", [])
    assert read.ai_pending == "drafting"
    [row] = [r for r in service.list_requests(session, account.tenant_id) if r.id == request_id]
    assert row.ai_pending == "drafting"

    transport = MockTransport()
    picked = catch_up.catch_up_tenant(
        session, account.tenant_id, settings=SETTINGS, now=later(), transport=transport
    )

    assert picked == 1
    session.expire_all()
    read = service.get_request(session, account.tenant_id, request_id)
    assert read.status == statuses.AI_DRAFT_READY
    assert read.ai_pending is None
    # Only the draft was written: the label was not asked for again.
    assert len(read.ai_results) == 1


def test_a_failed_draft_is_not_retried(session: Session, account, make_message, add_member) -> None:
    request_id = matched_in_the_api(session, account, make_message, add_member)
    labelling.label_request(
        session, account.tenant_id, request_id, settings=SETTINGS, transport=MockTransport()
    )
    # Two invalid answers: the draft fails and stays as a failed row for staff.
    bad = FixedTransport()
    bad.items += [{"body": "Call 0909 123 456."}, {"body": "Call 0909 123 456."}]
    catch_up.catch_up_tenant(
        session, account.tenant_id, settings=SETTINGS, now=later(), transport=bad
    )
    session.expire_all()
    read = service.get_request(session, account.tenant_id, request_id)
    assert [d.status for d in read.drafts] == ["failed"]
    assert read.ai_pending is None

    again = FixedTransport()
    assert (
        catch_up.catch_up_tenant(
            session, account.tenant_id, settings=SETTINGS, now=later(), transport=again
        )
        == 0
    )
    assert again.calls == []  # A failed call is never paid for twice.
