"""Import of BeBee's monthly parking list (#26), against the Directory seed on PostgreSQL.

Each test builds a small workbook laid out like Di's template (title, Từ ngày and Đến ngày,
a two-row header, numbered rows, TỔNG). The sample file in `fixtures/` is read once too.
All names and plates are fictional; Acme and Lotus are the seed's companies.
"""

from datetime import date, datetime
from io import BytesIO
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from deeco.core.tenancy import set_tenant
from deeco.modules.directory import service
from deeco.modules.directory.models import Company, Member, Vehicle
from deeco.modules.directory.parking_list import _read, import_parking_list
from deeco.modules.parking import seed as parking_seed

BEBEE = parking_seed.BEBEE_TENANT_ID
SAMPLE = Path(__file__).parent / "fixtures" / "danh_sach_dang_ky_dau_xe_thang_sample.xlsx"
HEADER = [
    "STT", "Tên CTY", "Mã Thẻ\n(Tòa nhà cấp)", "Chủ xe", "Số xe", "Loại nhãn hiệu xe",
    "Xe 04 bánh", "Xe 02 bánh", "Ngày bắt đầu", "Ngày kết thúc", "Tính Phí", None,
    "Thành tiền", "Thuế (10%)", "Tổng cộng", "Ghi chú",
]  # fmt: skip
SUB_HEADER = [None] * 10 + ["1 Tháng", "1/2 Tháng"] + [None] * 4


def nov(day: int) -> date:
    return date(2026, 11, day)


NOV_1, NOV_30 = date(2026, 11, 1), date(2026, 11, 30)


def line(company, owner, plate, kind="scooter", start=NOV_1, end=NOV_30, amount=250_000, **kw):
    """One data row; `kw` overrides any cell by header name."""
    full = kw.pop("full", None)
    half = kw.pop("half", None)
    numeric = isinstance(amount, int)
    vat = kw.pop("vat") if "vat" in kw else (amount // 10 if numeric else None)
    total = kw.pop("total") if "total" in kw else (amount + amount // 10 if numeric else None)
    row = [
        None, company, kw.pop("card", "9001"), owner, plate, kw.pop("brand", "Honda Vision"),
        1 if kind == "car" else None, 1 if kind == "scooter" else None,
        start, end, full, half, amount, vat, total, kw.pop("note", None),
    ]  # fmt: skip
    for key, value in kw.items():
        row[HEADER.index(key)] = value
    return row


def workbook(*rows, title="DANH SÁCH ĐĂNG KÝ ĐẬU XE THÁNG 11/2026") -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "Parking Tháng"
    ws.append([title])
    ws.append(["Từ ngày: 01/11/2026 (ngày bắt đầu sử dụng _ do khách hàng cung cấp)"])
    ws.append(["Đến ngày: 30/11/2026 (ngày cuối sử dụng _ do khách hàng yêu cầu đóng / khóa thẻ)"])
    ws.append(HEADER)
    ws.append(SUB_HEADER)
    for number, row in enumerate(rows, start=1):
        ws.append([number, *row[1:]])
    for number in range(len(rows) + 1, 22):  # the template's empty numbered rows
        ws.append([number])
    ws.append([None, "TỔNG"])
    ws.append(["1. Đăng ký thẻ xe 01 ngày trước ngày bắt đầu"])
    buffer = BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


@pytest.fixture
def db(session: Session) -> Session:
    parking_seed.seed(session)
    set_tenant(session, BEBEE)
    return session


def run(db: Session, content: bytes, dry_run: bool = True):
    return import_parking_list(db, BEBEE, content, dry_run=dry_run, actor="staff")


def rows_of(report):
    return {r.owner: r for c in report.companies for r in c.rows}


def count(db: Session, model) -> int:
    return db.scalar(select(func.count()).select_from(model).where(model.tenant_id == BEBEE))


# Reading


def test_reads_the_template_layout() -> None:
    report = _read(workbook(line("Công ty Mới", "Lý Văn A", "59-F5 678.12", card=1234)))
    assert (report.sheet, report.month, report.errors) == ("Parking Tháng", nov(1), [])
    (company,) = report.companies
    (row,) = company.rows
    assert (row.row, row.stt, row.card_code, row.vehicle_type) == (6, "1", "1234", "scooter")
    assert (row.start_date, row.end_date, row.fee_basis) == (nov(1), nov(30), "full")
    assert (row.amount, row.vat, row.total, row.errors, row.warnings) == (
        250_000, 25_000, 275_000, [], []
    )  # fmt: skip


def test_dates_typed_as_text_are_read_day_first() -> None:
    report = _read(
        workbook(
            line("Công ty Mới", "A", "59-F5 678.12", start="05/11/2026", end="30/11/2026"),
            line("Công ty Mới", "B", "59-F5 678.13", start="11/05/2026x"),
            line("Công ty Mới", "C", "59-F5 678.14", start=datetime(2026, 11, 2, 0, 0)),
        )
    )
    rows = rows_of(report)
    assert rows["A"].start_date == nov(5)
    assert rows["B"].errors == ["Start date '11/05/2026x' is not a dd/mm/yyyy date."]
    assert rows["C"].start_date == nov(2)


def test_the_month_comes_from_the_title_or_else_from_tu_ngay() -> None:
    assert _read(workbook(title="DANH SÁCH ĐĂNG KÝ ĐẬU XE THÁNG mm/yyyy")).month == nov(1)
    blank = Workbook()
    blank.active.append(HEADER)
    buffer = BytesIO()
    blank.save(buffer)
    report = _read(buffer.getvalue())
    assert report.month is None and "The month was not found" in report.errors[0]


def test_a_file_that_is_not_excel_is_refused() -> None:
    assert _read(b"not a workbook").errors == [
        "The file cannot be read. Send an Excel file (.xlsx)."
    ]


# Row checks


def test_row_errors() -> None:
    report = _read(
        workbook(
            line("Công ty Mới", None, "59-F5 678.12"),
            line("Công ty Mới", "Bad Plate", "ABC-123"),
            line("Công ty Mới", "Both Types", "51H-111.22", **{"Xe 04 bánh": 1}),
            line("Công ty Mới", "Same Plate", "59 F5-678.12"),
            line(None, "No Company", "59-F5 999.99"),
            line("Công ty Mới", "Backwards", "59-F5 111.11", start=nov(20), end=nov(10)),
        )
    )
    rows = rows_of(report)
    assert rows[None].errors == ["Owner is missing."]
    assert "not in the Vietnamese format" in rows["Bad Plate"].errors[0]
    assert rows["Both Types"].errors == ["Mark exactly one vehicle type: car or scooter."]
    assert rows["Same Plate"].errors == ["Same plate as row 6."]
    assert rows["Backwards"].errors == ["The start and end dates do not fit the month 11/2026."]
    assert [r.owner for r in report.unassigned_rows] == ["No Company"]


def test_amounts_are_checked_against_the_template_rules() -> None:
    report = _read(
        workbook(
            # Registered on the 20th, marked as a full month: should be half.
            line("Công ty Mới", "A", "59-F5 000.01", start=nov(20), full=1),
            line("Công ty Mới", "B", "59-F5 000.02", vat=20_000),
            line("Công ty Mới", "C", "59-F5 000.03", total=300_000),
            # Registered on the 15th (counts as "after"): basis is half, but marked full.
            line("Công ty Mới", "D", "59-F5 000.04", start=nov(15), full=1),
            line("Công ty Mới", "E", "59-F5 000.05", amount="250,000", vat=25_000, total=275_000),
            line("Công ty Mới", "F", "59-F5 000.06", amount=260_000),
            line("Công ty Mới", "G", "59-F5 000.07", vat=None, total=None),
        )
    )
    rows = rows_of(report)
    assert rows["A"].warnings == ["From the start and end dates, the fee should be half month."]
    assert rows["B"].warnings == ["VAT should be 25,000 (10% of 250,000)."]
    assert rows["C"].warnings == ["Total should be 275,000."]
    assert rows["D"].warnings == ["From the start and end dates, the fee should be half month."]
    assert rows["E"].amount == 250_000
    assert "Amount differs from the other rows of this type (250,000)." in rows["F"].warnings
    assert rows["G"].warnings == ["VAT or total is blank, so they were not checked."]
    # Warnings never stop a row.
    assert all(not r.errors for r in rows.values())


# Directory: dry run and load


def test_dry_run_matches_the_seed_and_saves_nothing(db: Session) -> None:
    before = (count(db, Company), count(db, Member), count(db, Vehicle))
    report = run(
        db,
        workbook(
            line("công ty tnhh acme ", "Nguyễn Văn Anh", "51A-123.45", kind="car"),
            line("Công ty TNHH Acme", "Nguyễn Văn Anh", "51A-999.88", kind="car"),
            line("Công ty TNHH Acme", "Người Mới", "59-F5 678.12"),
            line("Công ty Sen Vàng", "Trịnh Văn Phúc", "51H-777.88", kind="car"),
        ),
    )
    acme, sen = report.companies
    assert (acme.name, acme.action, sen.action) == ("công ty tnhh acme", "existing", "new")
    assert [(r.member_action, r.vehicle_action) for r in acme.rows] == [
        ("existing", "existing"),
        ("existing", "new"),
        ("new", "new"),
    ]
    assert not any(c.loaded for c in report.companies)
    assert (count(db, Company), count(db, Member), count(db, Vehicle)) == before


def test_load_creates_what_is_new_once(db: Session) -> None:
    content = workbook(
        line("Công ty Sen Vàng", "Trịnh Văn Phúc", "51H-777.88", kind="car", brand="Ford Ranger"),
        line("Công ty Sen Vàng", "Trịnh Văn Phúc", "59-F5 678.12"),
        line("Công ty TNHH Acme", "Người Mới", "59-F5 678.13"),
    )
    before = (count(db, Company), count(db, Member), count(db, Vehicle))
    report = run(db, content, dry_run=False)
    assert all(c.loaded for c in report.companies)
    assert (count(db, Company), count(db, Member), count(db, Vehicle)) == (
        before[0] + 1, before[1] + 2, before[2] + 3
    )  # fmt: skip
    sen = service.find_company_by_name(db, BEBEE, "Công ty Sen Vàng")
    phuc = service.find_vehicle_by_plate(db, BEBEE, "51H77788")
    assert phuc.company.id == sen.id and phuc.brand_model == "Ford Ranger"
    assert phuc.member.email is None and phuc.member.role == "member"

    # The same file again changes nothing.
    again = run(db, content, dry_run=False)
    assert all(r.vehicle_action == "existing" for c in again.companies for r in c.rows)
    assert (count(db, Company), count(db, Member), count(db, Vehicle)) == (
        before[0] + 1, before[1] + 2, before[2] + 3
    )  # fmt: skip


def test_a_company_with_an_error_row_loads_nothing(db: Session) -> None:
    before = (count(db, Company), count(db, Member), count(db, Vehicle))
    report = run(
        db,
        workbook(
            line("Công ty Sen Vàng", "Trịnh Văn Phúc", "51H-777.88", kind="car"),
            # Plate held by Anh at Acme.
            line("Công ty Sen Vàng", "Lý Thị Quỳnh", "51A-123.45", kind="car"),
            line("Công ty Hoa Mai", "Đỗ Văn Tư", "59-F5 678.12"),
        ),
        dry_run=False,
    )
    sen, mai = report.companies
    assert sen.rows[1].errors == [
        "This plate already belongs to Nguyễn Văn Anh (Công ty TNHH Acme)."
    ]
    assert (sen.loaded, mai.loaded) == (False, True)
    assert service.find_company_by_name(db, BEBEE, "Công ty Sen Vàng") is None
    assert (count(db, Company), count(db, Member), count(db, Vehicle)) == (
        before[0] + 1, before[1] + 1, before[2] + 1
    )  # fmt: skip


def test_a_vehicle_type_that_differs_from_the_saved_one_is_an_error(db: Session) -> None:
    report = run(db, workbook(line("Công ty TNHH Acme", "Nguyễn Văn Anh", "51A-123.45")))
    assert report.companies[0].rows[0].errors == [
        "The vehicle type differs from the saved vehicle with this plate."
    ]


def test_the_sample_file(db: Session) -> None:
    report = run(db, SAMPLE.read_bytes())
    assert (report.sheet, report.month, report.errors) == ("Parking Tháng", nov(1), [])
    assert [(c.name, c.action, len(c.rows)) for c in report.companies] == [
        ("Công ty TNHH Acme", "existing", 4),
        ("Công ty CP Lotus", "existing", 3),
        ("Công ty TNHH Sen Vàng", "new", 2),
    ]
    rows = [r for c in report.companies for r in c.rows]
    assert not any(r.errors for r in rows)
    assert [r.fee_basis for r in rows] == ["full"] * 5 + ["half", "full", "half", "half"]
    # Generated by openpyxl, so the Thuế and Tổng cộng formulas have no saved values.
    assert all(r.warnings == ["VAT or total is blank, so they were not checked."] for r in rows)


def test_api_dry_run_by_default(client: TestClient) -> None:
    with Session(client.app.state.engine) as session:
        parking_seed.seed(session)
    response = client.post(
        "/api/v1/directory/import/parking-list",
        files={"file": ("list.xlsx", workbook(line("Công ty Mới", "Lý Văn A", "59-F5 678.12")))},
        headers={"X-Tenant-Id": str(BEBEE)},
    )
    assert response.status_code == 200
    body = response.json()
    assert (body["dry_run"], body["companies"][0]["loaded"]) == (True, False)
