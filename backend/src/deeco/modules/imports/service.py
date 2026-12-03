"""Run a data import (#79): find what each sheet holds, check it, and load it in order.

This module owns no tables. Each sheet's columns, checks and writes belong to the module
whose records it holds (Directory: Companies, Members, Vehicles and the monthly parking list);
this one opens the file, finds each sheet's kind, hands the sheets over, commits once per
company and builds the report. It calls only those modules' public functions.

Load order: Companies, Members and Vehicles first, then the monthly parking list, which is
checked again after them so it matches what they added.
"""

import uuid
from collections import Counter
from dataclasses import dataclass

from sqlalchemy.orm import Session

from deeco.core.exceptions import BusinessRuleError
from deeco.modules.directory import parking_list
from deeco.modules.directory import workbook as directory
from deeco.modules.directory.schemas import ImportReport as ParkingListReport
from deeco.modules.directory.schemas import ImportRow as ParkingListRow
from deeco.modules.imports.schemas import (
    ImportKind,
    ImportReport,
    RowReport,
    SheetColumn,
    SheetReport,
)
from deeco.shared.spreadsheet import (
    HEADER_SCAN,
    CellEdit,
    ParsedSheet,
    RawSheet,
    SheetSpec,
    WorkbookError,
    annotate,
    apply_edits,
    find_header,
    fold,
    header_key,
    open_workbook,
    parse_sheet,
    text,
)

# In load order: a member's company and a vehicle's owner are saved first.
SPECS: tuple[SheetSpec, ...] = directory.SHEETS
_BY_KIND = {spec.kind: spec for spec in SPECS}
# Columns only BeBee's monthly parking list (#26) has.
_MONTHLY_LIST = {"xe 04 banh", "xe 02 banh"}
MONTHLY_KIND = "parking-list"
# The templates' instructions sheet (and its usual Vietnamese name): never data.
_GUIDE_NAMES = {"read me", "readme", "huong dan", "instructions"}
MONTHLY_LABEL = "Monthly parking list"
_MONTHLY_COLUMNS = (
    ("company", "Company"),
    ("card_code", "Card code"),
    ("owner", "Owner"),
    ("plate", "Plate"),
    ("brand_model", "Brand"),
    ("car", "Car (04)"),
    ("scooter", "Scooter (02)"),
    ("start_date", "Start"),
    ("end_date", "End"),
    ("fee_basis", "Charged"),
    ("total", "Total (VND)"),
)
_MARKS = {"car": ["1"], "scooter": ["1"]}
_BASES = {"full": "Full month", "half": "Half month"}
_STATUS_NAMES = {
    "new": "New",
    "matched": "Matched",
    "filled": "Filled",
    "error": "Error",
    "skipped": "Skipped",
}


def run_import(
    session: Session,
    tenant_id: uuid.UUID,
    content: bytes,
    *,
    kind: ImportKind | None,
    dry_run: bool,
    actor: str,
    edits: list[CellEdit] | None = None,
) -> ImportReport:
    """Check the file, with staff's corrected cells (`edits`) written in first; unless
    `dry_run`, also save every good row, one company at a time."""
    report = ImportReport(dry_run=dry_run, kind=kind)
    try:
        content = apply_edits(content, edits or [])
    except WorkbookError as exc:
        report.errors.append(str(exc))
        return report
    checked = _check(session, tenant_id, content, kind, report)
    if checked is None:
        return report
    listing = None
    if not dry_run:
        try:
            for group in checked.plan.groups.values():
                directory.load_group(session, tenant_id, group, actor)
                session.commit()
            if checked.monthly:
                listing = _monthly(session, tenant_id, content, checked.monthly, load_as=actor)
        except Exception:
            session.rollback()
            raise
    elif checked.monthly:
        listing = _monthly(session, tenant_id, content, checked.monthly, load_as=None)
    _fill_reports(report, checked.parsed)
    if listing is not None and checked.monthly:
        others = dry_run and any(not sheet.errors for sheet in checked.parsed.values())
        report.sheets.append(_monthly_report(listing, checked.monthly, others))
    report.sheets.sort(key=lambda sheet: sheet.status == "skipped")
    return report


def report_workbook(
    session: Session,
    tenant_id: uuid.UUID,
    content: bytes,
    *,
    kind: ImportKind | None,
    edits: list[CellEdit] | None = None,
) -> bytes:
    """The uploaded workbook, with staff's corrected cells written in, and Status and
    Messages columns on each checked sheet."""
    report = ImportReport(dry_run=True, kind=kind)
    try:
        content = apply_edits(content, edits or [])
    except WorkbookError as exc:
        raise BusinessRuleError(str(exc)) from exc
    checked = _check(session, tenant_id, content, kind, report)
    if checked is None:
        raise BusinessRuleError(" ".join(report.errors) or "The file cannot be read.")
    notes = {
        sheet.title: (
            sheet.header_row,
            {
                row.number: (
                    _STATUS_NAMES[row.result.status],
                    " ".join([*row.result.errors, *row.result.warnings]),
                )
                for row in sheet.rows
            },
        )
        for sheet in checked.parsed.values()
        if sheet.header_row > 0 and not sheet.errors
    }
    if checked.monthly:
        listing = _monthly(session, tenant_id, content, checked.monthly, load_as=None)
        if listing.header_row and not listing.errors:
            notes[checked.monthly] = (
                listing.header_row,
                {
                    row.row: (
                        _STATUS_NAMES[_monthly_status(row)],
                        " ".join([*row.errors, *row.warnings]),
                    )
                    for row in _monthly_rows(listing)
                },
            )
    return annotate(content, notes)


# Reading and checking


@dataclass
class _Checked:
    parsed: dict[str, ParsedSheet]
    plan: directory.DirectoryPlan
    # The monthly parking list's sheet, read by Directory's #26 importer after the others.
    monthly: str | None


def _check(
    session: Session,
    tenant_id: uuid.UUID,
    content: bytes,
    kind: ImportKind | None,
    report: ImportReport,
) -> _Checked | None:
    try:
        sheets, hidden = open_workbook(content)
    except WorkbookError as exc:
        report.errors.append(str(exc))
        return None

    found: dict[str, list[RawSheet]] = {}
    monthly: list[str] = []
    for raw in sheets:
        detected = _detect(raw)
        if fold(raw.title) in _GUIDE_NAMES:
            report.sheets.append(_skipped(raw.title, "Instructions, skipped."))
        elif detected == MONTHLY_KIND:
            monthly.append(raw.title)
        elif detected is None:
            report.sheets.append(_skipped(raw.title, "Not recognised, skipped."))
        else:
            found.setdefault(detected.kind, []).append(raw)
    for title in hidden:
        report.sheets.append(_skipped(title, "Hidden sheet, skipped."))

    if kind is not None:
        found = _only_kind(found, sheets, monthly, kind, report)
        if found is None:
            return None
        monthly = []
    elif len(monthly) > 1:
        titles = " and ".join(monthly)
        for title in monthly:
            report.sheets.append(
                SheetReport(
                    name=title,
                    kind=MONTHLY_KIND,
                    label=MONTHLY_LABEL,
                    status="error",
                    errors=[
                        f"Two sheets hold a monthly parking list: {titles}. Import them one "
                        "at a time on the Monthly parking list tab."
                    ],
                )
            )
        monthly = []

    parsed: dict[str, ParsedSheet] = {}
    for spec in SPECS:
        raws = found.get(spec.kind, [])
        if len(raws) > 1:
            titles = " and ".join(r.title for r in raws)
            for raw in raws:
                report.sheets.append(
                    SheetReport(
                        name=raw.title,
                        kind=spec.kind,
                        label=spec.label,
                        status="error",
                        errors=[f"Two sheets hold {spec.label}: {titles}. Merge them into one."],
                    )
                )
        elif raws:
            parsed[spec.kind] = parse_sheet(raws[0], spec)

    good = {k: sheet for k, sheet in parsed.items() if not sheet.errors}
    plan = directory.check_sheets(session, tenant_id, good)
    # The checks read with this session; nothing is written until the load.
    report.sheets[:0] = [_sheet_report(sheet) for sheet in parsed.values()]
    return _Checked(parsed, plan, monthly[0] if monthly else None)


def _detect(raw: RawSheet) -> SheetSpec | str | None:
    """The sheet's kind: the monthly parking list first (its headers overlap the Vehicles
    sheet's), then the sheet's name, then its header row."""
    for _, cells in raw.rows[:HEADER_SCAN]:
        if _MONTHLY_LIST & {header_key(c) for c in cells}:
            return MONTHLY_KIND
    for spec in SPECS:
        if spec.named(raw.title):
            return spec
    best, score = None, (0, 0)
    for spec in SPECS:
        index, columns = find_header(raw.rows, spec)
        if index < 0:
            continue
        candidate = (len(spec.required), len(columns))
        if candidate > score:
            best, score = spec, candidate
    return best


def _only_kind(
    found: dict[str, list[RawSheet]],
    sheets: list[RawSheet],
    monthly: list[str],
    kind: ImportKind,
    report: ImportReport,
) -> dict[str, list[RawSheet]] | None:
    """For one tab's import: the sheet of that kind, or the file's only sheet."""
    spec = _BY_KIND[kind]
    report.sheets.clear()
    if kind in found:
        return {kind: found[kind]}
    if len(sheets) == 1 and monthly:
        report.errors.append(
            "This is the monthly parking list. Import it on the Monthly parking list tab."
        )
        return None
    if len(sheets) == 1:
        return {kind: sheets}
    report.errors.append(
        f"No {spec.label} sheet was found. Name the sheet {spec.label}, or send a file "
        "with only that sheet."
    )
    return None


def _monthly(
    session: Session, tenant_id: uuid.UUID, content: bytes, title: str, *, load_as: str | None
) -> ParkingListReport:
    """Read and check the monthly parking list on sheet `title`; with `load_as` (the actor),
    also load its good rows, committing once per company."""
    listing = parking_list.read_parking_list(content, title)
    listing.dry_run = load_as is None
    if listing.errors:
        return listing
    parking_list.check_parking_list(session, tenant_id, listing)
    if load_as is not None:
        for company in listing.companies:
            parking_list.load_parking_company(session, tenant_id, company, load_as)
            session.commit()
    return listing


def _monthly_rows(listing: ParkingListReport) -> list[ParkingListRow]:
    rows = [row for company in listing.companies for row in company.rows]
    return sorted([*rows, *listing.unassigned_rows], key=lambda row: row.row)


def _monthly_status(row: ParkingListRow) -> str:
    if row.errors:
        return "error"
    return "new" if "new" in (row.member_action, row.vehicle_action) else "matched"


def _monthly_report(listing: ParkingListReport, title: str, others: bool) -> SheetReport:
    sheet = SheetReport(
        name=title,
        kind=MONTHLY_KIND,
        label=MONTHLY_LABEL,
        detail=f"Month {listing.month:%m/%Y}" if listing.month else None,
        status="error" if listing.errors else "checked",
        errors=list(listing.errors),
    )
    if listing.errors:
        return sheet
    if others:
        sheet.warnings.append(
            "Checked against Directory as it is now: a company, owner or vehicle that another "
            "sheet adds shows as New here, and is matched when loading."
        )
    sheet.columns = [
        SheetColumn(
            field=field,
            label=label,
            column=listing.columns.get(field),
            choices=_MARKS.get(field, []),
        )
        for field, label in _MONTHLY_COLUMNS
    ]
    sheet.rows = [
        RowReport(
            row=row.row,
            key=" · ".join(v for v in (row.company, row.owner, row.plate) if v) or None,
            status=_monthly_status(row),
            cells={
                "company": row.company,
                "card_code": row.card_code,
                "owner": row.owner,
                "plate": row.plate,
                "brand_model": row.brand_model,
                "car": "1" if row.vehicle_type == "car" else None,
                "scooter": "1" if row.vehicle_type == "scooter" else None,
                "start_date": text(row.start_date),
                "end_date": text(row.end_date),
                "fee_basis": _BASES.get(row.fee_basis or ""),
                "total": f"{row.total:,}" if row.total is not None else None,
            },
            errors=row.errors,
            warnings=row.warnings,
            loaded=row.loaded,
        )
        for row in _monthly_rows(listing)
    ]
    sheet.counts = dict(Counter(r.status for r in sheet.rows))
    sheet.loaded = sum(r.loaded for r in sheet.rows)
    return sheet


def _skipped(title: str, note: str) -> SheetReport:
    return SheetReport(name=title, kind=None, label=None, status="skipped", warnings=[note])


def _sheet_report(sheet: ParsedSheet) -> SheetReport:
    return SheetReport(
        name=sheet.title,
        kind=sheet.spec.kind,
        label=sheet.spec.label,
        status="error" if sheet.errors else "checked",
        errors=list(sheet.errors),
        warnings=list(sheet.warnings),
    )


def _fill_reports(report: ImportReport, parsed: dict[str, ParsedSheet]) -> None:
    for sheet_report in report.sheets:
        sheet = parsed.get(sheet_report.kind or "")
        if sheet is None or sheet.title != sheet_report.name or sheet_report.status != "checked":
            continue
        sheet_report.columns = [
            SheetColumn(
                field=column.field,
                label=column.label,
                column=sheet.columns[column.field] + 1,
                choices=list(column.choices),
            )
            for column in sheet.spec.columns
            if column.field in sheet.columns
        ]
        sheet_report.rows = [
            RowReport(
                row=row.number,
                key=row.result.key,
                status=row.result.status,
                cells={
                    column.field: text(row.cell(column.field)) for column in sheet_report.columns
                },
                errors=row.result.errors,
                warnings=row.result.warnings,
                loaded=row.result.loaded,
            )
            for row in sheet.rows
        ]
        sheet_report.counts = dict(Counter(r.status for r in sheet_report.rows))
        sheet_report.loaded = sum(r.loaded for r in sheet_report.rows)
