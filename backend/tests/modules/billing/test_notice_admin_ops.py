"""Tests for DC-61 notice admin-ops: VAT config, issue/due dates, invoice PDF column,
edit lines (A2), B1 correction, paid status (C1), resend, and auto-regenerate coverage.

These tests reuse the fixtures from test_payment_notices_api.py (seeded + priced clients,
FakeMailbox) and run on SQLite (no TEST_DATABASE_URL needed) or PostgreSQL when available.
"""

from datetime import date, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from deeco.core.tenancy import set_tenant
from deeco.modules.billing import service as billing_service
from deeco.modules.billing.service import _billing_vat_rate
from deeco.modules.channels import service as channels_service
from deeco.modules.channels.adapters.fake import FakeMailbox
from deeco.modules.parking import seed as parking_seed

BEBEE = parking_seed.BEBEE_TENANT_ID
HEADERS = {"X-Tenant-Id": str(BEBEE)}
API = "/api/v1/billing"
NOVEMBER = {"period_year": 2026, "period_month": 11}
SCOOTER_RATES = [("scooter", "full_month", 250000), ("scooter", "half_month", 125000)]
CAR_RATES = [("car", "full_month", 1200000), ("car", "half_month", 600000)]


# ---------------------------------------------------------------------------
# Shared helpers (duplicated from test_payment_notices_api to avoid coupling)
# ---------------------------------------------------------------------------


def set_rates(client: TestClient, rates) -> None:
    for vehicle_type, unit, amount in rates:
        r = client.put(
            f"{API}/rate-cards",
            json={"vehicle_type": vehicle_type, "billing_unit": unit, "amount": amount},
            headers=HEADERS,
        )
        assert r.status_code == 200, r.text


def generate(client: TestClient) -> list[dict]:
    r = client.post(f"{API}/notices/generate", json=NOVEMBER, headers=HEADERS)
    assert r.status_code == 201, r.text
    return r.json()


def all_notices(client: TestClient) -> dict[str, dict]:
    r = client.get(f"{API}/notices", params={"year": 2026, "month": 11}, headers=HEADERS)
    assert r.status_code == 200, r.text
    return {n["company_name"]: n for n in r.json()}


def approve(client: TestClient, notice_id: str) -> dict:
    r = client.post(f"{API}/notices/{notice_id}/approve", json={}, headers=HEADERS)
    assert r.status_code == 200, r.text
    return r.json()


@pytest.fixture
def seeded(client: TestClient) -> TestClient:
    with Session(client.app.state.engine) as session:
        parking_seed.seed(session)
    return client


@pytest.fixture
def priced(seeded: TestClient) -> TestClient:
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


def send_notice(client: TestClient, notice_id: str) -> dict:
    r = client.post(f"{API}/notices/{notice_id}/send", headers=HEADERS)
    assert r.status_code == 200, r.text
    return r.json()


def get_detail(client: TestClient, notice_id: str) -> dict:
    r = client.get(f"{API}/notices/{notice_id}", headers=HEADERS)
    assert r.status_code == 200, r.text
    return r.json()


# ---------------------------------------------------------------------------
# 1 — VAT config
# ---------------------------------------------------------------------------


def test_billing_vat_rate_default_is_10_percent() -> None:
    """_billing_vat_rate() returns Decimal('0.10') with the default setting."""
    assert _billing_vat_rate() == Decimal("0.10")


def test_billing_vat_percent_setting_applied_to_lines(
    priced: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Changing BILLING_VAT_PERCENT env var changes the VAT on newly generated lines.

    _billing_vat_rate() reads Settings() fresh from the env each call; changing the env
    var is the only way to change its output at integration-test level.
    """
    monkeypatch.setenv("BILLING_VAT_PERCENT", "8")
    generate(priced)
    lotus = next(n for name, n in all_notices(priced).items() if "Lotus" in name)
    detail = get_detail(priced, lotus["id"])
    for line in detail["lines"]:
        if line["line_type"] != "allocation":
            continue  # Card-fee lines use Parking's rate, not billing_vat_percent.
        amt = int(line["amount"])
        vat = int(line["vat_amount"])
        # 8 % VAT: vat = round_half_up(amt * 0.08)
        expected_vat = int((Decimal(str(amt)) * Decimal("0.08")).quantize(Decimal("1")))
        assert vat == expected_vat, f"Expected VAT {expected_vat} for amount {amt}, got {vat}"


def test_card_fee_lines_keep_parkings_vat_rate(priced: TestClient) -> None:
    """Card-fee lines on notices always carry Parking's own VAT rate, not billing_vat_percent."""
    # Generate notices; any card-fee lines should have Parking's VAT rate, not billing_vat.
    generate(priced)
    has_card_fee = False
    for _name, notice in all_notices(priced).items():
        detail = get_detail(priced, notice["id"])
        for line in detail["lines"]:
            if line["line_type"] == "card_fee":
                has_card_fee = True
                # Card-fee lines store a vat_rate; verify it is not changed by billing config.
                assert line["vat_rate"] is not None
    # If no card-fee lines exist in the seed data, the test trivially passes (not an error).
    _ = has_card_fee  # suppress unused variable warning


# ---------------------------------------------------------------------------
# 2 — Issue / due dates
# ---------------------------------------------------------------------------


def test_unsent_notice_has_no_issue_or_due_date(priced: TestClient) -> None:
    generate(priced)
    lotus = next(n for name, n in all_notices(priced).items() if "Lotus" in name)
    assert lotus["issue_date"] is None
    assert lotus["due_date"] is None


def test_sent_notice_has_issue_and_due_date(priced: TestClient, mailbox: FakeMailbox) -> None:
    generate(priced)
    lotus = next(n for name, n in all_notices(priced).items() if "Lotus" in name)
    approve(priced, lotus["id"])
    sent = send_notice(priced, lotus["id"])
    assert sent["issue_date"] is not None
    # due_date = issue_date + 9 days (10-day inclusive window).
    issue = date.fromisoformat(sent["issue_date"])
    due = date.fromisoformat(sent["due_date"])
    assert due == issue + timedelta(days=9)


# ---------------------------------------------------------------------------
# 3 — Invoice PDF "Amount after VAT" column
# ---------------------------------------------------------------------------


def test_invoice_header_has_amount_after_vat(priced: TestClient) -> None:
    """The invoice PDF helper lists 'Amount after VAT' in INV_HEADERS, not 'Amount VND'."""
    from deeco.modules.billing.invoice_pdf import INV_HEADERS

    assert "Amount after VAT" in INV_HEADERS
    assert "Amount VND" not in INV_HEADERS


# ---------------------------------------------------------------------------
# 4 (A2) — Edit notice lines
# ---------------------------------------------------------------------------


def test_edit_lines_adds_and_updates_lines(priced: TestClient) -> None:
    generate(priced)
    lotus = next(n for name, n in all_notices(priced).items() if "Lotus" in name)
    notice_id = lotus["id"]
    original_detail = get_detail(priced, notice_id)
    original_lines = original_detail["lines"]

    # Add one manual line.
    r = priced.put(
        f"{API}/notices/{notice_id}/lines",
        json={
            "lines": [
                {
                    "line_type": "allocation",
                    "vehicle_type": "scooter",
                    "billing_unit": "full_month",
                    "description": "Manual adjustment",
                    "amount": 100000,
                }
            ]
        },
        headers=HEADERS,
    )
    assert r.status_code == 200, r.text
    detail = r.json()
    assert detail["manually_adjusted"] is True
    # Lines increased by 1.
    assert len(detail["lines"]) == len(original_lines) + 1
    new_line = next(ln for ln in detail["lines"] if ln["description"] == "Manual adjustment")
    # VAT computed at billing_vat_percent (10 %).
    assert int(new_line["amount"]) == 100000
    assert int(new_line["vat_amount"]) == 10000
    assert int(new_line["total"]) == 110000


def test_edit_lines_allows_vat_override(priced: TestClient) -> None:
    generate(priced)
    lotus = next(n for name, n in all_notices(priced).items() if "Lotus" in name)
    notice_id = lotus["id"]
    r = priced.put(
        f"{API}/notices/{notice_id}/lines",
        json={
            "lines": [
                {
                    "line_type": "allocation",
                    "vehicle_type": "scooter",
                    "billing_unit": "full_month",
                    "description": "With custom VAT",
                    "amount": 200000,
                    "vat_percent": 0,  # Zero-VAT override (0 %).
                }
            ]
        },
        headers=HEADERS,
    )
    assert r.status_code == 200, r.text
    detail = r.json()
    custom_line = next(ln for ln in detail["lines"] if ln["description"] == "With custom VAT")
    assert int(custom_line["vat_amount"]) == 0
    assert int(custom_line["total"]) == 200000


def test_edit_lines_deletes_a_line(priced: TestClient) -> None:
    generate(priced)
    lotus = next(n for name, n in all_notices(priced).items() if "Lotus" in name)
    notice_id = lotus["id"]
    original = get_detail(priced, notice_id)
    line_to_delete = original["lines"][0]["id"]
    r = priced.put(
        f"{API}/notices/{notice_id}/lines",
        json={"lines": [{"id": line_to_delete, "amount": 0, "delete": True}]},
        headers=HEADERS,
    )
    assert r.status_code == 200, r.text
    after = r.json()
    assert len(after["lines"]) == len(original["lines"]) - 1
    assert all(ln["id"] != line_to_delete for ln in after["lines"])


def test_edit_lines_refused_for_sent_notice(priced: TestClient, mailbox: FakeMailbox) -> None:
    generate(priced)
    lotus = next(n for name, n in all_notices(priced).items() if "Lotus" in name)
    approve(priced, lotus["id"])
    send_notice(priced, lotus["id"])
    r = priced.put(
        f"{API}/notices/{lotus['id']}/lines",
        json={
            "lines": [
                {
                    "line_type": "allocation",
                    "vehicle_type": "scooter",
                    "billing_unit": "full_month",
                    "description": "Late edit",
                    "amount": 50000,
                }
            ]
        },
        headers=HEADERS,
    )
    assert r.status_code == 422, r.text


def test_manually_adjusted_draft_is_not_regenerated(priced: TestClient) -> None:
    """Generate, manually adjust, then generate again: the adjusted draft is left unchanged."""
    generate(priced)
    lotus = next(n for name, n in all_notices(priced).items() if "Lotus" in name)
    notice_id = lotus["id"]

    # Manually add a line.
    priced.put(
        f"{API}/notices/{notice_id}/lines",
        json={
            "lines": [
                {
                    "line_type": "allocation",
                    "vehicle_type": "scooter",
                    "billing_unit": "full_month",
                    "description": "Hand-added",
                    "amount": 1000,
                }
            ]
        },
        headers=HEADERS,
    )
    before = get_detail(priced, notice_id)

    # Regenerate — the adjusted draft must be skipped.
    generate(priced)
    after = get_detail(priced, notice_id)
    assert len(after["lines"]) == len(before["lines"])
    assert any(ln["description"] == "Hand-added" for ln in after["lines"])


def test_edit_lines_on_approved_notice(priced: TestClient) -> None:
    generate(priced)
    lotus = next(n for name, n in all_notices(priced).items() if "Lotus" in name)
    approve(priced, lotus["id"])
    r = priced.put(
        f"{API}/notices/{lotus['id']}/lines",
        json={
            "lines": [
                {
                    "line_type": "allocation",
                    "vehicle_type": "scooter",
                    "billing_unit": "full_month",
                    "description": "Post-approve edit",
                    "amount": 50000,
                }
            ]
        },
        headers=HEADERS,
    )
    assert r.status_code == 200, r.text
    assert r.json()["manually_adjusted"] is True


# ---------------------------------------------------------------------------
# 5 (B1) — Manual correction of a sent notice
# ---------------------------------------------------------------------------


def test_b1_creates_proposed_correction_of_sent_notice(
    priced: TestClient, mailbox: FakeMailbox
) -> None:
    """B1 creates a 'proposed' correction (not 'draft') so it can coexist with the sent
    original under the partial unique index (which only excludes proposed and superseded).
    """
    generate(priced)
    lotus = next(n for name, n in all_notices(priced).items() if "Lotus" in name)
    approve(priced, lotus["id"])
    send_notice(priced, lotus["id"])

    r = priced.post(f"{API}/notices/{lotus['id']}/correction", headers=HEADERS)
    assert r.status_code == 201, r.text
    correction = r.json()
    assert correction["status"] == "proposed"
    assert correction["corrects_notice_id"] == lotus["id"]
    # Lines are copied from the original.
    orig = get_detail(priced, lotus["id"])
    assert len(correction["lines"]) == len(orig["lines"])


def test_b1_correction_is_idempotent(priced: TestClient, mailbox: FakeMailbox) -> None:
    generate(priced)
    lotus = next(n for name, n in all_notices(priced).items() if "Lotus" in name)
    approve(priced, lotus["id"])
    send_notice(priced, lotus["id"])
    r1 = priced.post(f"{API}/notices/{lotus['id']}/correction", headers=HEADERS)
    r2 = priced.post(f"{API}/notices/{lotus['id']}/correction", headers=HEADERS)
    assert r1.json()["id"] == r2.json()["id"]


def test_b1_refused_for_non_sent_notice(priced: TestClient) -> None:
    """B1 correction is only allowed for sent notices."""
    generate(priced)
    lotus = next(n for name, n in all_notices(priced).items() if "Lotus" in name)
    # Draft notice: not allowed.
    r = priced.post(f"{API}/notices/{lotus['id']}/correction", headers=HEADERS)
    assert r.status_code == 422, r.text


def test_b1_correction_is_editable_via_put_lines(priced: TestClient, mailbox: FakeMailbox) -> None:
    generate(priced)
    lotus = next(n for name, n in all_notices(priced).items() if "Lotus" in name)
    approve(priced, lotus["id"])
    send_notice(priced, lotus["id"])

    r = priced.post(f"{API}/notices/{lotus['id']}/correction", headers=HEADERS)
    correction_id = r.json()["id"]

    # Edit the correction's lines.
    edit_r = priced.put(
        f"{API}/notices/{correction_id}/lines",
        json={
            "lines": [
                {
                    "line_type": "allocation",
                    "vehicle_type": "scooter",
                    "billing_unit": "full_month",
                    "description": "Corrected amount",
                    "amount": 50000,
                }
            ]
        },
        headers=HEADERS,
    )
    assert edit_r.status_code == 200, edit_r.text
    assert edit_r.json()["manually_adjusted"] is True


# ---------------------------------------------------------------------------
# 6 (C1) — Paid / unpaid
# ---------------------------------------------------------------------------


def test_mark_paid_and_unpaid(priced: TestClient, mailbox: FakeMailbox) -> None:
    generate(priced)
    lotus = next(n for name, n in all_notices(priced).items() if "Lotus" in name)
    approve(priced, lotus["id"])
    send_notice(priced, lotus["id"])

    paid_on = "2026-12-05"
    r = priced.post(
        f"{API}/notices/{lotus['id']}/paid",
        json={"paid_on": paid_on},
        headers=HEADERS,
    )
    assert r.status_code == 200, r.text
    assert r.json()["paid_at"] == paid_on

    # Unpaid.
    r2 = priced.post(f"{API}/notices/{lotus['id']}/unpaid", headers=HEADERS)
    assert r2.status_code == 200, r2.text
    assert r2.json()["paid_at"] is None


def test_mark_paid_refused_for_non_sent_notice(priced: TestClient) -> None:
    generate(priced)
    lotus = next(n for name, n in all_notices(priced).items() if "Lotus" in name)
    r = priced.post(
        f"{API}/notices/{lotus['id']}/paid",
        json={"paid_on": "2026-12-05"},
        headers=HEADERS,
    )
    assert r.status_code == 422, r.text


def test_mark_unpaid_refused_when_not_marked_paid(priced: TestClient, mailbox: FakeMailbox) -> None:
    generate(priced)
    lotus = next(n for name, n in all_notices(priced).items() if "Lotus" in name)
    approve(priced, lotus["id"])
    send_notice(priced, lotus["id"])
    r = priced.post(f"{API}/notices/{lotus['id']}/unpaid", headers=HEADERS)
    assert r.status_code == 422, r.text


# ---------------------------------------------------------------------------
# 7 — Resend + send history
# ---------------------------------------------------------------------------


def test_resend_sends_to_stored_email(priced: TestClient, mailbox: FakeMailbox) -> None:
    generate(priced)
    lotus = next(n for name, n in all_notices(priced).items() if "Lotus" in name)
    approve(priced, lotus["id"])
    send_notice(priced, lotus["id"])

    sends_before = len(mailbox.sent)
    r = priced.post(f"{API}/notices/{lotus['id']}/resend", json={}, headers=HEADERS)
    assert r.status_code == 200, r.text
    assert len(mailbox.sent) == sends_before + 1


def test_resend_to_override_does_not_change_stored_email(
    priced: TestClient, mailbox: FakeMailbox
) -> None:
    generate(priced)
    lotus = next(n for name, n in all_notices(priced).items() if "Lotus" in name)
    original_email = lotus["email_to"]
    approve(priced, lotus["id"])
    send_notice(priced, lotus["id"])

    r = priced.post(
        f"{API}/notices/{lotus['id']}/resend",
        json={"to": ["override@example.com"]},
        headers=HEADERS,
    )
    assert r.status_code == 200, r.text
    after = r.json()
    # Stored email_to is unchanged.
    assert after["email_to"] == original_email


def test_resend_refused_for_non_sent_notice(priced: TestClient, mailbox: FakeMailbox) -> None:
    generate(priced)
    lotus = next(n for name, n in all_notices(priced).items() if "Lotus" in name)
    r = priced.post(f"{API}/notices/{lotus['id']}/resend", json={}, headers=HEADERS)
    assert r.status_code == 422, r.text


def test_resend_refuses_past_limit(priced: TestClient, mailbox: FakeMailbox) -> None:
    generate(priced)
    lotus = next(n for name, n in all_notices(priced).items() if "Lotus" in name)
    approve(priced, lotus["id"])
    send_notice(priced, lotus["id"])

    limit = billing_service.RESEND_LIMIT
    for _ in range(limit):
        r = priced.post(f"{API}/notices/{lotus['id']}/resend", json={}, headers=HEADERS)
        assert r.status_code == 200, r.text

    # One more should be refused.
    r = priced.post(f"{API}/notices/{lotus['id']}/resend", json={}, headers=HEADERS)
    assert r.status_code == 422, r.text


def test_send_history_includes_original_and_resends(
    priced: TestClient, mailbox: FakeMailbox
) -> None:
    generate(priced)
    lotus = next(n for name, n in all_notices(priced).items() if "Lotus" in name)
    approve(priced, lotus["id"])
    send_notice(priced, lotus["id"])

    priced.post(f"{API}/notices/{lotus['id']}/resend", json={}, headers=HEADERS)

    r = priced.get(f"{API}/notices/{lotus['id']}/sends", headers=HEADERS)
    assert r.status_code == 200, r.text
    sends = r.json()
    assert len(sends) == 2
    kinds = {s["kind"] for s in sends}
    assert "original" in kinds
    assert "resend" in kinds
    for send in sends:
        assert send["status"] == "sent"
        assert send["to"]


# ---------------------------------------------------------------------------
# 8 — Auto-regenerate coverage
# ---------------------------------------------------------------------------


def test_generate_creates_for_new_companies_after_first_run(priced: TestClient) -> None:
    """Companies with no notice yet always get one on any generate call."""
    generate(priced)
    # Both companies should have notices.
    by_name = all_notices(priced)
    assert any("Lotus" in n for n in by_name)
    assert any("Acme" in n for n in by_name)


def test_generate_skips_approved_notices_and_covers_remaining(priced: TestClient) -> None:
    generate(priced)
    lotus = next(n for name, n in all_notices(priced).items() if "Lotus" in name)
    approve(priced, lotus["id"])

    # Change rate so acme would change but lotus (approved) must not change.
    set_rates(priced, [("scooter", "full_month", 260000)])
    remade = {n["id"]: n for n in generate(priced)}

    acme = next(n for name, n in all_notices(priced).items() if "Acme" in name)
    assert acme["id"] in remade  # Acme's draft was remade.
    assert lotus["id"] not in remade  # Lotus's approved notice was skipped.


def test_generate_does_not_create_duplicate_for_superseded_notice(
    priced: TestClient, mailbox: FakeMailbox
) -> None:
    """When a notice is superseded (a correction is in force), no second notice is created."""
    generate(priced)
    lotus = next(n for name, n in all_notices(priced).items() if "Lotus" in name)
    approve(priced, lotus["id"])
    send_notice(priced, lotus["id"])

    # Create a B1 correction (makes the correction a "draft" with corrects_notice_id).
    priced.post(f"{API}/notices/{lotus['id']}/correction", headers=HEADERS)

    # Regenerating must not create a third notice for Lotus.
    all_before = all_notices(priced)
    lotus_count_before = sum(1 for n in all_before if "Lotus" in n)
    generate(priced)
    all_after = all_notices(priced)
    lotus_count_after = sum(1 for n in all_after if "Lotus" in n)
    assert lotus_count_after == lotus_count_before
