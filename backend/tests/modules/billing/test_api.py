"""Billing API smoke tests (US-20, US-13): every route answers through the real app.

These cover the three faults that made every billing route fail: the tenant read from the
staff user, the notice recipients read from a company field that does not exist, and the
send route's mailbox lookup and send result. They run on SQLite and, with
TEST_DATABASE_URL, on PostgreSQL.

Seed (BeBee), November 2026: Acme holds C1-001, C1-002 (cars) and S1-001, S1-004 (scooters)
and has two notice addresses; Lotus holds S1-002, S1-003 (scooters) and has one.
"""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from deeco.core.tenancy import set_tenant
from deeco.modules.channels import service as channels_service
from deeco.modules.channels.adapters.fake import FakeMailbox
from deeco.modules.parking import seed as parking_seed

BEBEE = parking_seed.BEBEE_TENANT_ID
HEADERS = {"X-Tenant-Id": str(BEBEE)}
API = "/api/v1/billing"
NOVEMBER = {"period_year": 2026, "period_month": 11}
RATES = [
    ("scooter", "full_month", 250000),
    ("scooter", "half_month", 125000),
    ("car", "full_month", 1200000),
    ("car", "half_month", 600000),
]


@pytest.fixture
def seeded(client: TestClient) -> TestClient:
    """Seed data plus the rate cards, set through the API."""
    with Session(client.app.state.engine) as session:
        parking_seed.seed(session)
    for vehicle_type, unit, amount in RATES:
        response = client.put(
            f"{API}/rate-cards",
            json={"vehicle_type": vehicle_type, "billing_unit": unit, "amount": amount},
            headers=HEADERS,
        )
        assert response.status_code == 200, response.text
    return client


@pytest.fixture
def mailbox(seeded: TestClient) -> FakeMailbox:
    """BeBee's parking mailbox, answered by an in-memory mailbox."""
    with Session(seeded.app.state.engine) as session:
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
    seeded.app.state.mailboxes = lambda account: box
    return box


def generate(client: TestClient):
    return client.post(f"{API}/notices/generate", json=NOVEMBER, headers=HEADERS)


def notice_of(client: TestClient, email_fragment: str) -> dict:
    """The November notice whose recipients contain `email_fragment`."""
    notices = client.get(f"{API}/notices", params={"year": 2026, "month": 11}, headers=HEADERS)
    return next(n for n in notices.json() if email_fragment in (n["email_to"] or ""))


def test_rate_cards_are_listed(seeded: TestClient) -> None:
    response = seeded.get(f"{API}/rate-cards", headers=HEADERS)
    assert response.status_code == 200
    assert {(r["vehicle_type"], r["billing_unit"]) for r in response.json()} == {
        (v, u) for v, u, _ in RATES
    }


def test_generate_makes_one_notice_per_company_with_all_its_addresses(seeded: TestClient) -> None:
    response = generate(seeded)
    assert response.status_code == 201, response.text
    recipients = sorted(n["email_to"] for n in response.json())
    # Orchid holds no space in November, so it gets no notice.
    assert recipients == ["ketoan@acme.example, vanphong@acme.example", "ketoan@lotus.example"]
    assert all(n["status"] == "draft" for n in response.json())
    # Generating again adds nothing: one notice per company and month.
    again = generate(seeded)
    assert again.status_code == 201 and again.json() == []


def test_notice_detail_and_recheck(seeded: TestClient) -> None:
    generate(seeded)
    lotus = notice_of(seeded, "lotus")
    detail = seeded.get(f"{API}/notices/{lotus['id']}", headers=HEADERS)
    assert detail.status_code == 200
    lines = detail.json()["lines"]
    assert [(line["vehicle_type"], line["billing_unit"]) for line in lines] == [
        ("scooter", "full_month"),
        ("scooter", "full_month"),
    ]
    recheck = seeded.get(f"{API}/notices/{lotus['id']}/recheck", headers=HEADERS)
    assert recheck.status_code == 200
    assert recheck.json()["outcome"] == "correct"


def test_approve_then_send_to_every_address(seeded: TestClient, mailbox: FakeMailbox) -> None:
    generate(seeded)
    acme = notice_of(seeded, "acme")
    approved = seeded.post(f"{API}/notices/{acme['id']}/approve", json={}, headers=HEADERS)
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "approved" and approved.json()["approved_by"]

    sent = seeded.post(f"{API}/notices/{acme['id']}/send", headers=HEADERS)
    assert sent.status_code == 200, sent.text
    assert sent.json()["status"] == "sent" and sent.json()["sent_at"]
    # One email, to both of Acme's notice addresses.
    [(_, kind, message, _)] = mailbox.sent
    assert kind == "new"
    assert message.to == ["ketoan@acme.example", "vanphong@acme.example"]
    assert message.subject.startswith("BeBee Space | Payment Request")


def test_send_needs_an_approved_notice_and_a_mailbox(seeded: TestClient) -> None:
    generate(seeded)
    lotus = notice_of(seeded, "lotus")
    # No mailbox configured for the tenant: refused with the reason, nothing sent.
    seeded.post(f"{API}/notices/{lotus['id']}/approve", json={}, headers=HEADERS)
    no_mailbox = seeded.post(f"{API}/notices/{lotus['id']}/send", headers=HEADERS)
    assert no_mailbox.status_code == 422
    assert "mailbox" in no_mailbox.json()["detail"]


def test_a_draft_cannot_be_sent(seeded: TestClient, mailbox: FakeMailbox) -> None:
    generate(seeded)
    lotus = notice_of(seeded, "lotus")
    response = seeded.post(f"{API}/notices/{lotus['id']}/send", headers=HEADERS)
    assert response.status_code == 422
    assert mailbox.sent == []
