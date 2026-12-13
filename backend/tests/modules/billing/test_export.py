"""Export the BeBee monthly parking list (US-20, GET /billing/notices/export).

Uses the seed data (BeBee tenant, November 2026) and runs on SQLite.
"""

from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from sqlalchemy.orm import Session

from deeco.modules.parking import seed as parking_seed

BEBEE = parking_seed.BEBEE_TENANT_ID
HEADERS = {"X-Tenant-Id": str(BEBEE)}
API = "/api/v1/billing"
SCOOTER_RATES = [("scooter", "full_month", 250000), ("scooter", "half_month", 125000)]
CAR_RATES = [("car", "full_month", 1200000), ("car", "half_month", 600000)]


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
    _set_rates(seeded, SCOOTER_RATES + CAR_RATES)
    return seeded


def _export(client: TestClient, year: int = 2026, month: int = 11):
    return client.get(
        f"{API}/notices/export",
        params={"year": year, "month": month},
        headers=HEADERS,
    )


def _load(response) -> list[list]:
    wb = load_workbook(BytesIO(response.content), read_only=True, data_only=True)
    ws = wb.worksheets[0]
    rows = [list(r) for r in ws.iter_rows(values_only=True)]
    wb.close()
    return rows


class TestExportEndpoint:
    def test_returns_xlsx(self, priced: TestClient):
        r = _export(priced)
        assert r.status_code == 200
        assert "spreadsheetml" in r.headers["content-type"]
        assert "attachment" in r.headers["content-disposition"]
        assert "bang_ke_phi_2026_11.xlsx" in r.headers["content-disposition"]

    def test_title_row(self, priced: TestClient):
        rows = _load(_export(priced))
        assert "BẢNG KÊ PHÍ THÁNG 11/2026" in str(rows[0][0])
        assert "Trạng thái: Tất cả phiếu (bản mới nhất)" in str(rows[1][0])

    def test_header_columns(self, priced: TestClient):
        rows = _load(_export(priced))
        hdr = rows[2]  # header row 3 (0-indexed=2)
        assert hdr[0] == "STT"
        assert hdr[3] == "Tên CTY"
        assert hdr[7] == "Số xe"

    def test_has_data_rows(self, priced: TestClient):
        rows = _load(_export(priced))
        data_rows = [r for r in rows[4:] if r[0] and str(r[0]).isdigit()]
        assert len(data_rows) > 0

    def test_tong_row_exists(self, priced: TestClient):
        rows = _load(_export(priced))
        tong = [r for r in rows if r[0] == "TỔNG"]
        assert len(tong) == 1

    def test_tong_sums_match(self, priced: TestClient):
        rows = _load(_export(priced))
        data_rows = [r for r in rows[4:] if r[0] and str(r[0]).isdigit()]
        tong = [r for r in rows if r[0] == "TỔNG"][0]
        expected_amount = sum(r[15] for r in data_rows if isinstance(r[15], (int, float)))
        expected_total = sum(r[18] for r in data_rows if isinstance(r[18], (int, float)))
        assert tong[15] == expected_amount
        assert tong[18] == expected_total

    def test_scooter_full_month_amounts(self, priced: TestClient):
        """A full-month scooter should cost 250,000 + 25,000 VAT = 275,000."""
        rows = _load(_export(priced))
        scooter_full = [
            r
            for r in rows[4:]
            if r[0]
            and str(r[0]).isdigit()
            and r[10] == "✓"  # scooter column
            and r[13] == "✓"  # full month column
        ]
        if scooter_full:
            row = scooter_full[0]
            assert row[15] == 250000
            assert row[17] == 25000
            assert row[18] == 275000

    def test_car_full_month_amounts(self, priced: TestClient):
        """A full-month car should cost 1,200,000 + 120,000 VAT = 1,320,000."""
        rows = _load(_export(priced))
        car_full = [
            r
            for r in rows[4:]
            if r[0]
            and str(r[0]).isdigit()
            and r[9] == "✓"  # car column
            and r[13] == "✓"  # full month column
        ]
        if car_full:
            row = car_full[0]
            assert row[15] == 1200000
            assert row[17] == 120000
            assert row[18] == 1320000

    def test_missing_rate_shows_note(self, seeded: TestClient):
        """When a rate is not set, the note column shows Vietnamese label."""
        _set_rates(seeded, SCOOTER_RATES)
        rows = _load(_export(seeded))
        notes = [r[20] for r in rows[4:] if r[0] and str(r[0]).isdigit() and r[20]]
        assert any("Chưa có giá" in str(n) for n in notes)

    def test_empty_month(self, priced: TestClient):
        """A month with no allocations gives headers and a zero TỔNG."""
        rows = _load(_export(priced, year=2020, month=1))
        tong = [r for r in rows if r[0] == "TỔNG"]
        assert len(tong) == 1
        assert tong[0][15] == 0

    def test_bad_month_422(self, priced: TestClient):
        r = _export(priced, year=2026, month=13)
        assert r.status_code == 422

    def test_requires_auth(self, seeded: TestClient):
        r = seeded.get(f"{API}/notices/export", params={"year": 2026, "month": 11})
        assert r.status_code in (401, 422)


class TestExportFilters:
    """The export holds what the notice list shows: status filter and search (US-20)."""

    def _generate(self, client: TestClient) -> None:
        r = client.post(
            f"{API}/notices/generate",
            json={"period_year": 2026, "period_month": 11},
            headers=HEADERS,
        )
        assert r.is_success

    def test_status_filter_names_the_file_and_the_scope(self, priced: TestClient):
        self._generate(priced)
        r = priced.get(
            f"{API}/notices/export",
            params={"year": 2026, "month": 11, "status": "sent_unpaid"},
            headers=HEADERS,
        )
        assert r.status_code == 200
        assert "bang_ke_phi_2026_11_sent_unpaid.xlsx" in r.headers["content-disposition"]
        rows = _load(r)
        assert "Đã gửi, chưa thanh toán" in str(rows[1][0])
        assert not [x for x in rows[4:] if isinstance(x[0], int)]  # nothing sent yet

    def test_drafts_end_with_a_total_per_notice(self, priced: TestClient):
        self._generate(priced)
        rows = _load(
            priced.get(
                f"{API}/notices/export",
                params={"year": 2026, "month": 11, "status": "ready"},
                headers=HEADERS,
            )
        )
        data = [x for x in rows[4:] if isinstance(x[0], int)]
        assert data and all(x[2] == "Nháp" for x in data)
        subtotals = [x for x in rows if str(x[1] or "").startswith("Cộng ")]
        assert len(subtotals) == len({x[1] for x in data})
        assert sum(x[18] for x in subtotals) == next(x for x in rows if x[0] == "TỔNG")[18]

    def test_number_search_keeps_matching_notices_only(self, priced: TestClient):
        self._generate(priced)
        rows = _load(
            priced.get(
                f"{API}/notices/export",
                params={"year": 2026, "month": 11, "number": "BEE-1999"},
                headers=HEADERS,
            )
        )
        assert "Số phiếu:" in str(rows[1][0])
        assert not [x for x in rows[4:] if isinstance(x[0], int)]

    def test_unknown_status_is_refused(self, priced: TestClient):
        r = priced.get(
            f"{API}/notices/export",
            params={"year": 2026, "month": 11, "status": "everything"},
            headers=HEADERS,
        )
        assert r.status_code == 422
