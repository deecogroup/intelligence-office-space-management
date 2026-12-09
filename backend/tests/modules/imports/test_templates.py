"""The downloadable templates (#79): in step with the reader, and good examples pass the check."""

from io import BytesIO
from pathlib import Path

import pytest
from openpyxl import load_workbook
from sqlalchemy.orm import Session

from deeco.modules.directory.parking_list import read_parking_list
from deeco.modules.imports import service
from deeco.modules.imports.service import SPECS
from deeco.modules.imports.templates import (
    GUIDE_TITLE,
    MONTHLY_SHEET,
    build_templates,
    header_text,
)

from .conftest import BEBEE

PUBLIC = Path(__file__).resolve().parents[4] / "frontend" / "public" / "templates"
BUILT = build_templates()


def headers(content: bytes) -> dict[str, list]:
    wb = load_workbook(BytesIO(content), read_only=True)
    found = {ws.title: [c.value for c in next(ws.iter_rows(max_row=1))] for ws in wb.worksheets}
    wb.close()
    return found


@pytest.mark.parametrize("name", sorted(BUILT))
def test_the_committed_template_is_up_to_date(name: str) -> None:
    """Run `uv run --locked python scripts/import_templates.py` when this fails."""
    committed = PUBLIC / name
    assert committed.exists(), f"{name} is missing from frontend/public/templates"
    assert headers(committed.read_bytes()) == headers(BUILT[name])


def test_headers_are_the_reader_columns() -> None:
    sheets = headers(BUILT["import-workbook-template.xlsx"])
    assert list(sheets) == [GUIDE_TITLE, "Companies", "Members", "Vehicles", "Parking spaces"]
    for spec in SPECS:
        assert sheets[spec.label] == [header_text(c) for c in spec.columns]
    assert sheets["Members"][:2] == ["Company *", "Full name *"]
    assert headers(BUILT["parking-space-list-template.xlsx"]) == {
        GUIDE_TITLE: headers(BUILT["parking-space-list-template.xlsx"])[GUIDE_TITLE],
        "Parking spaces": sheets["Parking spaces"],
    }


def fill_examples(content: bytes) -> bytes:
    """The template with one row of each column's example under every data header."""
    wb = load_workbook(BytesIO(content))
    for spec in SPECS:
        if spec.label in wb.sheetnames:
            ws = wb[spec.label]
            for col, column in enumerate(spec.columns, start=1):
                ws.cell(2, col, column.example)
    buffer = BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


def test_the_empty_templates_check_cleanly(db: Session) -> None:
    for name, kind in (
        ("import-workbook-template.xlsx", None),
        ("company-list-template.xlsx", "companies"),
        ("member-list-template.xlsx", "members"),
        ("vehicle-list-template.xlsx", "vehicles"),
        ("parking-space-list-template.xlsx", "spaces"),
    ):
        report = service.run_import(
            db, BEBEE, BUILT[name], kind=kind, dry_run=True, actor="staff-1"
        )
        assert report.errors == [], name
        assert all(s.status in ("checked", "skipped") for s in report.sheets), name
        assert all(not s.rows for s in report.sheets), name


def test_the_examples_pass_the_check(db: Session) -> None:
    content = fill_examples(BUILT["import-workbook-template.xlsx"])
    report = service.run_import(db, BEBEE, content, kind=None, dry_run=True, actor="staff-1")
    statuses = {s.name: s.status for s in report.sheets}
    assert statuses == {
        "Companies": "checked",
        "Members": "checked",
        "Vehicles": "checked",
        "Parking spaces": "checked",
        GUIDE_TITLE: "skipped",
    }
    for sheet in report.sheets:
        for row in sheet.rows:
            assert (row.status, row.errors) == ("new", []), (sheet.name, row)
    (space,) = next(s for s in report.sheets if s.name == "Parking spaces").rows
    # The example holder is the Vehicles sheet's example scooter.
    assert space.linked_status == "new"


def test_the_monthly_template_reads_once_the_month_is_written() -> None:
    blank = read_parking_list(BUILT["monthly-parking-list-template.xlsx"])
    assert blank.sheet == MONTHLY_SHEET
    assert blank.header_row == 4
    # Until the month is written, the list says so and reads nothing.
    assert blank.errors == [
        "The month was not found in the title or in the start date line of the template."
    ]

    wb = load_workbook(BytesIO(BUILT["monthly-parking-list-template.xlsx"]))
    ws = wb[MONTHLY_SHEET]
    ws["A1"] = "DANH SÁCH ĐĂNG KÝ ĐẬU XE THÁNG 12/2026"
    for col, value in zip(
        "BDEFHI",
        ("Công ty Mới", "Lý Văn A", "59-F5 678.12", "Honda Lead", 1, "01/12/2026"),
        strict=True,
    ):
        ws[f"{col}6"] = value
    buffer = BytesIO()
    wb.save(buffer)
    listing = read_parking_list(buffer.getvalue())
    assert listing.errors == []
    (row,) = [r for c in listing.companies for r in c.rows]
    assert (row.row, row.owner, row.vehicle_type, row.fee_basis, row.errors) == (
        6,
        "Lý Văn A",
        "scooter",
        "full",
        [],
    )
