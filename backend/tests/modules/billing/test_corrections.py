"""US-14 correct a wrong notice (#55): propose, approve by accounting, replace, send.

Each test is one of the issue's test scenarios or one of its rules and decisions
(docs/decisions/DC-55-us-14-correct-wrong-notice.md). They run on SQLite and, with
TEST_DATABASE_URL, on PostgreSQL.

A wrong notice is made the way it happens in real life: the November notice is generated
and approved, then one of its lines is changed in the database, so the recheck (US-13)
finds it differs from the snapshot rates.
"""

import uuid
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from deeco.core import audit
from deeco.core.tenancy import set_tenant
from deeco.modules.billing.models import NoticeLine
from deeco.modules.channels import service as channels_service
from deeco.modules.channels.adapters.fake import FakeMailbox
from deeco.modules.parking import seed as parking_seed
from deeco.modules.platform.auth import current_staff_user
from deeco.modules.platform.schemas import StaffUser

BEBEE = parking_seed.BEBEE_TENANT_ID
HEADERS = {"X-Tenant-Id": str(BEBEE)}
API = "/api/v1/billing"
RATES = [
    ("scooter", "full_month", 250000),
    ("scooter", "half_month", 125000),
    ("car", "full_month", 1200000),
    ("car", "half_month", 600000),
]
# Staff users of the tests; the first two are accounting.
MINH = StaffUser(id="minh", email="minh@bebee.example", full_name="Minh (accounting)")
HOA = StaffUser(id="hoa", email="hoa@bebee.example", full_name="Hoa (accounting)")
LAN = StaffUser(id="lan", email="lan@bebee.example", full_name="Lan (front desk)")


def act_as(client: TestClient, user: StaffUser) -> None:
    """Make every following request come from `user`."""
    client.app.dependency_overrides[current_staff_user] = lambda: user


@pytest.fixture
def billing(client: TestClient):
    """Seed data, rates, accounting staff, and Lotus's approved November notice made wrong:
    its first scooter line says 300,000 + 30,000 VAT instead of 250,000 + 25,000."""
    settings = client.app.state.settings
    settings.billing_accounting_emails = f"{MINH.email}, {HOA.email.upper()}"
    settings.billing_correction_self_approval = True
    settings.billing_correction_second_approver_from = 2_000_000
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
    make_wrong(client, lotus["id"], Decimal("300000"))
    yield client, lotus
    client.app.dependency_overrides.clear()


def make_wrong(client: TestClient, notice_id: str, amount: Decimal) -> None:
    """Change the first line of a notice to `amount` + 10% VAT, as a wrong notice would be."""
    with Session(client.app.state.engine) as session:
        set_tenant(session, BEBEE)
        first = session.scalars(
            select(NoticeLine)
            .where(NoticeLine.notice_id == uuid.UUID(notice_id))
            .order_by(NoticeLine.id)
        ).first()
        # Money columns are BigInteger (whole VND); write ints, not Decimal, so the driver
        # binds them on SQLite as well as PostgreSQL.
        whole = int(amount)
        vat = whole // 10
        session.execute(
            update(NoticeLine)
            .where(NoticeLine.id == first.id)
            .values(amount=whole, vat_amount=vat, total=whole + vat)
        )
        session.commit()


def propose(client: TestClient, notice_id: str):
    return client.post(f"{API}/notices/{notice_id}/corrections", headers=HEADERS)


def approve(client: TestClient, correction_id: str):
    return client.post(f"{API}/corrections/{correction_id}/approve", headers=HEADERS)


def notice(client: TestClient, notice_id: str) -> dict:
    return client.get(f"{API}/notices/{notice_id}", headers=HEADERS).json()


# AC 1: a mismatch produces a proposed corrected notice.


def test_a_mismatch_produces_a_proposed_correction(billing) -> None:
    client, lotus = billing
    act_as(client, LAN)
    response = propose(client, lotus["id"])
    assert response.status_code == 201, response.text
    body = response.json()
    correction = body["correction"]
    assert correction["status"] == "proposed"
    assert correction["corrects_notice_id"] == lotus["id"]
    assert correction["notice_number"] == f"{lotus['notice_number']}-C1"
    assert correction["proposed_by"] == "lan"
    # The wrong line takes the recomputed amount; the other line stays the same.
    assert sorted(Decimal(line["total"]) for line in correction["lines"]) == [
        Decimal("275000"),
        Decimal("275000"),
    ]
    assert Decimal(body["old_total"]) == Decimal("605000")
    assert Decimal(body["new_total"]) == Decimal("550000")
    assert Decimal(body["difference"]) == Decimal("-55000")
    # Nothing changes on the old notice until accounting approves.
    assert notice(client, lotus["id"])["status"] == "approved"


def test_a_correct_notice_has_nothing_to_correct(billing) -> None:
    client, lotus = billing
    make_wrong(client, lotus["id"], Decimal("250000"))  # back to the right amount
    response = propose(client, lotus["id"])
    assert response.status_code == 422
    assert "nothing to correct" in response.json()["detail"]


def test_proposing_twice_returns_the_same_correction(billing) -> None:
    client, lotus = billing
    first = propose(client, lotus["id"]).json()["correction"]["id"]
    second = propose(client, lotus["id"])
    assert second.status_code == 201
    assert second.json()["correction"]["id"] == first


# Scenario 2: a staff user without the accounting role cannot approve.


def test_only_accounting_can_approve(billing) -> None:
    client, lotus = billing
    act_as(client, LAN)
    correction = propose(client, lotus["id"]).json()["correction"]
    response = approve(client, correction["id"])
    assert response.status_code == 422
    assert "Only accounting" in response.json()["detail"]
    assert notice(client, correction["id"])["status"] == "proposed"


# Scenario 1 and AC 2: once approved, the new notice is in force, the old one is kept,
# superseded and linked ("Replaced by ...").


def test_approval_replaces_the_old_notice_and_keeps_it(billing) -> None:
    client, lotus = billing
    act_as(client, LAN)
    correction = propose(client, lotus["id"]).json()["correction"]
    act_as(client, HOA)  # matched case-insensitively from the settings
    response = approve(client, correction["id"])
    assert response.status_code == 200, response.text
    assert response.json()["correction"]["status"] == "approved"
    assert response.json()["correction"]["approved_by"] == "hoa"

    old = notice(client, lotus["id"])
    assert old["status"] == "superseded"
    assert (old["replaced_by_notice_id"], old["replaced_by_notice_number"]) == (
        correction["id"],
        correction["notice_number"],
    )
    # Both stay listed; only the correction is in force for the month.
    november = client.get(f"{API}/notices", params={"year": 2026, "month": 11}, headers=HEADERS)
    lotus_notices = {n["id"]: n["status"] for n in november.json() if "lotus" in n["email_to"]}
    assert lotus_notices == {lotus["id"]: "superseded", correction["id"]: "approved"}
    # Generating the month again does not add a notice for Lotus.
    again = client.post(
        f"{API}/notices/generate", json={"period_year": 2026, "period_month": 11}, headers=HEADERS
    )
    assert again.json() == []


# Scenario 3 (decision 8): until accounting approves, the corrected notice cannot be sent.


def test_a_correction_is_sent_only_after_approval(billing) -> None:
    client, lotus = billing
    with Session(client.app.state.engine) as session:
        set_tenant(session, BEBEE)
        channels_service.create_channel_account(
            session,
            BEBEE,
            channel="email",
            external_id="parking@bebee.example",
            display_name="BeBee parking",
            secret_ref=None,
            actor="system",
        )
    box = FakeMailbox()
    client.app.state.mailboxes = lambda account: box
    act_as(client, LAN)
    correction = propose(client, lotus["id"]).json()["correction"]

    blocked = client.post(f"{API}/notices/{correction['id']}/send", headers=HEADERS)
    assert blocked.status_code == 422
    assert "not approved" in blocked.json()["detail"]
    assert box.sent == []

    act_as(client, MINH)
    approve(client, correction["id"])
    sent = client.post(f"{API}/notices/{correction['id']}/send", headers=HEADERS)
    assert sent.status_code == 200, sent.text
    assert sent.json()["status"] == "sent"
    [(_, _, message, _)] = box.sent
    assert message.to == ["ketoan@lotus.example"]
    assert message.subject.startswith("BeBee Space | Payment Request (Revised)")
    assert f"thay thế thông báo {lotus['notice_number']}" in message.body
    # Vietnamese writes thousands with dots, English with commas.
    assert "chênh lệch: -55.000 VND" in message.body
    assert "Tổng cộng: **550.000 VND**" in message.body
    assert "difference: -55,000 VND" in message.body
    assert "Total: **550,000 VND**" in message.body


# Scenario 4: the audit log has the approver and the old and new totals.


def test_approval_is_audited_with_both_totals(billing, monkeypatch) -> None:
    client, lotus = billing
    entries: list[dict] = []
    monkeypatch.setattr(audit, "record", lambda **entry: entries.append(entry))
    act_as(client, MINH)
    correction = propose(client, lotus["id"]).json()["correction"]
    approve(client, correction["id"])
    approved = [e for e in entries if e["action"] == "approve_correction"]
    assert len(approved) == 1
    assert approved[0]["actor"] == "minh"
    assert approved[0]["changes"] == {
        "approver": "minh",
        "replaces_notice_id": approved[0]["changes"]["replaces_notice_id"],
        "old_total": "605000",
        "new_total": "550000",
        "difference": "-55000",
    }
    assert str(approved[0]["changes"]["replaces_notice_id"]) == lotus["id"]
    assert [e["action"] for e in entries] == ["propose_correction", "approve_correction"]


# Rules: self-approval switch (decision 2) and the 2,000,000 VND limit (decision 3).


def test_the_proposer_may_approve_below_the_limit(billing) -> None:
    client, lotus = billing
    act_as(client, MINH)
    correction = propose(client, lotus["id"]).json()
    assert correction["needs_second_approver"] is False
    assert approve(client, correction["correction"]["id"]).status_code == 200


def test_with_self_approval_off_a_second_accountant_approves(billing) -> None:
    client, lotus = billing
    client.app.state.settings.billing_correction_self_approval = False
    act_as(client, MINH)
    correction = propose(client, lotus["id"]).json()
    assert correction["needs_second_approver"] is True
    refused = approve(client, correction["correction"]["id"])
    assert refused.status_code == 422
    assert "second accounting user" in refused.json()["detail"]
    act_as(client, HOA)
    assert approve(client, correction["correction"]["id"]).status_code == 200


def test_a_change_of_two_million_or_more_needs_a_second_approver(billing) -> None:
    client, lotus = billing
    # The wrong line says 2,300,000 + VAT: the correction lowers the total by 2,255,000.
    make_wrong(client, lotus["id"], Decimal("2300000"))
    act_as(client, MINH)
    correction = propose(client, lotus["id"]).json()
    assert Decimal(correction["difference"]) == Decimal("-2255000")
    assert correction["needs_second_approver"] is True
    refused = approve(client, correction["correction"]["id"])
    assert refused.status_code == 422
    assert "2,255,000 VND" in refused.json()["detail"]
    act_as(client, HOA)
    assert approve(client, correction["correction"]["id"]).status_code == 200


# AC 3: the reply with the corrected amount is drafted (decision 8).


def test_the_reply_is_drafted_with_the_corrected_amount(billing) -> None:
    client, lotus = billing
    act_as(client, LAN)
    proposed = propose(client, lotus["id"]).json()
    vi, en = proposed["reply_drafts"]  # Lotus's language is not set: Vietnamese first
    assert (vi["language"], en["language"]) == ("vi", "en")
    assert lotus["notice_number"] in vi["body"] and lotus["notice_number"] in en["body"]
    # Vietnamese writes thousands with dots, English with commas.
    for text in ("605.000 VND", "550.000 VND", "-55.000 VND"):
        assert text in vi["body"]
    for text in ("605,000 VND", "550,000 VND", "-55,000 VND"):
        assert text in en["body"]
    assert "đang duyệt" in vi["body"] and "is approving" in en["body"]
    act_as(client, MINH)
    approved = approve(client, proposed["correction"]["id"]).json()
    assert proposed["correction"]["notice_number"] in approved["reply_drafts"][1]["body"]
    assert "approved the corrected notice" in approved["reply_drafts"][1]["body"]


def test_a_correction_is_read_back_from_the_original(billing) -> None:
    client, lotus = billing
    none_yet = client.get(f"{API}/notices/{lotus['id']}/correction", headers=HEADERS)
    assert none_yet.status_code == 404
    propose(client, lotus["id"])
    found = client.get(f"{API}/notices/{lotus['id']}/correction", headers=HEADERS)
    assert found.status_code == 200
    assert found.json()["original"]["id"] == lotus["id"]
    by_number = client.get(
        f"{API}/notices", params={"notice_number": lotus["notice_number"]}, headers=HEADERS
    )
    assert [n["id"] for n in by_number.json()] == [lotus["id"]]
