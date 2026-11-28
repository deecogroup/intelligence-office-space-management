"""US-15 escalate an unclear dispute (#56): holding reply, assign to accounting, email them,
remind them, and accounting's outcome.

Each test is one of the issue's acceptance criteria or one of the decisions
(docs/decisions/DC-56-us-15-escalate-dispute.md). They run on SQLite and, with
TEST_DATABASE_URL, on PostgreSQL.

A notice the recheck cannot tell is made the way it happens: the November notice is
generated and approved, then its saved rates (the snapshot) are removed, so the recheck
(US-13) cannot recompute it.
"""

import uuid
from datetime import UTC, datetime, time, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from deeco.core import audit
from deeco.core.tenancy import set_tenant
from deeco.modules.billing.models import Notice
from deeco.modules.channels import assignment, reminders
from deeco.modules.channels import service as channels_service
from deeco.modules.channels.adapters.fake import FakeMailbox
from deeco.modules.channels.models import Request, StaffNotification
from deeco.modules.channels.schemas import ChannelMessage
from deeco.modules.parking import seed as parking_seed
from deeco.modules.platform.auth import current_staff_user
from deeco.modules.platform.schemas import StaffUser

BEBEE = parking_seed.BEBEE_TENANT_ID
HEADERS = {"X-Tenant-Id": str(BEBEE)}
API = "/api/v1/billing"
MAILBOX = "parking@bebee.example"
CUSTOMER = "chi@lotus.example"
RATES = [
    ("scooter", "full_month", 250000),
    ("scooter", "half_month", 125000),
    ("car", "full_month", 1200000),
    ("car", "half_month", 600000),
]
MINH = StaffUser(id="minh", email="minh@bebee.example", full_name="Minh (accounting)")
HOA = StaffUser(id="hoa", email="hoa@bebee.example", full_name="Hoa (accounting)")
LAN = StaffUser(id="lan", email="lan@bebee.example", full_name="Lan (front desk)")
ACCOUNTING = [HOA.email, MINH.email]
CLAIM = "Says the November notice charges a car space they no longer have."


def act_as(client: TestClient, user: StaffUser) -> None:
    """Make every following request come from `user`."""
    client.app.dependency_overrides[current_staff_user] = lambda: user


@pytest.fixture
def dispute(client: TestClient):
    """Seed data and rates; Lotus's approved November notice without its saved rates (the
    recheck cannot tell); the parking mailbox; and a Vietnamese fee dispute request about
    the notice. Yields the client, the notice, the request id and the mailbox."""
    settings = client.app.state.settings
    settings.billing_accounting_emails = f"{MINH.email}, {HOA.email.upper()}"
    settings.app_base_url = "https://parking.bebee.example"
    with Session(client.app.state.engine) as session:
        parking_seed.seed(session)
    for vehicle_type, unit, amount in RATES:
        client.put(
            f"{API}/rate-cards",
            json={"vehicle_type": vehicle_type, "billing_unit": unit, "amount": amount},
            headers=HEADERS,
        )
    client.post(
        f"{API}/notices/generate", json={"period_year": 2026, "period_month": 11}, headers=HEADERS
    )
    lotus = next(
        n
        for n in client.get(f"{API}/notices", headers=HEADERS).json()
        if "lotus" in (n["email_to"] or "")
    )
    client.post(f"{API}/notices/{lotus['id']}/approve", json={}, headers=HEADERS)
    box = FakeMailbox()
    client.app.state.mailboxes = lambda account: box
    with Session(client.app.state.engine) as session:
        set_tenant(session, BEBEE)
        session.execute(
            update(Notice).where(Notice.id == uuid.UUID(lotus["id"])).values(input_snapshot={})
        )
        session.commit()
        account = channels_service.create_channel_account(
            session,
            BEBEE,
            channel="email",
            external_id=MAILBOX,
            display_name="BeBee parking",
            secret_ref=None,
            actor="system",
        )
        result = channels_service.ingest(
            session,
            account,
            ChannelMessage(
                channel="email",
                external_message_id="dispute-1",
                external_thread_id="thread-dispute-1",
                direction="in",
                sender_external_id=CUSTOMER,
                sender_name="Chi",
                received_at=datetime(2026, 11, 27, 2, 0, tzinfo=UTC),
                subject="Phiếu thông báo phí tháng 11",
                body_text=f"Phiếu {lotus['notice_number']} tính sai, chúng tôi không còn chỗ ô tô.",
                external_ref="dispute-1@lotus.example",
            ),
        )
        session.execute(
            update(Request)
            .where(Request.id == result.request_id)
            .values(
                type="fee_dispute",
                language="vi",
                summary="Khách nói phiếu tháng 11 tính chỗ ô tô đã trả.",
                summary_en=CLAIM,
                company_id=lotus["company_id"] and uuid.UUID(lotus["company_id"]),
                status="needs_review",
            )
        )
        session.commit()
    act_as(client, LAN)
    yield client, lotus, str(result.request_id), box
    client.app.dependency_overrides.clear()


def escalate(client: TestClient, notice_id: str, request_id: str, key: str = "fee-check-key-1"):
    return client.post(
        f"{API}/notices/{notice_id}/escalation",
        json={"request_id": request_id, "idempotency_key": key},
        headers=HEADERS,
    )


def outcome(client: TestClient, escalation_id: str, value: str, note: str | None = None):
    return client.post(
        f"{API}/escalations/{escalation_id}/outcome",
        json={"outcome": value, "note": note},
        headers=HEADERS,
    )


def request_read(client: TestClient, request_id: str) -> dict:
    return client.get(f"/api/v1/requests/{request_id}", headers=HEADERS).json()


# AC 1: a dispute the recheck cannot settle gets a holding reply and goes to accounting.


def test_cannot_tell_sends_the_holding_reply_and_assigns_accounting(dispute) -> None:
    client, lotus, request_id, box = dispute
    response = escalate(client, lotus["id"], request_id)
    assert response.status_code == 201, response.text
    body = response.json()
    assert (body["status"], body["request_id"], body["created_by"]) == ("open", request_id, "lan")
    assert "Snapshot" in body["recheck_reason"]

    [(_, reply_kind, reply, _), (_, new_kind, email, _)] = box.sent
    # The holding reply, in the customer's language, in the dispute's thread.
    assert (reply_kind, reply.to) == ("reply", CUSTOMER)
    assert reply.in_reply_to == "dispute-1@lotus.example"
    assert "bộ phận kế toán" in reply.body
    assert "trong vòng hai ngày làm việc" in reply.body
    assert lotus["notice_number"] in reply.body

    # The request is assigned to accounting and stays with staff (queue, reminders).
    read = request_read(client, request_id)
    assert read["assigned_group"] == "accounting"
    assert read["assigned_at"] is not None
    assert read["status"] == "needs_review"
    assert read["waiting_on_staff_since"] is not None
    assert [m["sent_by"] for m in read["messages"] if m["direction"] == "out"] == ["lan"]

    # Accounting are emailed: notice number, what the customer says, the recheck result.
    assert new_kind == "new"
    assert sorted(email.to) == ACCOUNTING
    assert lotus["notice_number"] in email.subject
    assert f"Notice: {lotus['notice_number']}" in email.body
    assert f"What the customer says: {CLAIM}" in email.body
    assert "Recheck: cannot tell." in email.body
    assert "Company: Công ty CP Lotus" in email.body
    assert f"/requests/fee-check?request={request_id}" in email.body
    # Never the customer's address (PDPL).
    assert CUSTOMER not in email.body


# Decision 3: the holding reply states no amount and no judgment on the notice.


def test_the_holding_reply_has_no_amount_and_no_judgment(dispute) -> None:
    client, lotus, request_id, _ = dispute
    response = client.get(
        f"{API}/notices/{lotus['id']}/holding-reply",
        params={"request_id": request_id},
        headers=HEADERS,
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["accounting_configured"] is True
    vi, en = body["reply_drafts"]
    assert (vi["language"], en["language"]) == ("vi", "en")
    assert "within two working days" in en["body"]
    assert "November 2026" in en["body"]
    for draft in (vi, en):
        assert "VND" not in draft["body"]
        for word in ("wrong", "correct", "difference", "sai", "đúng", "chênh lệch"):
            assert word not in draft["body"].lower()


# Asking again sends nothing twice.


def test_asking_twice_sends_one_reply_and_one_email(dispute) -> None:
    client, lotus, request_id, box = dispute
    first = escalate(client, lotus["id"], request_id).json()
    again = escalate(client, lotus["id"], request_id, key="another-click-key")
    assert again.status_code == 201, again.text
    assert again.json()["id"] == first["id"]
    assert len(box.sent) == 2


# Only a notice the recheck cannot tell goes to accounting.


def test_a_notice_the_recheck_can_tell_is_not_escalated(dispute) -> None:
    client, lotus, request_id, box = dispute
    with Session(client.app.state.engine) as session:
        set_tenant(session, BEBEE)
        session.execute(
            update(Notice)
            .where(Notice.id == uuid.UUID(lotus["id"]))
            .values(input_snapshot={"rates": {f"{t}_{u}": str(a) for t, u, a in RATES}})
        )
        session.commit()
    response = escalate(client, lotus["id"], request_id)
    assert response.status_code == 422
    assert "reply to the customer instead" in response.json()["detail"]
    assert box.sent == []
    assert request_read(client, request_id)["assigned_group"] is None


# Decision (Q4): accounting is the configured list; without it nothing is sent.


def test_without_accounting_addresses_nothing_is_sent(dispute) -> None:
    client, lotus, request_id, box = dispute
    client.app.state.settings.billing_accounting_emails = ""
    response = escalate(client, lotus["id"], request_id)
    assert response.status_code == 422
    assert "BILLING_ACCOUNTING_EMAILS" in response.json()["detail"]
    assert box.sent == []


# A failed reply assigns nothing; trying again sends it once.


def test_a_failed_reply_assigns_nothing(dispute) -> None:
    from deeco.modules.channels.adapters import SendError

    client, lotus, request_id, box = dispute
    box.fail_next = SendError("refused")
    failed = escalate(client, lotus["id"], request_id)
    assert failed.status_code == 422
    assert request_read(client, request_id)["assigned_group"] is None
    assert client.get(f"{API}/notices/{lotus['id']}/escalation", headers=HEADERS).status_code == 404

    retried = escalate(client, lotus["id"], request_id)
    assert retried.status_code == 201, retried.text
    assert [kind for _, kind, _, _ in box.sent] == ["reply", "new"]


# Decision (Q3): the "Assigned to accounting" filter on Service requests.


def test_service_requests_filter_assigned_to_accounting(dispute) -> None:
    client, lotus, request_id, _ = dispute
    escalate(client, lotus["id"], request_id)

    def ids(**params) -> list[str]:
        response = client.get("/api/v1/requests", params=params, headers=HEADERS)
        assert response.status_code == 200, response.text
        return [r["id"] for r in response.json()]

    assert ids(assigned="accounting") == [request_id]
    assert request_id not in ids(assigned="none")
    [row] = [r for r in client.get("/api/v1/requests", headers=HEADERS).json()]
    assert row["assigned_group"] == "accounting"
    counts = client.get("/api/v1/requests/counts", headers=HEADERS).json()
    assert [c["count"] for c in counts if c["assigned_group"] == "accounting"] == [1]
    assert client.get("/api/v1/requests?assigned=sales", headers=HEADERS).status_code == 422


# AC 2: accounting set the outcome by hand; the request goes back to staff.


def test_only_accounting_set_the_outcome(dispute) -> None:
    client, lotus, request_id, _ = dispute
    escalation = escalate(client, lotus["id"], request_id).json()
    response = outcome(client, escalation["id"], "notice_correct")
    assert response.status_code == 422
    assert "Only accounting" in response.json()["detail"]


def test_notice_correct_goes_back_to_staff_with_a_note(dispute) -> None:
    client, lotus, request_id, _ = dispute
    escalation = escalate(client, lotus["id"], request_id).json()
    act_as(client, MINH)
    response = outcome(client, escalation["id"], "notice_correct", "Car space ended 31/10.")
    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["status"], body["resolved_by"]) == ("notice_correct", "minh")
    assert body["outcome_note"] == "Car space ended 31/10."

    read = request_read(client, request_id)
    assert read["assigned_group"] is None
    assert read["status"] == "needs_review"
    assert read["handback_note"].startswith("Accounting: the notice is correct.")
    assert "Car space ended 31/10." in read["handback_note"]
    latest = client.get(f"{API}/notices/{lotus['id']}/escalation", headers=HEADERS).json()
    assert latest["status"] == "notice_correct"

    again = outcome(client, escalation["id"], "mismatch")
    assert again.status_code == 422
    assert "already set the outcome" in again.json()["detail"]


def test_mismatch_tells_staff_to_propose_a_correction(dispute) -> None:
    client, lotus, request_id, _ = dispute
    escalation = escalate(client, lotus["id"], request_id).json()
    act_as(client, HOA)
    response = outcome(client, escalation["id"], "mismatch")
    assert response.status_code == 200, response.text
    assert "Propose a corrected notice" in request_read(client, request_id)["handback_note"]


def test_hand_back_needs_a_note(dispute) -> None:
    client, lotus, request_id, _ = dispute
    escalation = escalate(client, lotus["id"], request_id).json()
    act_as(client, MINH)
    blocked = outcome(client, escalation["id"], "handed_back", "  ")
    assert blocked.status_code == 422
    assert "note" in blocked.json()["detail"]
    done = outcome(client, escalation["id"], "handed_back", "Ask the customer for the card code.")
    assert done.status_code == 200, done.text
    read = request_read(client, request_id)
    assert read["assigned_group"] is None
    assert "Ask the customer for the card code." in read["handback_note"]


def test_escalation_and_outcome_are_audited(dispute, monkeypatch) -> None:
    client, lotus, request_id, _ = dispute
    recorded: list[dict] = []
    original = audit.record

    def spy(**entry):
        recorded.append(entry)
        return original(**entry)

    monkeypatch.setattr(audit, "record", spy)
    escalation = escalate(client, lotus["id"], request_id).json()
    act_as(client, MINH)
    outcome(client, escalation["id"], "notice_correct")
    actions = [(e["action"], e["actor"]) for e in recorded]
    assert ("assign_request", "lan") in actions
    assert ("escalate_dispute", "lan") in actions
    assert ("hand_back_request", "minh") in actions
    assert ("resolve_dispute_escalation", "minh") in actions


# Decision (Q2): accounting get a reminder after the same stale time as other requests.


def test_accounting_get_the_stale_reminder(dispute) -> None:
    client, lotus, request_id, box = dispute
    escalate(client, lotus["id"], request_id)
    settings = client.app.state.settings
    with Session(client.app.state.engine) as session:
        set_tenant(session, BEBEE)
        request = session.get(Request, uuid.UUID(request_id))
        since = request.waiting_on_staff_since.replace(tzinfo=UTC)
        account = channels_service.get_tenant_channel_account(session, BEBEE)
        session.rollback()
        no_quiet = reminders.QuietHours(start=time(0, 0), end=time(0, 0))
        early = reminders.remind_tenant(
            session,
            account,
            box,
            now=since + timedelta(hours=3),
            quiet=no_quiet,
            group_recipients=assignment.group_recipients(settings),
        )
        assert early == []
        [sent] = reminders.remind_tenant(
            session,
            account,
            box,
            now=since + timedelta(hours=4, minutes=1),
            quiet=no_quiet,
            group_recipients=assignment.group_recipients(settings),
        )
    assert sent.number == 1
    _, kind, email, _ = box.sent[-1]
    assert kind == "new"
    assert sorted(email.to) == ACCOUNTING
    assert email.subject.endswith("is waiting for accounting")
    assert "Assigned to: accounting" in email.body


def test_the_accounting_email_keeps_its_recipients_for_a_retry(dispute) -> None:
    client, lotus, request_id, _ = dispute
    escalate(client, lotus["id"], request_id)
    with Session(client.app.state.engine) as session:
        set_tenant(session, BEBEE)
        row = session.scalar(
            select(StaffNotification).where(StaffNotification.event_type == "assigned")
        )
        assert row is not None
        assert row.status == "sent"
        assert sorted(row.recipients) == ACCOUNTING
        assert row.idempotency_key.startswith("assigned:")
