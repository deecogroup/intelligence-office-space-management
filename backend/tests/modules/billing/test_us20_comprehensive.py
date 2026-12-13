"""Comprehensive US-20 tests: payment notices end-to-end.

Covers every acceptance criterion, the tasks list and additional edge cases.
Runs on SQLite (default) and PostgreSQL (TEST_DATABASE_URL).

Seed: BeBee, November 2026 — Acme has 2 cars + 2 scooters; Lotus has 2 scooters.
"""

import uuid
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

import deeco.modules.parking.service as parking_service
from deeco.core.tenancy import set_tenant
from deeco.modules.billing import service as billing_service
from deeco.modules.billing.models import Notice
from deeco.modules.billing.service import _build_notice_email, calculate_line, fee_basis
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
ALL_RATES = SCOOTER_RATES + CAR_RATES


def _set_rates(client: TestClient, rates) -> None:
    for vehicle_type, unit, amount in rates:
        r = client.put(
            f"{API}/rate-cards",
            json={"vehicle_type": vehicle_type, "billing_unit": unit, "amount": amount},
            headers=HEADERS,
        )
        assert r.status_code == 200, r.text


@pytest.fixture
def seeded(client: TestClient) -> TestClient:
    with Session(client.app.state.engine) as session:
        parking_seed.seed(session)
    return client


@pytest.fixture
def priced(seeded: TestClient) -> TestClient:
    _set_rates(seeded, ALL_RATES)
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


def _generate(client: TestClient) -> list[dict]:
    r = client.post(f"{API}/notices/generate", json=NOVEMBER, headers=HEADERS)
    assert r.status_code == 201, r.text
    return r.json()


def _notices(client: TestClient) -> dict[str, dict]:
    r = client.get(f"{API}/notices", params={"year": 2026, "month": 11}, headers=HEADERS)
    assert r.status_code == 200
    return {n["company_name"]: n for n in r.json()}


def _detail(client: TestClient, notice_id: str) -> dict:
    r = client.get(f"{API}/notices/{notice_id}", headers=HEADERS)
    assert r.status_code == 200
    return r.json()


# =========================================================================
# AC-1: Notice calculated from allocations + rate card, full/half month rule
# =========================================================================


class TestAC1_Calculation:
    def test_each_company_gets_one_notice_with_correct_line_count(self, priced: TestClient):
        _generate(priced)
        by_company = _notices(priced)
        acme = next(n for name, n in by_company.items() if "Acme" in name)
        lotus = next(n for name, n in by_company.items() if "Lotus" in name)
        assert acme["line_count"] == 4
        assert lotus["line_count"] == 2

    def test_scooter_full_month_line_amounts(self, priced: TestClient):
        _generate(priced)
        lotus = next(n for name, n in _notices(priced).items() if "Lotus" in name)
        detail = _detail(priced, lotus["id"])
        scooter_lines = [
            ln
            for ln in detail["lines"]
            if ln["vehicle_type"] == "scooter" and ln["billing_unit"] == "full_month"
        ]
        for line in scooter_lines:
            assert Decimal(line["amount"]) == Decimal(250000)
            assert Decimal(line["vat_amount"]) == Decimal(25000)
            assert Decimal(line["total"]) == Decimal(275000)

    def test_car_full_month_line_amounts(self, priced: TestClient):
        _generate(priced)
        acme = next(n for name, n in _notices(priced).items() if "Acme" in name)
        detail = _detail(priced, acme["id"])
        car_lines = [
            ln
            for ln in detail["lines"]
            if ln["vehicle_type"] == "car" and ln["billing_unit"] == "full_month"
        ]
        for line in car_lines:
            assert Decimal(line["amount"]) == Decimal(1200000)
            assert Decimal(line["vat_amount"]) == Decimal(120000)
            assert Decimal(line["total"]) == Decimal(1320000)

    def test_total_equals_sum_of_lines(self, priced: TestClient):
        _generate(priced)
        for _, notice in _notices(priced).items():
            detail = _detail(priced, notice["id"])
            line_sum = sum(Decimal(ln["total"]) for ln in detail["lines"])
            assert Decimal(notice["total"]) == line_sum


# =========================================================================
# AC-2: Snapshot stored; amounts whole VND
# =========================================================================


class TestAC2_SnapshotAndWholeVND:
    def test_snapshot_stores_rate_card_values(self, priced: TestClient):
        _generate(priced)
        lotus = next(n for name, n in _notices(priced).items() if "Lotus" in name)
        detail = _detail(priced, lotus["id"])
        snapshot = detail["input_snapshot"]
        assert "rates" in snapshot
        assert snapshot["rates"]["scooter_full_month"] == "250000"

    def test_snapshot_records_missing_rates(self, seeded: TestClient):
        _set_rates(seeded, SCOOTER_RATES)
        _generate(seeded)
        acme = next(n for name, n in _notices(seeded).items() if "Acme" in name)
        detail = _detail(seeded, acme["id"])
        assert "missing_rates" in detail["input_snapshot"]
        assert any("car" in r for r in detail["input_snapshot"]["missing_rates"])

    def test_all_amounts_are_whole_vnd(self, priced: TestClient):
        _generate(priced)
        for _, notice in _notices(priced).items():
            detail = _detail(priced, notice["id"])
            for line in detail["lines"]:
                assert Decimal(line["amount"]) == Decimal(line["amount"]).to_integral_value()
                vat = Decimal(line["vat_amount"])
                assert vat == vat.to_integral_value()
                assert Decimal(line["total"]) == Decimal(line["total"]).to_integral_value()

    def test_vat_rounding_half_up(self):
        _, vat, _ = calculate_line(Decimal("33335"))
        assert vat == Decimal("3334")
        _, vat, _ = calculate_line(Decimal("33334"))
        assert vat == Decimal("3333")


# =========================================================================
# AC-3: Staff review and approve before sending
# =========================================================================


class TestAC3_ReviewAndApprove:
    def test_draft_cannot_be_sent_directly(self, priced: TestClient, mailbox: FakeMailbox):
        _generate(priced)
        lotus = next(n for name, n in _notices(priced).items() if "Lotus" in name)
        r = priced.post(f"{API}/notices/{lotus['id']}/send", headers=HEADERS)
        assert r.status_code == 422
        assert mailbox.sent == []

    def test_approve_sets_status_and_approved_by(self, priced: TestClient):
        _generate(priced)
        lotus = next(n for name, n in _notices(priced).items() if "Lotus" in name)
        r = priced.post(f"{API}/notices/{lotus['id']}/approve", json={}, headers=HEADERS)
        assert r.status_code == 200
        assert r.json()["status"] == "approved"
        assert r.json()["approved_by"] is not None
        assert r.json()["approved_at"] is not None

    def test_held_notice_cannot_be_approved(self, seeded: TestClient):
        _set_rates(seeded, SCOOTER_RATES)
        _generate(seeded)
        acme = next(n for name, n in _notices(seeded).items() if "Acme" in name)
        assert acme["missing_rates"]
        r = seeded.post(f"{API}/notices/{acme['id']}/approve", json={}, headers=HEADERS)
        assert r.status_code == 422
        assert "held" in r.json()["detail"]

    def test_approve_with_email_override(self, priced: TestClient):
        _generate(priced)
        lotus = next(n for name, n in _notices(priced).items() if "Lotus" in name)
        r = priced.post(
            f"{API}/notices/{lotus['id']}/approve",
            json={"email_to": "override@lotus.example"},
            headers=HEADERS,
        )
        assert r.status_code == 200
        assert r.json()["email_to"] == "override@lotus.example"


# =========================================================================
# AC-4: Notices sent by email, batch within daily limit, customer language
# =========================================================================


class TestAC4_EmailAndBatching:
    def test_send_delivers_email_to_all_company_addresses(
        self, priced: TestClient, mailbox: FakeMailbox
    ):
        _generate(priced)
        acme = next(n for name, n in _notices(priced).items() if "Acme" in name)
        priced.post(f"{API}/notices/{acme['id']}/approve", json={}, headers=HEADERS)
        r = priced.post(f"{API}/notices/{acme['id']}/send", headers=HEADERS)
        assert r.status_code == 200
        assert r.json()["status"] == "sent"
        [(_, _, msg, _)] = mailbox.sent
        assert "ketoan@acme.example" in msg.to
        assert "vanphong@acme.example" in msg.to

    def test_email_subject_is_payment_request(self, priced: TestClient, mailbox: FakeMailbox):
        _generate(priced)
        lotus = next(n for name, n in _notices(priced).items() if "Lotus" in name)
        priced.post(f"{API}/notices/{lotus['id']}/approve", json={}, headers=HEADERS)
        priced.post(f"{API}/notices/{lotus['id']}/send", headers=HEADERS)
        [(_, _, msg, _)] = mailbox.sent
        assert msg.subject.startswith("BeBee Space | Payment Request")

    def test_email_body_contains_vietnamese_and_english(
        self, priced: TestClient, mailbox: FakeMailbox
    ):
        _generate(priced)
        lotus = next(n for name, n in _notices(priced).items() if "Lotus" in name)
        priced.post(f"{API}/notices/{lotus['id']}/approve", json={}, headers=HEADERS)
        priced.post(f"{API}/notices/{lotus['id']}/send", headers=HEADERS)
        [(_, _, msg, _)] = mailbox.sent
        assert "Kính gửi Quý Công ty" in msg.body  # Vietnamese greeting
        assert "parking fee request" in msg.body  # English block

    def test_email_is_short_and_points_to_pdf(self, priced: TestClient, mailbox: FakeMailbox):
        """The email is a short notice: a greeting, the total and a pointer to the attached
        PDF. The per-vehicle breakdown lives in the PDF, not repeated in the body."""
        _generate(priced)
        lotus = next(n for name, n in _notices(priced).items() if "Lotus" in name)
        priced.post(f"{API}/notices/{lotus['id']}/approve", json={}, headers=HEADERS)
        priced.post(f"{API}/notices/{lotus['id']}/send", headers=HEADERS)
        [(_, _, msg, _)] = mailbox.sent
        assert "PDF đính kèm" in msg.body
        assert "attached PDF" in msg.body
        assert "Tổng cộng:" in msg.body
        # No per-line breakdown in the body — it is in the PDF.
        assert "nguyên tháng" not in msg.body and "full month" not in msg.body

    def test_send_ready_respects_daily_limit(self, priced: TestClient, mailbox: FakeMailbox):
        priced.app.state.settings.billing_daily_send_limit = 1
        _generate(priced)
        r = priced.post(f"{API}/notices/send-ready", json=NOVEMBER, headers=HEADERS)
        result = r.json()
        assert len(result["sent"]) == 1
        assert result["left_over"] == 1
        assert "daily limit" in result["stopped_reason"]
        assert result["quota"]["remaining"] == 0

    def test_send_ready_no_mailbox_returns_422(self, priced: TestClient):
        _generate(priced)
        r = priced.post(f"{API}/notices/send-ready", json=NOVEMBER, headers=HEADERS)
        assert r.status_code == 422
        assert "mailbox" in r.json()["detail"]

    def test_send_quota_reports_remaining(self, priced: TestClient, mailbox: FakeMailbox):
        _generate(priced)
        quota_before = priced.get(f"{API}/notices/send-quota", headers=HEADERS).json()
        assert quota_before["sent_last_24h"] == 0
        assert quota_before["remaining"] == quota_before["limit"]
        priced.post(f"{API}/notices/send-ready", json=NOVEMBER, headers=HEADERS)
        quota_after = priced.get(f"{API}/notices/send-quota", headers=HEADERS).json()
        assert quota_after["sent_last_24h"] == 2
        assert quota_after["remaining"] == quota_after["limit"] - 2


# =========================================================================
# AC-5: Each notice shows sent or failed
# =========================================================================


class TestAC5_SentOrFailed:
    def test_sent_notice_has_sent_at(self, priced: TestClient, mailbox: FakeMailbox):
        _generate(priced)
        lotus = next(n for name, n in _notices(priced).items() if "Lotus" in name)
        priced.post(f"{API}/notices/{lotus['id']}/approve", json={}, headers=HEADERS)
        r = priced.post(f"{API}/notices/{lotus['id']}/send", headers=HEADERS)
        assert r.json()["status"] == "sent"
        assert r.json()["sent_at"] is not None

    def test_failed_notice_has_failed_reason(self, priced: TestClient, mailbox: FakeMailbox):
        _generate(priced)
        lotus = next(n for name, n in _notices(priced).items() if "Lotus" in name)
        priced.post(f"{API}/notices/{lotus['id']}/approve", json={}, headers=HEADERS)
        mailbox.fail_next = SendError("SMTP error 550")
        r = priced.post(f"{API}/notices/{lotus['id']}/send", headers=HEADERS)
        assert r.json()["status"] == "failed"
        assert r.json()["failed_reason"] is not None

    def test_failed_notice_can_be_sent_again(self, priced: TestClient, mailbox: FakeMailbox):
        _generate(priced)
        lotus = next(n for name, n in _notices(priced).items() if "Lotus" in name)
        priced.post(f"{API}/notices/{lotus['id']}/approve", json={}, headers=HEADERS)
        mailbox.fail_next = SendError("refused")
        priced.post(f"{API}/notices/{lotus['id']}/send", headers=HEADERS)
        r = priced.post(f"{API}/notices/{lotus['id']}/send", headers=HEADERS)
        assert r.json()["status"] == "sent"
        assert r.json()["failed_reason"] is None

    def test_sent_notice_cannot_be_sent_twice(self, priced: TestClient, mailbox: FakeMailbox):
        _generate(priced)
        lotus = next(n for name, n in _notices(priced).items() if "Lotus" in name)
        priced.post(f"{API}/notices/{lotus['id']}/approve", json={}, headers=HEADERS)
        priced.post(f"{API}/notices/{lotus['id']}/send", headers=HEADERS)
        r = priced.post(f"{API}/notices/{lotus['id']}/send", headers=HEADERS)
        assert r.status_code == 422
        assert len(mailbox.sent) == 1


# =========================================================================
# AC-6: Each line shows fee basis, amount, 10% VAT, total
# =========================================================================


class TestAC6_LineDetail:
    def test_each_allocation_line_has_vehicle_type_and_billing_unit(self, priced: TestClient):
        _generate(priced)
        for _, notice in _notices(priced).items():
            detail = _detail(priced, notice["id"])
            for line in detail["lines"]:
                if line["line_type"] == "allocation":
                    assert line["vehicle_type"] in ("car", "scooter")
                    assert line["billing_unit"] in ("full_month", "half_month")

    def test_vat_rate_is_10_percent(self, priced: TestClient):
        _generate(priced)
        for _, notice in _notices(priced).items():
            detail = _detail(priced, notice["id"])
            for line in detail["lines"]:
                assert Decimal(line["vat_rate"]) == Decimal("0.1000")

    def test_line_total_equals_amount_plus_vat(self, priced: TestClient):
        _generate(priced)
        for _, notice in _notices(priced).items():
            detail = _detail(priced, notice["id"])
            for line in detail["lines"]:
                assert Decimal(line["total"]) == Decimal(line["amount"]) + Decimal(
                    line["vat_amount"]
                )


# =========================================================================
# AC-7: Export in BeBee's template (tested in test_export.py, additional here)
# =========================================================================


class TestAC7_Export:
    def test_export_requires_year_and_month(self, priced: TestClient):
        r = priced.get(f"{API}/notices/export", headers=HEADERS)
        assert r.status_code == 422

    def test_export_can_filter_by_company(self, priced: TestClient):
        from io import BytesIO

        from openpyxl import load_workbook

        _generate(priced)
        acme = next(n for name, n in _notices(priced).items() if "Acme" in name)
        company_id = acme["company_id"]

        r = priced.get(
            f"{API}/notices/export",
            params={"year": 2026, "month": 11, "company_id": company_id},
            headers=HEADERS,
        )
        assert r.status_code == 200
        wb = load_workbook(BytesIO(r.content), read_only=True, data_only=True)
        ws = wb.worksheets[0]
        rows = [list(row) for row in ws.iter_rows(values_only=True)]
        data_rows = [r for r in rows[4:] if r[0] and str(r[0]).isdigit()]
        companies = {r[1] for r in data_rows}
        assert len(companies) <= 1
        wb.close()


# =========================================================================
# AC-8: Card fee lines mirror Parking's card-replacement row (120,000 + 10% VAT)
# =========================================================================


class TestAC8_CardFeeLines:
    def test_card_fee_line_uses_parking_fee_with_vat(self, priced: TestClient, monkeypatch):
        """The card fee line takes Parking's computed fee, VAT and total (120,000 + 12,000 VAT
        = 132,000), so the notice and the card replacement never disagree."""
        _generate(priced)
        lotus = next(n for name, n in _notices(priced).items() if "Lotus" in name)
        company_id = _detail(priced, lotus["id"])["company_id"]

        fee = SimpleNamespace(
            company_id=uuid.UUID(company_id),
            fee_amount=120000,
            vat_rate_percent=10,
            vat_amount=12000,
            total_amount=132000,
            old_card_code="C1-001",
            new_card_code="C1-002",
        )
        monkeypatch.setattr(parking_service, "list_card_fee_lines", lambda *a, **k: [fee])

        _generate(priced)  # rebuild the draft from source data; now includes the card fee
        lines = _detail(priced, lotus["id"])["lines"]
        card_lines = [ln for ln in lines if ln["line_type"] == "card_fee"]
        assert len(card_lines) == 1
        line = card_lines[0]
        assert Decimal(line["amount"]) == Decimal("120000")
        assert Decimal(line["vat_amount"]) == Decimal("12000")  # 10% VAT, as Parking computed
        assert Decimal(line["total"]) == Decimal("132000")


# =========================================================================
# Additional: notice number, idempotency, filters, rate card management
# =========================================================================


class TestNoticeNumber:
    def test_notices_have_sequential_numbers(self, priced: TestClient):
        _generate(priced)
        all_notices = list(_notices(priced).values())
        numbers = [n["notice_number"] for n in all_notices]
        assert all(n is not None for n in numbers)
        assert len(set(numbers)) == len(numbers)

    def test_notice_number_contains_period(self, priced: TestClient):
        _generate(priced)
        for _, notice in _notices(priced).items():
            num = notice["notice_number"]
            assert "2026" in num
            assert "11" in num


class TestIdempotency:
    def test_generate_twice_returns_empty_second_time(self, priced: TestClient):
        first = _generate(priced)
        assert len(first) > 0
        second = _generate(priced)
        assert second == []

    def test_generate_twice_keeps_same_notice_ids(self, priced: TestClient):
        first_ids = {n["id"] for n in _generate(priced)}
        _generate(priced)
        current_ids = {n["id"] for n in _notices(priced).values()}
        assert first_ids == current_ids

    def test_approved_notice_not_remade(self, priced: TestClient):
        _generate(priced)
        lotus = next(n for name, n in _notices(priced).items() if "Lotus" in name)
        priced.post(f"{API}/notices/{lotus['id']}/approve", json={}, headers=HEADERS)
        _set_rates(priced, [("scooter", "full_month", 999999)])
        remade = _generate(priced)
        remade_ids = {n["id"] for n in remade}
        assert lotus["id"] not in remade_ids

    def test_sent_notice_not_remade(self, priced: TestClient, mailbox: FakeMailbox):
        _generate(priced)
        lotus = next(n for name, n in _notices(priced).items() if "Lotus" in name)
        priced.post(f"{API}/notices/{lotus['id']}/approve", json={}, headers=HEADERS)
        priced.post(f"{API}/notices/{lotus['id']}/send", headers=HEADERS)
        _set_rates(priced, [("scooter", "full_month", 999999)])
        remade = _generate(priced)
        remade_ids = {n["id"] for n in remade}
        assert lotus["id"] not in remade_ids


class TestDraftRemake:
    def test_draft_is_updated_when_rate_changes(self, priced: TestClient):
        _generate(priced)
        lotus = next(n for name, n in _notices(priced).items() if "Lotus" in name)
        old_total = Decimal(lotus["total"])
        _set_rates(priced, [("scooter", "full_month", 260000)])
        remade = _generate(priced)
        assert any(n["id"] == lotus["id"] for n in remade)
        new_lotus = next(n for name, n in _notices(priced).items() if "Lotus" in name)
        assert Decimal(new_lotus["total"]) != old_total

    def test_draft_keeps_same_notice_number_after_remake(self, priced: TestClient):
        _generate(priced)
        lotus = next(n for name, n in _notices(priced).items() if "Lotus" in name)
        old_number = lotus["notice_number"]
        _set_rates(priced, [("scooter", "full_month", 260000)])
        _generate(priced)
        new_lotus = next(n for name, n in _notices(priced).items() if "Lotus" in name)
        assert new_lotus["notice_number"] == old_number


class TestHeldNotice:
    def test_missing_rate_holds_the_notice(self, seeded: TestClient):
        _set_rates(seeded, SCOOTER_RATES)
        _generate(seeded)
        acme = next(n for name, n in _notices(seeded).items() if "Acme" in name)
        assert len(acme["missing_rates"]) > 0
        assert all("car" in r for r in acme["missing_rates"])

    def test_held_notice_unblocked_after_rate_set(self, seeded: TestClient):
        _set_rates(seeded, SCOOTER_RATES)
        _generate(seeded)
        _set_rates(seeded, CAR_RATES)
        _generate(seeded)
        acme = next(n for name, n in _notices(seeded).items() if "Acme" in name)
        assert acme["missing_rates"] == []
        assert acme["line_count"] == 4

    def test_send_ready_skips_held_notices(self, seeded: TestClient, mailbox: FakeMailbox):
        _set_rates(seeded, SCOOTER_RATES)
        _generate(seeded)
        r = seeded.post(f"{API}/notices/send-ready", json=NOVEMBER, headers=HEADERS)
        result = r.json()
        assert result["held"] == 1
        sent_names = [n["company_name"] for n in result["sent"]]
        assert all("Acme" not in name for name in sent_names)


class TestListFilters:
    def test_filter_by_status(self, priced: TestClient):
        _generate(priced)
        r = priced.get(
            f"{API}/notices", params={"year": 2026, "month": 11, "status": "draft"}, headers=HEADERS
        )
        assert r.status_code == 200
        assert all(n["status"] == "draft" for n in r.json())

    def test_filter_by_company(self, priced: TestClient):
        _generate(priced)
        all_notices = list(_notices(priced).values())
        company_id = all_notices[0]["company_id"]
        r = priced.get(
            f"{API}/notices",
            params={"year": 2026, "month": 11, "company_id": company_id},
            headers=HEADERS,
        )
        assert r.status_code == 200
        assert all(n["company_id"] == company_id for n in r.json())

    def test_filter_by_notice_number(self, priced: TestClient):
        _generate(priced)
        all_notices = list(_notices(priced).values())
        number = all_notices[0]["notice_number"]
        r = priced.get(f"{API}/notices", params={"notice_number": number}, headers=HEADERS)
        assert r.status_code == 200
        assert len(r.json()) == 1
        assert r.json()[0]["notice_number"] == number

    def test_filter_returns_empty_for_wrong_month(self, priced: TestClient):
        _generate(priced)
        r = priced.get(f"{API}/notices", params={"year": 2020, "month": 1}, headers=HEADERS)
        assert r.status_code == 200
        assert r.json() == []


class TestRateCardManagement:
    def test_list_rate_cards(self, priced: TestClient):
        r = priced.get(f"{API}/rate-cards", headers=HEADERS)
        assert r.status_code == 200
        rates = r.json()
        assert len(rates) == 4
        combos = {(rc["vehicle_type"], rc["billing_unit"]) for rc in rates}
        assert combos == {
            ("scooter", "full_month"),
            ("scooter", "half_month"),
            ("car", "full_month"),
            ("car", "half_month"),
        }

    def test_upsert_updates_existing_rate(self, priced: TestClient):
        r = priced.put(
            f"{API}/rate-cards",
            json={"vehicle_type": "scooter", "billing_unit": "full_month", "amount": 300000},
            headers=HEADERS,
        )
        assert r.status_code == 200
        assert Decimal(r.json()["amount"]) == Decimal(300000)
        rates = priced.get(f"{API}/rate-cards", headers=HEADERS).json()
        scooter_full = next(
            rc
            for rc in rates
            if rc["vehicle_type"] == "scooter" and rc["billing_unit"] == "full_month"
        )
        assert Decimal(scooter_full["amount"]) == Decimal(300000)
        assert len(rates) == 4

    def test_rate_card_requires_auth(self, seeded: TestClient):
        r = seeded.get(f"{API}/rate-cards")
        assert r.status_code in (401, 422)


class TestNoEmailCompany:
    def test_company_without_email_in_send_ready(self, priced: TestClient, mailbox: FakeMailbox):
        _generate(priced)
        r = priced.post(f"{API}/notices/send-ready", json=NOVEMBER, headers=HEADERS)
        result = r.json()
        total_handled = (
            len(result["sent"]) + len(result["failed"]) + result["no_email"] + result["held"]
        )
        assert total_handled >= 2


class TestGmailRateLimit:
    def test_rate_limit_stops_sending_with_reason(self, priced: TestClient, mailbox: FakeMailbox):
        _generate(priced)
        mailbox.fail_next = SendRateLimited()
        r = priced.post(f"{API}/notices/send-ready", json=NOVEMBER, headers=HEADERS)
        result = r.json()
        assert result["sent"] == []
        assert len(result["failed"]) > 0
        assert "Gmail" in result["stopped_reason"]


# =========================================================================
# Half-month rule — additional edge cases beyond test_fee_basis.py
# =========================================================================


class TestFeeBasisEdgeCases:
    def test_start_day_1_full_month(self):
        assert fee_basis(date(2026, 11, 1), date(2026, 11, 1), None) == "full"

    def test_start_day_14_full_month(self):
        assert fee_basis(date(2026, 11, 1), date(2026, 11, 14), None) == "full"

    def test_start_day_15_half_month(self):
        assert fee_basis(date(2026, 11, 1), date(2026, 11, 15), None) == "half"

    def test_start_day_16_half_month(self):
        assert fee_basis(date(2026, 11, 1), date(2026, 11, 16), None) == "half"

    def test_end_day_15_half_month(self):
        assert fee_basis(date(2026, 11, 1), date(2026, 11, 1), date(2026, 11, 15)) == "half"

    def test_end_day_16_full_month(self):
        assert fee_basis(date(2026, 11, 1), date(2026, 11, 1), date(2026, 11, 16)) == "full"

    def test_started_previous_month_still_running_full(self):
        assert fee_basis(date(2026, 11, 1), date(2026, 9, 1), None) == "full"

    def test_started_previous_month_ended_before_15_half(self):
        assert fee_basis(date(2026, 11, 1), date(2026, 10, 1), date(2026, 11, 10)) == "half"

    def test_started_and_ended_before_15_half(self):
        assert fee_basis(date(2026, 11, 1), date(2026, 11, 3), date(2026, 11, 12)) == "half"

    def test_february_28_as_billing_month(self):
        assert fee_basis(date(2027, 2, 1), date(2027, 2, 1), None) == "full"
        assert fee_basis(date(2027, 2, 1), date(2027, 2, 15), None) == "half"
        assert fee_basis(date(2027, 2, 1), date(2027, 2, 1), date(2027, 2, 15)) == "half"
        assert fee_basis(date(2027, 2, 1), date(2027, 2, 1), date(2027, 2, 16)) == "full"


# =========================================================================
# Email template unit tests (no network, no DB)
# =========================================================================


class TestEmailTemplate:
    @staticmethod
    def _make_detail():
        """A minimal NoticeDetail for email tests."""
        from deeco.modules.billing.schemas import NoticeDetail, NoticeLineRead

        line = NoticeLineRead(
            id="00000000-0000-0000-0000-000000000001",
            line_type="allocation",
            vehicle_type="scooter",
            billing_unit="full_month",
            description=None,
            amount=Decimal("250000"),
            vat_rate=Decimal("0.1000"),
            vat_amount=Decimal("25000"),
            total=Decimal("275000"),
        )
        return NoticeDetail(
            id="00000000-0000-0000-0000-000000000002",
            company_id=None,
            period_year=2026,
            period_month=11,
            notice_number="BEE-2026-11-001",
            status="approved",
            approved_by="staff",
            approved_at="2026-11-28T10:00:00+07:00",
            sent_at=None,
            failed_reason=None,
            email_to="test@example.com",
            corrects_notice_id=None,
            created_at="2026-11-28T10:00:00+07:00",
            lines=[line],
            input_snapshot={"rates": {"scooter_full_month": "250000.00"}},
        )

    def test_subject_is_payment_request(self):
        detail = self._make_detail()
        subject, _ = _build_notice_email(detail)
        assert subject.startswith("BeBee Space | Payment Request")
        assert "November 2026" in subject

    def test_body_has_vn_and_en_sections(self):
        detail = self._make_detail()
        _, body = _build_notice_email(detail)
        assert "Kính gửi Quý Công ty" in body  # Vietnamese greeting
        assert "parking fee request" in body  # English block

    def test_body_has_vat_invoice_date(self):
        detail = self._make_detail()
        _, body = _build_notice_email(detail)
        assert "ngày 07" in body
        assert "7th" in body

    def test_body_points_to_pdf_not_line_amounts(self):
        detail = self._make_detail()
        _, body = _build_notice_email(detail)
        assert "PDF đính kèm" in body
        assert "attached PDF" in body
        # The per-line amount and VAT are not repeated in the body — they are in the PDF.
        assert "250.000" not in body

    def test_body_has_total(self):
        detail = self._make_detail()
        _, body = _build_notice_email(detail)
        assert "275.000" in body
        assert "275,000" in body

    def test_body_mentions_reply_with_notice_number(self):
        detail = self._make_detail()
        _, body = _build_notice_email(detail)
        assert "số phiếu" in body or "notice number" in body


# =========================================================================
# Auth and tenant isolation
# =========================================================================


class TestAuthAndTenant:
    def test_generate_requires_tenant_header(self, priced: TestClient):
        r = priced.post(f"{API}/notices/generate", json=NOVEMBER)
        assert r.status_code in (401, 422)

    def test_list_requires_tenant_header(self, priced: TestClient):
        r = priced.get(f"{API}/notices", params={"year": 2026, "month": 11})
        assert r.status_code in (401, 422)

    def test_export_requires_tenant_header(self, priced: TestClient):
        r = priced.get(f"{API}/notices/export", params={"year": 2026, "month": 11})
        assert r.status_code in (401, 422)

    def test_detail_requires_tenant_header(self, priced: TestClient):
        _generate(priced)
        notice = list(_notices(priced).values())[0]
        r = priced.get(f"{API}/notices/{notice['id']}")
        assert r.status_code in (401, 422)


# =========================================================================
# Validation
# =========================================================================


class TestValidation:
    def test_generate_far_future_month_returns_empty(self, priced: TestClient):
        r = priced.post(
            f"{API}/notices/generate",
            json={"period_year": 2020, "period_month": 1},
            headers=HEADERS,
        )
        assert r.status_code == 201
        assert r.json() == []

    def test_export_invalid_month_422(self, priced: TestClient):
        r = priced.get(
            f"{API}/notices/export",
            params={"year": 2026, "month": 0},
            headers=HEADERS,
        )
        assert r.status_code == 422

    def test_export_invalid_month_13_422(self, priced: TestClient):
        r = priced.get(
            f"{API}/notices/export",
            params={"year": 2026, "month": 13},
            headers=HEADERS,
        )
        assert r.status_code == 422

    def test_rate_card_invalid_vehicle_type_rejected(self, seeded: TestClient):
        r = seeded.put(
            f"{API}/rate-cards",
            json={"vehicle_type": "bicycle", "billing_unit": "full_month", "amount": 100000},
            headers=HEADERS,
        )
        assert r.status_code == 422


# =========================================================================
# Vehicle-list PDF attached to the notice email (US-20 follow-up)
# =========================================================================


class TestNoticePdfAttachment:
    def test_export_pdf_returns_valid_pdf_bytes(self, priced: TestClient):
        with Session(priced.app.state.engine) as session:
            set_tenant(session, BEBEE)
            pdf = billing_service.export_monthly_list_pdf(session, BEBEE, 2026, 11)
        assert pdf[:4] == b"%PDF"
        assert len(pdf) > 1000

    def test_export_pdf_per_company_differs_from_building(self, priced: TestClient):
        _generate(priced)
        lotus = next(n for name, n in _notices(priced).items() if "Lotus" in name)
        lotus_company = uuid.UUID(_detail(priced, lotus["id"])["company_id"])
        with Session(priced.app.state.engine) as session:
            set_tenant(session, BEBEE)
            whole = billing_service.export_monthly_list_pdf(session, BEBEE, 2026, 11)
            one = billing_service.export_monthly_list_pdf(
                session, BEBEE, 2026, 11, company_id=lotus_company
            )
        # Both are valid PDFs; one company's list is a different document from the whole building.
        assert one[:4] == b"%PDF" and whole[:4] == b"%PDF"
        assert one != whole

    def test_sent_email_attaches_two_pdfs(self, priced: TestClient, mailbox: FakeMailbox):
        """US-20: the notice email attaches TWO PDFs — the BIZONE vehicle list and the
        PAYMENT REQUEST invoice. Both must be valid PDF bytes."""
        _generate(priced)
        lotus = next(n for name, n in _notices(priced).items() if "Lotus" in name)
        priced.post(f"{API}/notices/{lotus['id']}/approve", json={}, headers=HEADERS)
        r = priced.post(f"{API}/notices/{lotus['id']}/send", headers=HEADERS)
        assert r.status_code == 200, r.text

        [(_, _, msg, _)] = mailbox.sent
        assert len(msg.attachments) == 2, (
            f"Expected 2 attachments, got {len(msg.attachments)}: "
            + str([a.filename for a in msg.attachments])
        )
        for att in msg.attachments:
            assert att.content_type == "application/pdf"
            assert att.content[:4] == b"%PDF", f"{att.filename!r} is not a valid PDF"

        filenames = [att.filename for att in msg.attachments]
        # Vehicle list: "Lotus... - DS Gửi xe Tháng 11 Năm 2026.pdf"
        assert any("DS Gửi xe Tháng 11 Năm 2026" in fn for fn in filenames), filenames
        # Invoice: "INV_Lotus..._invoice_primary.pdf"
        assert any(
            fn.startswith("INV_") and fn.endswith("_invoice_primary.pdf") for fn in filenames
        ), filenames


# =========================================================================
# No notice address: filled from the company at send time (US-20 follow-up)
# =========================================================================


class TestNoticeAddressFallback:
    def test_send_fills_missing_address_from_company(
        self, priced: TestClient, mailbox: FakeMailbox
    ):
        """A notice made before the address existed still sends: send fills the recipient from
        the company's current notice address, with no need to re-make the notice."""
        _generate(priced)
        lotus = next(n for name, n in _notices(priced).items() if "Lotus" in name)

        # Simulate a snapshot made before the company had a notice address.
        with Session(priced.app.state.engine) as session:
            set_tenant(session, BEBEE)
            row = session.get(Notice, uuid.UUID(lotus["id"]))
            row.email_to = None
            session.commit()

        priced.post(f"{API}/notices/{lotus['id']}/approve", json={}, headers=HEADERS)
        r = priced.post(f"{API}/notices/{lotus['id']}/send", headers=HEADERS)
        assert r.status_code == 200, r.text
        assert r.json()["status"] == "sent"

        [(_, _, msg, _)] = mailbox.sent
        assert len(msg.to) >= 1  # recipient filled from the company's current address


# =========================================================================
# Invoice PDF renderers (US-20): vehicle list + payment request
# =========================================================================


class TestInvoicePdfRenderers:
    """Unit tests for the two PDF renderers in invoice_pdf.py.
    No DB required: exercise the renderers directly with fabricated inputs.
    """

    def test_vehicle_list_pdf_returns_pdf_bytes(self):
        from deeco.modules.billing.invoice_pdf import (
            VehicleListRow,
            render_parking_vehicle_list_pdf,
        )

        rows = [
            VehicleListRow(
                card_code="637",
                member_name="Nguyễn Văn An",
                plate="59-Z1 234.56",
                vehicle_type_vi="Xe máy",
                brand_model="Honda Vision",
                start_date="01/11/2026",
                end_date="",
                card_status="Đang dùng",
                factor="1.0",
                unit_rate="250.000",
                amount="250.000",
                note="",
            )
        ]
        pdf = render_parking_vehicle_list_pdf(
            company_name="Norrin Vietnam Co., Ltd",
            year=2026,
            month=11,
            rows=rows,
            scooter_factor=1.0,
            car_factor=0.0,
            company_fee=250_000,
        )
        assert pdf[:4] == b"%PDF"
        assert len(pdf) > 1000

    def test_payment_request_pdf_returns_pdf_bytes(self):
        from deeco.modules.billing.invoice_pdf import (
            BankInfo,
            IssuerInfo,
            render_payment_request_pdf,
        )

        issuer = IssuerInfo(
            name="CONG TY TNHH THUONG MAI-DICH VU CHAU KHANH NGUYEN",
            address="138 Nam Kỳ Khởi Nghĩa, Phường Sài Gòn, TP.HCM.",
            city="Hồ Chí Minh",
            tax="0304114520",
        )
        bank = BankInfo(
            payee_name="CONG TY TNHH THUONG MAI-DICH VU CHAU KHANH NGUYEN",
            bank_name="Techcombank",
            bank_account="138187",
            reg_footer="Company Registration No: 0304114520.",
        )
        lines = [
            (
                "Phí gửi xe máy từ ngày 01/11/2026 đến ngày 30/11/2026",
                2,
                250_000,
                10,
                500_000,
                50_000,
                550_000,
            )
        ]
        totals = {
            "subtotal": 500_000,
            "discount": 0,
            "taxable": 500_000,
            "vat8": 0,
            "vat10": 50_000,
            "total": 550_000,
            "due": 550_000,
        }
        pdf = render_payment_request_pdf(
            buyer_name="Norrin Vietnam Co., Ltd",
            buyer_address="Tầng 12, BeBee Tower",
            buyer_tax="0312345678",
            invoice_number="BEE-2026-11-001",
            invoice_date="01/12/2026",
            due_date="10/12/2026",
            lines=lines,
            totals=totals,
            issuer=issuer,
            bank=bank,
        )
        assert pdf[:4] == b"%PDF"
        assert len(pdf) > 1000


# =========================================================================
# Invoice line grouping (_build_invoice_lines)
# =========================================================================


class TestBuildInvoiceLines:
    """Unit tests for _build_invoice_lines in service.py.
    Uses SimpleNamespace to mimic ParkedVehicle and CardFeeLine shapes;
    all amounts are plain int (no Decimal) to avoid SQLite BigInteger issues.
    """

    @staticmethod
    def _make_vehicle(vtype, basis, amount):
        """Fabricate a (ParkedVehicle, basis, amount, vat_amount, total, rate_missing) tuple."""
        v = SimpleNamespace(
            vehicle_type=vtype,
            plate="59-Z1 000.00",
            member_name="Test",
            company_id=uuid.uuid4(),
        )
        vat = amount * 10 // 100
        return (v, basis, amount, vat, amount + vat, False)

    @staticmethod
    def _make_card_fee(fee=120_000, vat_pct=10):
        return SimpleNamespace(
            old_card_code="OLD",
            new_card_code="NEW",
            fee_amount=fee,
            vat_rate_percent=vat_pct,
            vat_amount=fee * vat_pct // 100,
            total_amount=fee + fee * vat_pct // 100,
        )

    def test_full_month_scooters_produce_one_line(self):
        from deeco.modules.billing.service import _build_invoice_lines

        rows = [self._make_vehicle("scooter", "full", 250_000)] * 2
        lines, totals = _build_invoice_lines(rows, [], 2026, 11)
        scooter_lines = [ln for ln in lines if "xe máy" in ln[0] and "nửa tháng" not in ln[0]]
        assert len(scooter_lines) == 1
        line = scooter_lines[0]
        assert line[1] == 2  # qty
        assert line[2] == 250_000  # unit price
        assert line[4] == 500_000  # amount = 2 × 250k

    def test_full_and_half_month_produce_separate_lines(self):
        from deeco.modules.billing.service import _build_invoice_lines

        rows = [
            self._make_vehicle("scooter", "full", 250_000),
            self._make_vehicle("scooter", "half", 125_000),
        ]
        lines, totals = _build_invoice_lines(rows, [], 2026, 11)
        scooter_lines = [ln for ln in lines if "xe máy" in ln[0]]
        assert len(scooter_lines) == 2  # separate lines for full and half
        qtys = {ln[1] for ln in scooter_lines}
        assert qtys == {1}  # one vehicle each
        unit_prices = {ln[2] for ln in scooter_lines}
        assert 250_000 in unit_prices and 125_000 in unit_prices

    def test_card_fee_has_its_own_line(self):
        from deeco.modules.billing.service import _build_invoice_lines

        rows = [self._make_vehicle("scooter", "full", 250_000)]
        fees = [self._make_card_fee(120_000, 10)]
        lines, totals = _build_invoice_lines(rows, fees, 2026, 11)
        card_lines = [ln for ln in lines if "cấp lại thẻ" in ln[0]]
        assert len(card_lines) == 1
        cf = card_lines[0]
        assert cf[1] == 1  # qty
        assert cf[2] == 120_000  # unit price = fee amount
        assert cf[3] == 10  # VAT %
        assert cf[4] == 120_000  # amount (pre-VAT)
        assert cf[5] == 12_000  # VAT amount

    def test_totals_vat8_always_zero(self):
        from deeco.modules.billing.service import _build_invoice_lines

        rows = [self._make_vehicle("scooter", "full", 250_000)]
        _, totals = _build_invoice_lines(rows, [], 2026, 11)
        assert totals["vat8"] == 0

    def test_totals_vat10_equals_sum_of_line_vats(self):
        from deeco.modules.billing.service import _build_invoice_lines

        rows = [
            self._make_vehicle("scooter", "full", 250_000),
            self._make_vehicle("car", "full", 1_200_000),
        ]
        lines, totals = _build_invoice_lines(rows, [], 2026, 11)
        expected_vat10 = sum(ln[5] for ln in lines)
        assert totals["vat10"] == expected_vat10

    def test_totals_total_equals_subtotal_plus_vat10(self):
        from deeco.modules.billing.service import _build_invoice_lines

        rows = [
            self._make_vehicle("scooter", "full", 250_000),
            self._make_vehicle("scooter", "half", 125_000),
        ]
        lines, totals = _build_invoice_lines(rows, [], 2026, 11)
        assert totals["total"] == totals["subtotal"] + totals["vat10"]

    def test_empty_groups_omitted(self):
        from deeco.modules.billing.service import _build_invoice_lines

        rows = [self._make_vehicle("car", "full", 1_200_000)]
        lines, _ = _build_invoice_lines(rows, [], 2026, 11)
        # Only car lines; no scooter lines.
        assert all("xe máy" not in ln[0] for ln in lines)
        assert any("ô tô" in ln[0] for ln in lines)


# =========================================================================
# Invoice dates: notice_number, invoice date, due date (US-20)
# =========================================================================


class TestInvoiceDates:
    """Verify that build_notice_invoice_pdf uses the notice's notice_number and
    derives invoice/due dates correctly from the billing period.

    Uses monkeypatching to capture the arguments passed to render_payment_request_pdf
    rather than searching the PDF binary (which uses font glyph encoding, not raw ASCII).
    """

    @staticmethod
    def _capture_renderer(monkeypatch):
        """Patch render_payment_request_pdf in invoice_pdf module; return a dict that
        receives the kwargs the next call sends."""
        import deeco.modules.billing.invoice_pdf as ipdf

        captured: dict = {}

        def _stub(**kwargs):
            captured.update(kwargs)
            return b"%PDF-1.4 stub"  # minimal stub so the caller doesn't crash

        monkeypatch.setattr(ipdf, "render_payment_request_pdf", _stub)
        return captured

    def test_invoice_pdf_returns_valid_pdf_bytes(self, priced: TestClient):
        """build_notice_invoice_pdf returns valid PDF bytes starting with %PDF."""
        _generate(priced)
        lotus = next(n for name, n in _notices(priced).items() if "Lotus" in name)
        lotus_id = uuid.UUID(lotus["id"])
        with Session(priced.app.state.engine) as session:
            set_tenant(session, BEBEE)
            pdf_bytes = billing_service.build_notice_invoice_pdf(session, BEBEE, lotus_id)
        assert pdf_bytes[:4] == b"%PDF"
        assert len(pdf_bytes) > 1000

    def test_invoice_date_is_today(self, priced: TestClient, monkeypatch):
        """invoice_date passed to renderer is today (the date the PDF is built), not a fixed date.
        DC-61 changed from 1st-of-next-month to send-date (today).
        """
        from datetime import date

        captured = self._capture_renderer(monkeypatch)
        _generate(priced)
        lotus = next(n for name, n in _notices(priced).items() if "Lotus" in name)
        lotus_id = uuid.UUID(lotus["id"])
        today = date.today()
        with Session(priced.app.state.engine) as session:
            set_tenant(session, BEBEE)
            billing_service.build_notice_invoice_pdf(session, BEBEE, lotus_id)
        assert captured.get("invoice_date") == today.strftime("%d/%m/%Y")

    def test_due_date_is_nine_days_after_invoice_date(self, priced: TestClient, monkeypatch):
        """due_date = invoice_date + 9 days (10-day inclusive window). DC-61 changed from 10th."""
        from datetime import date, timedelta

        captured = self._capture_renderer(monkeypatch)
        _generate(priced)
        lotus = next(n for name, n in _notices(priced).items() if "Lotus" in name)
        lotus_id = uuid.UUID(lotus["id"])
        today = date.today()
        with Session(priced.app.state.engine) as session:
            set_tenant(session, BEBEE)
            billing_service.build_notice_invoice_pdf(session, BEBEE, lotus_id)
        assert captured.get("due_date") == (today + timedelta(days=9)).strftime("%d/%m/%Y")

    def test_notice_number_used_as_invoice_number(self, priced: TestClient, monkeypatch):
        """The notice's notice_number is passed as invoice_number to the renderer."""
        captured = self._capture_renderer(monkeypatch)
        _generate(priced)
        lotus = next(n for name, n in _notices(priced).items() if "Lotus" in name)
        lotus_id = uuid.UUID(lotus["id"])
        notice_number = lotus["notice_number"]
        with Session(priced.app.state.engine) as session:
            set_tenant(session, BEBEE)
            billing_service.build_notice_invoice_pdf(session, BEBEE, lotus_id)
        assert captured.get("invoice_number") == notice_number


class TestVehicleChangeShownOnLine:
    def test_a_mid_month_vehicle_change_shows_old_to_new_on_the_line(
        self, priced: TestClient, monkeypatch
    ):
        """US-10 vehicle change inside the billed month: the allocation line names both plates
        as 'old -> new' (one month's fee either way), so staff and the customer see the change."""
        _generate(priced)
        lotus = next(n for name, n in _notices(priced).items() if "Lotus" in name)
        company_id = uuid.UUID(_detail(priced, lotus["id"])["company_id"])

        row = SimpleNamespace(
            company_id=company_id,
            vehicle_type="scooter",
            plate="59-Z2 999.99",
            member_name="Người giữ chỗ",
            space_number="S1-009",
            start_date=date(2026, 11, 1),
            end_date=None,
            period_plates=["59-Z1 111.11", "59-Z2 999.99"],
        )
        monkeypatch.setattr(parking_service, "list_vehicles", lambda *a, **k: [row])
        monkeypatch.setattr(parking_service, "list_card_fee_lines", lambda *a, **k: [])

        _generate(priced)  # rebuild the draft from the (patched) source data
        allocation_lines = [
            ln for ln in _detail(priced, lotus["id"])["lines"] if ln["line_type"] == "allocation"
        ]
        assert len(allocation_lines) == 1
        line = allocation_lines[0]
        assert "59-Z1 111.11 → 59-Z2 999.99" in line["description"]
        assert line["billing_unit"] == "full_month"  # a mid-month change is still one month
