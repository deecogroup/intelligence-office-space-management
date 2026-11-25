"""Import BeBee's monthly parking list, *Danh sách đăng ký đậu xe tháng* (#26).

The sheet follows Di's template (PDF on #26): a title with the month, the Từ ngày and Đến ngày
lines, a header over two rows (Tính Phí splits into 1 Tháng and 1/2 Tháng), numbered rows, a
TỔNG row and notes. Columns are found by their header text, not their position.

Directory loads the companies, the vehicle owners (Chủ xe, as members without an email) and
the vehicles. The card code, dates and fee columns belong to Parking and Billing: this slice
only reads and checks them. Amounts are checked against Billing's rules, never trusted.

A dry run reads and checks only. A load saves each company in its own transaction, and only
companies none of whose rows has an error. Running the same file again changes nothing:
existing companies, members (same name in the same company) and vehicles (same plate, same
owner) are matched, not created again.
"""

import re
import unicodedata
import uuid
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from io import BytesIO
from zipfile import BadZipFile

from openpyxl import load_workbook
from openpyxl.utils.datetime import from_excel
from openpyxl.utils.exceptions import InvalidFileException
from pydantic import ValidationError
from sqlalchemy import func, select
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
    "thành tiền": "amount",
    "tổng cộng": "total",
    "ghi chú": "note",
}
_HEADER_PREFIXES = {"mã thẻ": "card_code", "thuế": "vat"}
_SUB_HEADERS = {"1 tháng": "fee_full", "1/2 tháng": "fee_half"}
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
_MONEY = re.compile(r"[\d.,\s]+")


def import_parking_list(
    session: Session, tenant_id: uuid.UUID, content: bytes, *, dry_run: bool, actor: str
) -> ImportReport:
    """Read and check the list; unless `dry_run`, load the companies that have no errors."""
    report = _read(content)
    report.dry_run = dry_run
    if report.errors:
        return report
    _check_directory(session, tenant_id, report)
    if not dry_run:
        for company in report.companies:
            _load_company(session, tenant_id, company, actor)
    return report


# Reading the sheet


@dataclass
class _Layout:
    header_row: int
    first_data_row: int
    columns: dict[str, int] = field(default_factory=dict)


def _read(content: bytes) -> ImportReport:
    report = ImportReport(sheet=None, month=None, dry_run=True)
    if len(content) > MAX_BYTES:
        report.errors.append("The file is larger than 5 MB.")
        return report
    try:
        workbook = load_workbook(BytesIO(content), read_only=True, data_only=True)
    except (BadZipFile, InvalidFileException, KeyError, OSError):
        report.errors.append("The file cannot be read. Send an Excel file (.xlsx).")
        return report
    sheet = workbook.worksheets[0]
    report.sheet = sheet.title
    rows = [list(r) for r in sheet.iter_rows(max_row=MAX_ROWS, values_only=True)]
    workbook.close()

    layout = _find_layout(rows)
    if layout is None:
        report.errors.append("No header row was found. Use the monthly parking list template.")
        return report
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
    _check_amounts_agree(report)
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
            for col, name in enumerate(below):
                if name in _SUB_HEADERS:
                    layout.columns[_SUB_HEADERS[name]] = col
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
    warnings: list[str] = []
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
        else:
            if basis is None:
                warnings.append(
                    "Starts or ends on the 15th. The template only covers before and after "
                    "the 15th, so the fee was not checked."
                )
    full, half = _marked(cell("fee_full")), _marked(cell("fee_half"))
    marked = "full" if full and not half else "half" if half and not full else None
    if full and half:
        warnings.append("Both full month and half month are marked.")
    if marked and basis and marked != basis:
        expected = "full month" if basis == "full" else "half month"
        warnings.append(f"From the start and end dates, the fee should be {expected}.")

    amount, vat, total = (
        _money(cell(n), warnings, label)
        for n, label in (("amount", "Amount"), ("vat", "VAT"), ("total", "Total"))
    )
    if amount is not None:
        _, expected_vat, expected_total = billing.calculate_line(Decimal(amount))
        if vat is None or total is None:
            warnings.append("VAT or total is blank, so they were not checked.")
        else:
            if Decimal(vat) != expected_vat:
                warnings.append(f"VAT should be {expected_vat:,.0f} (10% of {amount:,}).")
            if Decimal(total) != expected_total:
                warnings.append(f"Total should be {expected_total:,.0f}.")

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
        fee_basis=marked or basis,
        amount=amount,
        vat=vat,
        total=total,
        note=_text(cell("note")),
        errors=errors,
        warnings=warnings,
    )


def _check_amounts_agree(report: ImportReport) -> None:
    """Rows of the same vehicle type and fee basis should cost the same. The rates are not
    in the system yet (the car rate is still unknown), so the most common amount stands in."""
    rows = [r for c in report.companies for r in c.rows] + report.unassigned_rows
    groups: dict[tuple, list[ImportRow]] = {}
    for row in rows:
        if row.amount is not None and row.vehicle_type and row.fee_basis:
            groups.setdefault((row.vehicle_type, row.fee_basis), []).append(row)
    for group in groups.values():
        usual, count = Counter(r.amount for r in group).most_common(1)[0]
        if count * 2 <= len(group):
            continue
        for row in group:
            if row.amount != usual:
                row.warnings.append(f"Amount differs from the other rows of this type ({usual:,}).")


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
            matches = members.get(row.owner.lower(), [])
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
    rows = session.execute(
        select(func.lower(Member.full_name), Member.id).where(
            Member.tenant_id == tenant_id,
            Member.company_id == company_id,
            Member.deactivated_at.is_(None),
        )
    )
    found: dict[str, list[uuid.UUID]] = {}
    for name, member_id in rows:
        found.setdefault(name, []).append(member_id)
    return found


# Loading


def _load_company(
    session: Session, tenant_id: uuid.UUID, company: ImportCompany, actor: str
) -> None:
    if any(row.errors for row in company.rows):
        return
    try:
        existing = service.find_company_by_name(session, tenant_id, company.name)
        if existing:
            company_id = existing.id
        else:
            company_id = service._add_company(
                session, tenant_id, CompanyCreate(name=company.name), actor
            ).id
        members = {k: v[0] for k, v in _members_by_name(session, tenant_id, company_id).items()}
        for row in company.rows:
            key = row.owner.lower()
            if key not in members:
                data = MemberCreate(company_id=company_id, full_name=row.owner)
                members[key] = service._add_member(session, tenant_id, data, actor).id
            if row.vehicle_action == "new":
                data = VehicleCreate(
                    member_id=members[key],
                    plate=row.plate,
                    vehicle_type=row.vehicle_type,
                    brand_model=row.brand_model,
                )
                service._add_vehicle(session, tenant_id, data, actor)
        session.commit()
        company.loaded = True
    except (BusinessRuleError, ConflictError, NotFoundError, ValidationError) as exc:
        session.rollback()
        company.errors.append(str(exc))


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


def _money(value, warnings: list[str], label: str) -> int | None:
    """Whole VND. Text such as 125,000 or 125.000 is read too."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str) and _MONEY.fullmatch(value.strip()):
        digits = re.sub(r"[.,\s]", "", value)
        if digits:
            return int(digits)
    warnings.append(f"{label} '{_text(value)}' is not a whole VND amount.")
    return None
