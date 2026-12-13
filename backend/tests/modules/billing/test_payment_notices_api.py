"""Payment notices (US-20, #61): the list view, held notices, sending again and the batch.

Seed (BeBee), November 2026: Acme holds C1-001, C1-002 (cars) and S1-001, S1-004 (scooters)
and has two notice addresses; Lotus holds S1-002, S1-003 (scooters) and has one. They run on
SQLite and, with TEST_DATABASE_URL, on PostgreSQL.
"""

from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from deeco.core.tenancy import set_tenant
from deeco.modules.channels import service as channels_service
from deeco.modules.channels.adapters import SendError, SendRateLimited
from deeco.modules.channels.adapters.fake import FakeMailbox
from deeco.modules.parking import seed as parking_seed

BEBEE = parking_seed.BEBEE_TENANT_ID
HEADERS = {"X-Tenant-Id": str(BEBEE)}
API = "/api/v1/billing"
NOVEMBER = {"period_year": 2026, "period_month": 11}
SCOOTER_RATES = [("scooter", "full_month", 250000), ("scooter", "half_month", 125000)]
CAR_RATES = [("car", "full_month", 1200000), ("car", "half_month", 600000)]


def set_rates(client: TestClient, rates) -> None:
    for vehicle_type, unit, amount in rates:
        response = client.put(
            f"{API}/rate-cards",
            json={"vehicle_type": vehicle_type, "billing_unit": unit, "amount": amount},
            headers=HEADERS,
        )
        assert response.status_code == 200, response.text


@pytest.fixture
def seeded(client: TestClient) -> TestClient:
    with Session(client.app.state.engine) as session:
        parking_seed.seed(session)
    return client


@pytest.fixture
def priced(seeded: TestClient) -> TestClient:
    """Every rate card is set."""
    set_rates(seeded, SCOOTER_RATES + CAR_RATES)
    return seeded


@pytest.fixture
def mailbox(seeded: TestClient) -> FakeMailbox:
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


def generate(client: TestClient) -> list[dict]:
    response = client.post(f"{API}/notices/generate", json=NOVEMBER, headers=HEADERS)
    assert response.status_code == 201, response.text
    return response.json()


def notices(client: TestClient) -> dict[str, dict]:
    """November's notices by company name."""
    response = client.get(f"{API}/notices", params={"year": 2026, "month": 11}, headers=HEADERS)
    assert response.status_code == 200, response.text
    return {n["company_name"]: n for n in response.json()}


def send_ready(client: TestClient):
    return client.post(f"{API}/notices/send-ready", json=NOVEMBER, headers=HEADERS)


def test_the_list_has_the_company_line_count_and_total(priced: TestClient) -> None:
    generate(priced)
    by_company = notices(priced)
    lotus = next(n for name, n in by_company.items() if "Lotus" in name)
    # Two full-month scooters: 2 x (250,000 + 25,000 VAT).
    assert lotus["line_count"] == 2
    assert Decimal(lotus["total"]) == Decimal(550000)
    assert lotus["missing_rates"] == []
    # The detail says the same.
    detail = priced.get(f"{API}/notices/{lotus['id']}", headers=HEADERS).json()
    assert detail["company_name"] == lotus["company_name"]
    assert Decimal(detail["total"]) == sum(Decimal(line["total"]) for line in detail["lines"])


def test_a_missing_rate_holds_the_notice_until_the_rate_is_set(seeded: TestClient) -> None:
    set_rates(seeded, SCOOTER_RATES)
    generate(seeded)
    acme = next(n for name, n in notices(seeded).items() if "Acme" in name)
    # The car lines have no rate: the notice is held, not made short and sent.
    assert acme["missing_rates"] and all(k.startswith("car_") for k in acme["missing_rates"])
    refused = seeded.post(f"{API}/notices/{acme['id']}/approve", json={}, headers=HEADERS)
    assert refused.status_code == 422
    assert "held" in refused.json()["detail"] and "car" in refused.json()["detail"]

    # Setting the car rate and making the month's notices again completes it, same notice.
    set_rates(seeded, CAR_RATES)
    remade = generate(seeded)
    assert [n["id"] for n in remade] == [acme["id"]]
    again = next(n for name, n in notices(seeded).items() if "Acme" in name)
    assert again["missing_rates"] == [] and again["line_count"] == 4
    assert again["notice_number"] == acme["notice_number"]
    approved = seeded.post(f"{API}/notices/{acme['id']}/approve", json={}, headers=HEADERS)
    assert approved.status_code == 200, approved.text


def test_making_notices_again_corrects_a_draft_from_the_source_data(priced: TestClient) -> None:
    generate(priced)
    lotus = next(n for name, n in notices(priced).items() if "Lotus" in name)
    acme = next(n for name, n in notices(priced).items() if "Acme" in name)
    # A wrong rate is fixed at the source (never by editing a line), then made again.
    set_rates(priced, [("scooter", "full_month", 260000)])
    remade = {n["id"]: n for n in generate(priced)}
    assert lotus["id"] in remade and acme["id"] in remade
    # Two full-month scooters: 2 x (260,000 + 26,000 VAT), same notice and number.
    assert Decimal(remade[lotus["id"]]["total"]) == Decimal(572000)
    assert remade[lotus["id"]]["notice_number"] == lotus["notice_number"]
    # Nothing changed since: nothing is returned.
    assert generate(priced) == []
    # An approved notice is no longer made again.
    priced.post(f"{API}/notices/{lotus['id']}/approve", json={}, headers=HEADERS)
    set_rates(priced, [("scooter", "full_month", 250000)])
    assert lotus["id"] not in {n["id"] for n in generate(priced)}
    after = next(n for name, n in notices(priced).items() if "Lotus" in name)
    assert Decimal(after["total"]) == Decimal(572000)


def test_a_failed_notice_is_sent_again_once(priced: TestClient, mailbox: FakeMailbox) -> None:
    generate(priced)
    lotus = next(n for name, n in notices(priced).items() if "Lotus" in name)
    priced.post(f"{API}/notices/{lotus['id']}/approve", json={}, headers=HEADERS)
    mailbox.fail_next = SendError("refused")
    failed = priced.post(f"{API}/notices/{lotus['id']}/send", headers=HEADERS)
    assert failed.status_code == 200 and failed.json()["status"] == "failed"
    assert mailbox.sent == []

    resent = priced.post(f"{API}/notices/{lotus['id']}/send", headers=HEADERS)
    assert resent.status_code == 200 and resent.json()["status"] == "sent"
    assert resent.json()["failed_reason"] is None
    # A sent notice is not sent a second time.
    twice = priced.post(f"{API}/notices/{lotus['id']}/send", headers=HEADERS)
    assert twice.status_code == 422
    assert len(mailbox.sent) == 1


def test_send_ready_approves_and_sends_every_ready_notice(
    priced: TestClient, mailbox: FakeMailbox
) -> None:
    generate(priced)
    response = send_ready(priced)
    assert response.status_code == 200, response.text
    result = response.json()
    assert len(result["sent"]) == 2 and result["failed"] == []
    assert all(n["status"] == "sent" and n["approved_by"] for n in result["sent"])
    assert (result["held"], result["no_email"], result["left_over"]) == (0, 0, 0)
    assert result["stopped_reason"] is None
    assert result["quota"]["sent_last_24h"] == 2
    assert len(mailbox.sent) == 2
    # Nothing is ready any more: a second batch sends nothing.
    assert send_ready(priced).json()["sent"] == []
    assert len(mailbox.sent) == 2


def test_send_ready_stops_at_the_daily_limit(priced: TestClient, mailbox: FakeMailbox) -> None:
    priced.app.state.settings.billing_daily_send_limit = 1
    generate(priced)
    quota = priced.get(f"{API}/notices/send-quota", headers=HEADERS).json()
    assert quota == {"limit": 1, "sent_last_24h": 0, "remaining": 1}

    first = send_ready(priced).json()
    assert len(first["sent"]) == 1 and first["left_over"] == 1
    assert "daily limit" in first["stopped_reason"]
    assert first["quota"]["remaining"] == 0
    # The next batch within 24 hours sends nothing more.
    second = send_ready(priced).json()
    assert second["sent"] == [] and second["left_over"] == 1
    assert len(mailbox.sent) == 1


def test_send_ready_leaves_held_notices_and_stops_when_gmail_refuses(
    seeded: TestClient, mailbox: FakeMailbox
) -> None:
    set_rates(seeded, SCOOTER_RATES)
    generate(seeded)
    # Acme is held (no car rate); Gmail refuses the first send.
    mailbox.fail_next = SendRateLimited()
    result = send_ready(seeded).json()
    assert result["held"] == 1
    assert result["sent"] == [] and len(result["failed"]) == 1
    assert "Gmail" in result["stopped_reason"]
    by_company = notices(seeded)
    assert next(n for name, n in by_company.items() if "Acme" in name)["status"] == "draft"
    # The failed one goes out with the next batch.
    retry = send_ready(seeded).json()
    assert len(retry["sent"]) == 1 and retry["held"] == 1


def test_send_ready_needs_a_mailbox(priced: TestClient) -> None:
    generate(priced)
    response = send_ready(priced)
    assert response.status_code == 422
    assert "mailbox" in response.json()["detail"]
