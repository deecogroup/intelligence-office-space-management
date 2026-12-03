"""Import BeBee's monthly parking list, *Danh sách đăng ký đậu xe tháng* (#26).

The sheet follows Di's template (PDF on #26): a title with the month, the Từ ngày and Đến ngày
lines, a header over two rows (Tính Phí splits into 1 Tháng and 1/2 Tháng), numbered rows, a
TỔNG row and notes. Columns are found by their header text, not their position.

Directory loads the companies, the vehicle owners (Chủ xe, as members without an email) and
the vehicles. The card code and dates belong to Parking: this slice only reads and checks them.
The money columns (the 1 Tháng and 1/2 Tháng ticks, Thành tiền, Thuế, Tổng cộng) are not read:
the full or half month follows from the dates, and the amount, VAT and total are worked out
from Billing's rate card, for staff to see. They are never saved.

A dry run reads and checks only. A load saves every row without an error, each in its own
savepoint, and commits once per company (#79: a row with an error no longer holds back its
company). Running the same file again changes nothing: existing companies, members (same name
in the same company, ignoring case and accents) and vehicles (same plate, same owner) are
matched, not created again.

The whole-workbook import (#79) reads the list from a sheet of a larger file: it calls
`read_parking_list`, `check_parking_list` and `load_parking_company`, and commits itself.
"""

import re
import unicodedata
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime
from io import BytesIO
from zipfile import BadZipFile

from openpyxl import load_workbook
from openpyxl.utils.datetime import from_excel
from openpyxl.utils.exceptions import InvalidFileException
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from deeco.core.exceptions import BusinessRuleError, ConflictError, NotFoundError
from deeco.modules.billing import service as billing
from deeco.modules.directory import service
from deeco.modules.directory.models import Member
from deeco.modules.directory.schemas import (
    CompanyCreate,
    ImportCompany,
    ImportReport,
    ImportRow,
    MemberCreate,
    VehicleCreate,
)
from deeco.shared.spreadsheet import fold

MAX_BYTES = 5 * 1024 * 1024
# The template has 21 numbered rows; real lists may be longer, but not unbounded.
MAX_ROWS = 2000
# The longest text Directory stores in a name or model field.
MAX_TEXT = 200

# Header text (lower-case, single spaces) to field. Prefixes allow "Mã Thẻ (Tòa nhà cấp)" and
# "Thuế (10%)".
_HEADERS = {
    "stt": "stt",
    "tên cty": "company",
    "chủ xe": "owner",
    "số xe": "plate",
    "loại nhãn hiệu xe": "brand_model",
    "xe 04 bánh": "car",
    "xe 02 bánh": "scooter",
    "ngày bắt đầu": "start_date",
    "ngày kết thúc": "end_date",
    "ghi chú": "note",
}
_HEADER_PREFIXES = {"mã thẻ": "card_code"}
# The second header row under Tính Phí. Only used to find where the data starts.
_SUB_HEADERS = ("1 tháng", "1/2 tháng")
_REQUIRED = ("company", "owner", "plate", "car", "scooter", "start_date")
# Column names in English, for messages.
_COLUMN_NAMES = {
    "company": "Company",
    "owner": "Owner",
    "plate": "Plate",
    "car": "Car",
    "scooter": "Scooter",
    "start_date": "Start date",
}
_ROW_IDENTITY = ("company", "card_code", "owner", "plate", "brand_model", "start_date", "end_date")

_MONTH_IN_TITLE = re.compile(r"tháng\s+(\d{1,2})/(\d{4})")
_FROM_DATE = re.compile(r"từ ngày:?\s*(\d{1,2}/\d{1,2}/\d{4})")
_DATE = re.compile(r"(\d{1,2})/(\d{1,2})/(\d{4})")
_LOAD_ERRORS = (BusinessRuleError, ConflictError, NotFoundError, ValidationError)


def import_parking_list(
    session: Session, tenant_id: uuid.UUID, content: bytes, *, dry_run: bool, actor: str
) -> ImportReport:
    """Read and check the list; unless `dry_run`, load every row without an error,
    committing once per company."""
    report = read_parking_list(content)
    report.dry_run = dry_run
    if report.errors:
        return report
    check_parking_list(session, tenant_id, report)
    if not dry_run:
        try:
            for company in report.companies:
                load_parking_company(session, tenant_id, company, actor)
                session.commit()
        except Exception:
            session.rollback()
            raise
    return report


def check_parking_list(session: Session, tenant_id: uuid.UUID, report: ImportReport) -> None:
    """Price the rows from the rate card and match them against Directory. Reads only."""
    _price_rows(session, tenant_id, report)
    _check_directory(session, tenant_id, report)


# Reading the sheet


@dataclass
class _Layout:
    header_row: int
    first_data_row: int
    columns: dict[str, int] = field(default_factory=dict)


def read_parking_list(content: bytes, sheet: str | None = None) -> ImportReport:
    """Read the list from the sheet named `sheet`; without a name, from the first visible
    sheet that has the template's header (or the first sheet, to say what is missing)."""
    report = ImportReport(sheet=None, month=None, dry_run=True)
    if len(content) > MAX_BYTES:
        report.errors.append("The file is larger than 5 MB.")
        return report
    try:
        workbook = load_workbook(BytesIO(content), read_only=True, data_only=True)
    except (BadZipFile, InvalidFileException, KeyError, OSError, ValueError):
        report.errors.append("The file cannot be read. Send an Excel file (.xlsx).")
        return report
    rows: list[list] = []
    layout = None
    try:
        if sheet is not None and sheet not in workbook.sheetnames:
            report.errors.append(f"The file has no sheet named {sheet}.")
            return report
        candidates = [workbook[sheet]] if sheet is not None else workbook.worksheets
        for index, worksheet in enumerate(candidates):
            if index and worksheet.sheet_state != "visible":
                continue
            found = [list(r) for r in worksheet.iter_rows(max_row=MAX_ROWS, values_only=True)]
            found_layout = _find_layout(found)
            if index == 0 or found_layout is not None:
                report.sheet, rows, layout = worksheet.title, found, found_layout
            if found_layout is not None:
                break
    finally:
        workbook.close()

    if layout is None:
        report.errors.append("No header row was found. Use the monthly parking list template.")
        return report
    report.header_row = layout.header_row + 1
    report.columns = {name: col + 1 for name, col in layout.columns.items()}
    missing = [name for name in _REQUIRED if name not in layout.columns]
    if missing:
        report.errors.append(f"Missing columns: {', '.join(_COLUMN_NAMES[n] for n in missing)}.")
        return report
    report.month = _find_month(rows[: layout.header_row])
    if report.month is None:
        report.errors.append(
            "The month was not found in the title or in the start date line of the template."
        )
        return report

    by_company: dict[str, ImportCompany] = {}
    plates: dict[str, int] = {}
    for index in range(layout.first_data_row, len(rows)):
        cells = rows[index]
        if any(_norm(v) == "tổng" for v in cells):
            break
        row = _read_row(cells, index + 1, layout, report.month)
        if row is None:
            continue
        if row.plate:
            plate = service.normalize_plate(row.plate)
            if plate in plates:
                row.errors.append(f"Same plate as row {plates[plate]}.")
            else:
                plates[plate] = row.row
        if row.company is None:
            report.unassigned_rows.append(row)
            continue
        key = row.company.lower()
        company = by_company.setdefault(key, ImportCompany(name=row.company, action="new", rows=[]))
        company.rows.append(row)
    report.companies = list(by_company.values())
    return report


def _find_layout(rows: list[list]) -> _Layout | None:
    for index, cells in enumerate(rows[:30]):
        names = [_norm(v) for v in cells]
        if "tên cty" not in names:
            continue
        layout = _Layout(header_row=index, first_data_row=index + 1)
        for col, name in enumerate(names):
            if name in _HEADERS:
                layout.columns[_HEADERS[name]] = col
            for prefix, key in _HEADER_PREFIXES.items():
                if name.startswith(prefix):
                    layout.columns[key] = col
        if index + 1 < len(rows):
            below = [_norm(v) for v in rows[index + 1]]
            if any(name in _SUB_HEADERS for name in below):
                layout.first_data_row = index + 2
        return layout
    return None


def _find_month(rows: list[list]) -> date | None:
    texts = [_norm(v) for cells in rows for v in cells if v is not None]
    for value in texts:
        if match := _MONTH_IN_TITLE.search(value):
            month, year = int(match[1]), int(match[2])
            if 1 <= month <= 12:
                return date(year, month, 1)
    for value in texts:
        if match := _FROM_DATE.search(value):
            try:
                return _strict_date(match[1]).replace(day=1)
            except ValueError:
                return None
    return None


def _read_row(cells: list, number: int, layout: _Layout, month: date) -> ImportRow | None:
    def cell(name: str):
        col = layout.columns.get(name)
        return cells[col] if col is not None and col < len(cells) else None

    # Empty numbered rows may still hold formulas (Thuế, Tổng cộng), so only these count.
    if all(_text(cell(n)) is None for n in _ROW_IDENTITY):
        return None

    errors: list[str] = []
    company, owner, plate = _text(cell("company")), _text(cell("owner")), _text(cell("plate"))
    brand_model = _text(cell("brand_model"))
    if company is None:
        errors.append("Company name is missing.")
    if owner is None:
        errors.append("Owner is missing.")
    if plate is None:
        errors.append("Plate is missing.")
    elif not service.check_plate_format(service.normalize_plate(plate)):
        errors.append(
            f"Plate {plate} is not in the Vietnamese format. Confirm it and add it by hand."
        )
    for label, value in (
        ("Company name", company),
        ("Owner", owner),
        ("Make and model", brand_model),
    ):
        if value is not None and len(value) > MAX_TEXT:
            errors.append(f"{label} is longer than {MAX_TEXT} characters.")

    car, scooter = _marked(cell("car")), _marked(cell("scooter"))
    vehicle_type = "car" if car and not scooter else "scooter" if scooter and not car else None
    if vehicle_type is None:
        errors.append("Mark exactly one vehicle type: car or scooter.")

    start, start_error = _date_cell(cell("start_date"), "Start date")
    end, end_error = _date_cell(cell("end_date"), "End date")
    errors += [e for e in (start_error, end_error) if e]
    if start is None and start_error is None:
        errors.append("Start date is missing.")

    basis = None
    if start is not None and not start_error and not end_error:
        try:
            basis = billing.fee_basis(month, start, end)
        except ValueError:
            errors.append(f"The start and end dates do not fit the month {month:%m/%Y}.")

    return ImportRow(
        row=number,
        stt=_text(cell("stt")),
        company=company,
        card_code=_text(cell("card_code")),
        owner=owner,
        plate=plate,
        brand_model=brand_model,
        vehicle_type=vehicle_type,
        start_date=start,
        end_date=end,
        fee_basis=basis,
        note=_text(cell("note")),
        errors=errors,
    )


def _price_rows(session: Session, tenant_id: uuid.UUID, report: ImportReport) -> None:
    """Fill each row's amount, VAT and total from the rate card, as Billing will charge them.
    Shown to staff, never saved. A row whose rate is not set gets a warning instead."""
    rates = {
        (rate.vehicle_type, rate.billing_unit): rate.amount
        for rate in billing.list_rate_cards(session, tenant_id)
    }
    for row in [r for c in report.companies for r in c.rows] + report.unassigned_rows:
        if row.vehicle_type is None or row.fee_basis is None:
            continue
        rate = rates.get((row.vehicle_type, f"{row.fee_basis}_month"))
        if rate is None:
            row.warnings.append(
                f"No {row.vehicle_type} {row.fee_basis}-month rate is set under Billing rates, "
                "so the amount is not shown."
            )
            continue
        amount, vat, total = billing.calculate_line(rate)
        row.amount, row.vat, row.total = int(amount), int(vat), int(total)


# Checking against the directory


def _check_directory(session: Session, tenant_id: uuid.UUID, report: ImportReport) -> None:
    for company in report.companies:
        existing = service.find_company_by_name(session, tenant_id, company.name)
        company.action = "existing" if existing else "new"
        if existing and existing.deactivated_at is not None:
            for row in company.rows:
                row.errors.append("The company is deactivated. Reactivate it first.")
            continue
        members = _members_by_name(session, tenant_id, existing.id) if existing else {}
        for row in company.rows:
            if row.errors:
                continue
            matches = members.get(fold(row.owner), [])
            if len(matches) > 1:
                row.errors.append(f"The company has {len(matches)} members named {row.owner}.")
                continue
            member_id = matches[0] if matches else None
            row.member_action = "existing" if member_id else "new"
            holder = service.find_vehicle_by_plate(session, tenant_id, row.plate)
            if holder is None:
                row.vehicle_action = "new"
            elif holder.member.id == member_id:
                row.vehicle_action = "existing"
                if holder.vehicle_type != row.vehicle_type:
                    row.errors.append(
                        "The vehicle type differs from the saved vehicle with this plate."
                    )
            else:
                row.errors.append(
                    f"This plate already belongs to {holder.member.full_name} "
                    f"({holder.company.name})."
                )
            if row.errors:
                row.member_action = row.vehicle_action = None


def _members_by_name(
    session: Session, tenant_id: uuid.UUID, company_id: uuid.UUID
) -> dict[str, list[uuid.UUID]]:
    """The company's active members by name, ignoring case and accents (#79): "Nguyen Van An"
    in the list matches "Nguyễn Văn An" in Directory."""
    rows = session.execute(
        select(Member.full_name, Member.id).where(
            Member.tenant_id == tenant_id,
            Member.company_id == company_id,
            Member.deactivated_at.is_(None),
        )
    )
    found: dict[str, list[uuid.UUID]] = {}
    for name, member_id in rows:
        found.setdefault(fold(name), []).append(member_id)
    return found


# Loading


def load_parking_company(
    session: Session, tenant_id: uuid.UUID, company: ImportCompany, actor: str
) -> None:
    """Save the company's rows that have no error, each in a savepoint: a row the database
    refuses gets the reason as an error, and the other rows still load. Flush only: the
    caller commits."""
    good = [row for row in company.rows if not row.errors]
    if not good:
        return
    existing = service.find_company_by_name(session, tenant_id, company.name)
    if existing:
        company_id = existing.id
    else:
        try:
            with session.begin_nested():
                company_id = service._add_company(
                    session, tenant_id, CompanyCreate(name=company.name), actor
                ).id
        except _LOAD_ERRORS as exc:
            company.errors.append(str(exc))
            for row in good:
                _refused(row, f"the company could not be added: {exc}")
            return
    # A name two saved members share was an error at the check, so it does not load here.
    members = {
        name: ids[0]
        for name, ids in _members_by_name(session, tenant_id, company_id).items()
        if len(ids) == 1
    }
    for row in good:
        key = fold(row.owner)
        try:
            with session.begin_nested():
                member_id = members.get(key)
                if member_id is None:
                    data = MemberCreate(company_id=company_id, full_name=row.owner)
                    member_id = service._add_member(session, tenant_id, data, actor).id
                if row.vehicle_action == "new":
                    vehicle = VehicleCreate(
                        member_id=member_id,
                        plate=row.plate,
                        vehicle_type=row.vehicle_type,
                        brand_model=row.brand_model,
                    )
                    service._add_vehicle(session, tenant_id, vehicle, actor)
        except _LOAD_ERRORS as exc:
            _refused(row, str(exc))
            continue
        members[key] = member_id
        row.loaded = True
    company.loaded = any(row.loaded for row in company.rows)


def _refused(row: ImportRow, reason: str) -> None:
    row.errors.append(f"Not saved: {reason}")
    row.member_action = row.vehicle_action = None


# Cell values


def _norm(value) -> str:
    if value is None:
        return ""
    return " ".join(unicodedata.normalize("NFC", str(value)).split()).lower()


def _text(value) -> str | None:
    if value is None:
        return None
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, datetime):
        value = value.date()
    if isinstance(value, date):
        return f"{value:%d/%m/%Y}"
    text = " ".join(unicodedata.normalize("NFC", str(value)).split())
    return text or None


def _marked(value) -> bool:
    text = _text(value)
    return text is not None and text not in ("0", "-")


def _strict_date(text: str) -> date:
    """dd/mm/yyyy only (decided 25 Nov 2026)."""
    match = _DATE.fullmatch(text.strip())
    if not match:
        raise ValueError(text)
    return date(int(match[3]), int(match[2]), int(match[1]))


def _date_cell(value, label: str) -> tuple[date | None, str | None]:
    if value is None or (isinstance(value, str) and not value.strip()):
        return None, None
    if isinstance(value, datetime):
        return value.date(), None
    if isinstance(value, date):
        return value, None
    if isinstance(value, int | float) and not isinstance(value, bool):
        try:
            return from_excel(value).date(), None
        except (ValueError, OverflowError, AttributeError):
            pass
    else:
        try:
            return _strict_date(str(value)), None
        except ValueError:
            pass
    return None, f"{label} '{_text(value)}' is not a dd/mm/yyyy date."
