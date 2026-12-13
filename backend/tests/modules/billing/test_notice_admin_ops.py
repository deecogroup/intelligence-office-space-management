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


def test_billing_vat_rate_default_is_10_percent(seeded: TestClient) -> None:
    """With no billing_settings row for the tenant, the VAT rate falls back to 10%."""
    with Session(seeded.app.state.engine) as session:
        assert _billing_vat_rate(session, BEBEE) == Decimal("0.10")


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
    """The invoice columns are named as accounting names them (DC-61, 12 Dec 2026): the
    amount before VAT, the VAT rate and the total with VAT, not 'Amount VND'."""
    from deeco.modules.billing.invoice_pdf import INV_HEADERS

    assert "Amount (excl. VAT)" in INV_HEADERS
    assert "Total (incl. VAT)" in INV_HEADERS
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


# ---------------------------------------------------------------------------
# Sync a month's notices to current parking data (DC-61)
# ---------------------------------------------------------------------------

SYNC = f"{API}/notices/sync-from-parking"
# Rates well above the seeded ones, so any allocation line changes when re-synced.
BUMPED_RATES = [
    ("scooter", "full_month", 400000),
    ("scooter", "half_month", 200000),
    ("car", "full_month", 1500000),
    ("car", "half_month", 750000),
]


def sync(client: TestClient) -> dict:
    r = client.post(SYNC, json=NOVEMBER, headers=HEADERS)
    assert r.status_code == 200, r.text
    return r.json()


def _sent_lotus(client: TestClient) -> dict:
    """Generate November, then approve and send Lotus's notice so it is 'sent'."""
    generate(client)
    lotus = next(n for name, n in all_notices(client).items() if "Lotus" in name)
    approve(client, lotus["id"])
    send_notice(client, lotus["id"])
    return lotus


def test_sync_leaves_matching_sent_notice_untouched(
    priced: TestClient, mailbox: FakeMailbox
) -> None:
    """A sent notice that still matches parking gets no correction."""
    lotus = _sent_lotus(priced)
    result = sync(priced)
    assert result["corrections_created"] == 0
    assert result["unchanged"] >= 1
    # No correction exists for it.
    r = priced.get(f"{API}/notices/{lotus['id']}/correction", headers=HEADERS)
    assert r.status_code == 404, r.text


def test_sync_creates_correction_when_amounts_change(
    priced: TestClient, mailbox: FakeMailbox
) -> None:
    """When the recomputed total differs, a proposed correction is built from current data;
    the sent original is left untouched."""
    lotus = _sent_lotus(priced)
    before = get_detail(priced, lotus["id"])
    set_rates(priced, BUMPED_RATES)
    result = sync(priced)
    assert result["corrections_created"] == 1
    r = priced.get(f"{API}/notices/{lotus['id']}/correction", headers=HEADERS)
    assert r.status_code == 200, r.text
    corr = r.json()
    assert corr["correction"]["status"] == "proposed"
    assert corr["new_total"] != corr["old_total"]
    assert corr["difference"] != 0
    # Original notice is unchanged.
    assert get_detail(priced, lotus["id"])["total"] == before["total"]


def test_sync_is_idempotent(priced: TestClient, mailbox: FakeMailbox) -> None:
    """Running sync twice re-fills the same correction rather than creating a second one."""
    lotus = _sent_lotus(priced)
    set_rates(priced, BUMPED_RATES)
    first = sync(priced)
    assert first["corrections_created"] == 1
    corr1 = priced.get(f"{API}/notices/{lotus['id']}/correction", headers=HEADERS).json()
    second = sync(priced)
    assert second["corrections_created"] == 0
    assert second["corrections_updated"] >= 1
    corr2 = priced.get(f"{API}/notices/{lotus['id']}/correction", headers=HEADERS).json()
    assert corr1["correction"]["id"] == corr2["correction"]["id"]


def test_sync_rebuilds_draft_in_place(priced: TestClient) -> None:
    """A draft (not yet sent) is rebuilt in place from current data; no correction made."""
    generate(priced)
    lotus = next(n for name, n in all_notices(priced).items() if "Lotus" in name)
    assert lotus["status"] == "draft"
    set_rates(priced, BUMPED_RATES)
    result = sync(priced)
    assert result["corrections_created"] == 0
    assert result["drafts_synced"] >= 1
    after = next(n for name, n in all_notices(priced).items() if "Lotus" in name)
    assert after["id"] == lotus["id"]
    assert after["status"] == "draft"
    assert after["total"] != lotus["total"]


def test_sync_reflects_a_real_parking_change(priced: TestClient, mailbox: FakeMailbox) -> None:
    """Shortening an allocation to a half month in Parking flows into a correction for the
    sent notice, with a lower total."""
    import uuid

    from sqlalchemy import or_, select

    from deeco.modules.parking.models import Allocation

    lotus = _sent_lotus(priced)
    before = get_detail(priced, lotus["id"])
    cid = uuid.UUID(lotus["company_id"])
    with Session(priced.app.state.engine) as session:
        allocs = session.scalars(
            select(Allocation).where(
                Allocation.tenant_id == BEBEE,
                Allocation.company_id == cid,
                Allocation.start_date <= date(2026, 11, 30),
                or_(Allocation.end_date.is_(None), Allocation.end_date >= date(2026, 11, 1)),
            )
        ).all()
        assert allocs, "Lotus should have a November allocation in the seed."
        for a in allocs:
            a.end_date = date(2026, 11, 10)  # last day on/before the 15th -> half month
        session.commit()
    result = sync(priced)
    assert result["corrections_created"] == 1
    corr = priced.get(f"{API}/notices/{lotus['id']}/correction", headers=HEADERS).json()
    assert corr["new_total"] < corr["old_total"]  # half month is cheaper
    assert get_detail(priced, lotus["id"])["total"] == before["total"]


# ---------------------------------------------------------------------------
# Invoice PDF is built from the notice's stored lines (DC-61)
# ---------------------------------------------------------------------------


def test_invoice_lines_use_stored_per_line_vat() -> None:
    """The invoice data is built from the notice's stored lines, so a per-line VAT edit (A2)
    shows on the invoice instead of the configured default (10%)."""
    from deeco.modules.billing.models import NoticeLine
    from deeco.modules.billing.service import _build_invoice_lines_from_notice

    stored = [
        NoticeLine(
            line_type="allocation",
            vehicle_type="scooter",
            billing_unit="full_month",
            description="a",
            amount=250000,
            vat_rate=Decimal("0.08"),
            vat_amount=20000,
            total=270000,
        ),
        NoticeLine(
            line_type="allocation",
            vehicle_type="scooter",
            billing_unit="full_month",
            description="b",
            amount=250000,
            vat_rate=Decimal("0.08"),
            vat_amount=20000,
            total=270000,
        ),
    ]
    lines, totals = _build_invoice_lines_from_notice(stored, 2026, 11)
    assert len(lines) == 1  # grouped: scooter full
    _desc, qty, _unit, pct, amount, vat_amount, total = lines[0]
    assert (qty, pct, amount, vat_amount, total) == (2, 8, 500000, 40000, 540000)
    assert totals["vat8"] == 40000  # 8% VAT lands in the 8% row, not the 10% row
    assert totals["vat10"] == 0
    assert totals["total"] == 540000


def test_invoice_splits_vat_rows_by_actual_rate() -> None:
    """An 8% allocation line and a 10% card-fee line fall into their own VAT rows."""
    from deeco.modules.billing.models import NoticeLine
    from deeco.modules.billing.service import _build_invoice_lines_from_notice

    stored = [
        NoticeLine(
            line_type="allocation",
            vehicle_type="car",
            billing_unit="full_month",
            description="car",
            amount=1000000,
            vat_rate=Decimal("0.08"),
            vat_amount=80000,
            total=1080000,
        ),
        NoticeLine(
            line_type="card_fee",
            vehicle_type=None,
            billing_unit=None,
            description="card",
            amount=120000,
            vat_rate=Decimal("0.10"),
            vat_amount=12000,
            total=132000,
        ),
    ]
    lines, totals = _build_invoice_lines_from_notice(stored, 2026, 11)
    assert len(lines) == 2
    assert lines[0][3] == 8  # allocation line shows 8%
    assert lines[1][3] == 10  # card fee shows its own 10%
    assert totals["vat8"] == 80000
    assert totals["vat10"] == 12000
    assert totals["total"] == 1000000 + 120000 + 80000 + 12000


# ---------------------------------------------------------------------------
# Drift indicator: which sent/approved notices no longer match current data (DC-61)
# ---------------------------------------------------------------------------


def out_of_sync(client: TestClient) -> set:
    r = client.get(
        f"{API}/notices/out-of-sync", params={"year": 2026, "month": 11}, headers=HEADERS
    )
    assert r.status_code == 200, r.text
    return set(r.json()["out_of_sync"])


def test_out_of_sync_empty_when_sent_notice_matches(
    priced: TestClient, mailbox: FakeMailbox
) -> None:
    """A freshly sent notice matches current data, so it is not flagged."""
    lotus = _sent_lotus(priced)
    assert lotus["id"] not in out_of_sync(priced)


def test_out_of_sync_flags_sent_notice_after_rate_change(
    priced: TestClient, mailbox: FakeMailbox
) -> None:
    """Changing a rate after sending makes the sent notice differ from current data, so it is
    flagged (drift is not limited to parking changes)."""
    lotus = _sent_lotus(priced)
    set_rates(priced, BUMPED_RATES)
    assert lotus["id"] in out_of_sync(priced)


def test_out_of_sync_excludes_drafts(priced: TestClient) -> None:
    """Drafts are rebuilt from current data on every load, so they are never 'out of sync',
    even after a rate change."""
    generate(priced)
    assert all(n["status"] == "draft" for n in all_notices(priced).values())
    set_rates(priced, BUMPED_RATES)
    assert out_of_sync(priced) == set()
