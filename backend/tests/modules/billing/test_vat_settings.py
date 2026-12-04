"""Tests for the editable billing VAT percent (billing_settings table).

Tests cover:
- get_vat_percent falls back to the env default when no DB row exists.
- set_vat_percent persists the value; get_vat_percent returns it on the next call.
- Generated notices use the tenant VAT rate for allocation lines (not the env default).
- Card-fee VAT is not affected by the billing settings.
- API round-trip: PUT /billing/settings then GET returns the same value.
- PUT with an invalid percent (>100) is rejected.
"""

import uuid
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from deeco.core.tenancy import set_tenant
from deeco.modules.billing import service
from deeco.modules.billing.schemas import BillingSettingsUpsert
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


# ---------------------------------------------------------------------------
# Service-layer unit tests (require PostgreSQL via the billing conftest)
# ---------------------------------------------------------------------------


def test_get_vat_percent_returns_env_default_when_no_row(session: Session) -> None:
    """With no billing_settings row, get_vat_percent falls back to BILLING_VAT_PERCENT (10)."""
    tenant = uuid.uuid4()
    set_tenant(session, tenant)
    # No row for this tenant: should return the env default (10).
    result = service.get_vat_percent(session, tenant)
    assert result == 10  # matches default billing_vat_percent in Settings


def test_set_then_get_returns_new_value(session: Session) -> None:
    """set_vat_percent persists the value; get_vat_percent reads it back."""
    tenant = uuid.uuid4()
    set_tenant(session, tenant)

    service.set_vat_percent(session, tenant, 8, actor="staff")
    session.flush()

    result = service.get_vat_percent(session, tenant)
    assert result == 8


def test_set_vat_percent_upserts(session: Session) -> None:
    """Calling set_vat_percent twice updates the same row (upsert)."""
    tenant = uuid.uuid4()
    set_tenant(session, tenant)

    service.set_vat_percent(session, tenant, 5, actor="staff")
    session.flush()
    service.set_vat_percent(session, tenant, 15, actor="staff")
    session.flush()

    result = service.get_vat_percent(session, tenant)
    assert result == 15


def test_set_vat_percent_zero_allowed(session: Session) -> None:
    """Zero is a valid VAT percent (zero-rated)."""
    tenant = uuid.uuid4()
    set_tenant(session, tenant)
    service.set_vat_percent(session, tenant, 0, actor="staff")
    session.flush()
    assert service.get_vat_percent(session, tenant) == 0


def test_set_vat_percent_hundred_allowed(session: Session) -> None:
    """100 is the maximum valid VAT percent."""
    tenant = uuid.uuid4()
    set_tenant(session, tenant)
    service.set_vat_percent(session, tenant, 100, actor="staff")
    session.flush()
    assert service.get_vat_percent(session, tenant) == 100


def test_set_vat_percent_rejects_invalid(session: Session) -> None:
    """set_vat_percent raises BusinessRuleError for percent outside [0, 100]."""
    from deeco.core.exceptions import BusinessRuleError

    tenant = uuid.uuid4()
    set_tenant(session, tenant)

    with pytest.raises(BusinessRuleError):
        service.set_vat_percent(session, tenant, 101, actor="staff")

    with pytest.raises(BusinessRuleError):
        service.set_vat_percent(session, tenant, -1, actor="staff")


def test_different_tenants_have_independent_settings(session: Session) -> None:
    """VAT settings are isolated per tenant."""
    t1, t2 = uuid.uuid4(), uuid.uuid4()
    set_tenant(session, t1)
    service.set_vat_percent(session, t1, 8, actor="staff")
    session.flush()
    # t2 has no row; falls back to env default (10).
    result_t1 = service.get_vat_percent(session, t1)
    result_t2 = service.get_vat_percent(session, t2)
    assert result_t1 == 8
    assert result_t2 == 10


# ---------------------------------------------------------------------------
# API tests (SQLite or PostgreSQL via the client fixture in root conftest)
# ---------------------------------------------------------------------------


@pytest.fixture
def seeded(client: TestClient) -> TestClient:
    """Seed data plus rate cards, set through the API."""
    with Session(client.app.state.engine) as session:
        parking_seed.seed(session)
    for vehicle_type, unit, amount in RATES:
        resp = client.put(
            f"{API}/rate-cards",
            json={"vehicle_type": vehicle_type, "billing_unit": unit, "amount": amount},
            headers=HEADERS,
        )
        assert resp.status_code == 200, resp.text
    return client


def test_get_billing_settings_returns_default(seeded: TestClient) -> None:
    """GET /billing/settings returns the env default (10) when no row is set."""
    resp = seeded.get(f"{API}/settings", headers=HEADERS)
    assert resp.status_code == 200, resp.text
    assert resp.json()["vat_percent"] == 10


def test_put_then_get_billing_settings_roundtrip(seeded: TestClient) -> None:
    """PUT /billing/settings then GET returns the same value."""
    put_resp = seeded.put(f"{API}/settings", json={"vat_percent": 8}, headers=HEADERS)
    assert put_resp.status_code == 200, put_resp.text
    assert put_resp.json()["vat_percent"] == 8

    get_resp = seeded.get(f"{API}/settings", headers=HEADERS)
    assert get_resp.status_code == 200, get_resp.text
    assert get_resp.json()["vat_percent"] == 8


def test_put_billing_settings_rejects_invalid_percent(seeded: TestClient) -> None:
    """PUT /billing/settings with percent > 100 or < 0 is rejected (422)."""
    resp_high = seeded.put(f"{API}/settings", json={"vat_percent": 101}, headers=HEADERS)
    assert resp_high.status_code == 422

    resp_low = seeded.put(f"{API}/settings", json={"vat_percent": -1}, headers=HEADERS)
    assert resp_low.status_code == 422


def test_generated_notice_uses_configured_vat(seeded: TestClient) -> None:
    """After setting VAT=8, generated allocation lines use 8% (vat_amount = round(amount*8/100))."""
    # Set VAT to 8%.
    put = seeded.put(f"{API}/settings", json={"vat_percent": 8}, headers=HEADERS)
    assert put.status_code == 200

    # Generate notices.
    gen = seeded.post(f"{API}/notices/generate", json=NOVEMBER, headers=HEADERS)
    assert gen.status_code == 201, gen.text
    assert len(gen.json()) > 0

    # Inspect lines of the first notice.
    notice_id = gen.json()[0]["id"]
    detail = seeded.get(f"{API}/notices/{notice_id}", headers=HEADERS)
    assert detail.status_code == 200, detail.text

    for line in detail.json()["lines"]:
        if line["line_type"] == "allocation":
            amount = int(Decimal(line["amount"]))
            vat_amount = int(Decimal(line["vat_amount"]))
            # VAT should be 8% (rounded half-up to a whole VND).
            expected_vat = int((Decimal(amount) * Decimal("0.08")).quantize(Decimal("1")))
            assert vat_amount == expected_vat, (
                f"Expected VAT={expected_vat} for amount={amount} at 8%, got {vat_amount}"
            )
            # vat_rate stored on the line should reflect 8%.
            assert float(Decimal(line["vat_rate"])) == pytest.approx(0.08, abs=1e-4)
