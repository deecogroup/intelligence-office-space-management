"""Run a data import (#79): find what each sheet holds, check it, and load it in order.

This module owns no tables. Each sheet's columns, checks and writes belong to the module
whose records it holds (Directory: Companies, Members, Vehicles and the monthly parking list;
Parking: Parking spaces and their holders); this one opens the file, finds each sheet's kind,
hands the sheets over, commits once per company and once per zone, and builds the report. It
calls only those modules' public functions.

Load order: Companies, Members and Vehicles, then Parking spaces (each zone's new spaces still
free are offered to the queue after its commit), then the monthly parking list, which is
checked again after them so it matches what they added.
"""

import uuid
from collections import Counter
from dataclasses import dataclass

from sqlalchemy.orm import Session

from deeco.core.exceptions import BusinessRuleError
from deeco.modules.channels import service as channels
from deeco.modules.directory import parking_list
from deeco.modules.directory import service as directory_service
from deeco.modules.directory import workbook as directory
from deeco.modules.directory.schemas import ImportReport as ParkingListReport
from deeco.modules.directory.schemas import ImportRow as ParkingListRow
from deeco.modules.imports.schemas import (
    BillingGap,
    ImportEffects,
    ImportKind,
    ImportReport,
    RowReport,
    SheetColumn,
    SheetReport,
)
from deeco.modules.parking import sheets as parking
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
    same_text,
    text,
)

# In load order: a member's company and a vehicle's owner are saved first, and a space's
# holder before the space.
SPECS: tuple[SheetSpec, ...] = (*directory.SHEETS, parking.SPACES)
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
_WILL_LOAD = ("new", "matched", "filled")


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
    if dry_run:
        report.effects = _effects(session, tenant_id, checked)
    else:
        try:
            for group in checked.plan.groups.values():
                directory.load_group(session, tenant_id, group, actor)
                session.commit()
            if checked.spaces is not None:
                for zone in checked.spaces.zones.values():
                    parking.load_zone(session, tenant_id, zone, actor)
                    session.commit()
                    report.effects.offers += parking.offer_new_spaces(
                        session, tenant_id, zone, actor
                    )
                    session.commit()
            if checked.monthly:
                listing = _monthly(session, tenant_id, content, checked.monthly, load_as=actor)
        except Exception:
            session.rollback()
            raise
    if dry_run and checked.monthly:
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
            {row.number: _row_note(sheet, row) for row in sheet.rows},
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


def _row_note(sheet: ParsedSheet, row) -> tuple[str, str]:
    """The Status and Messages cells of a row in the downloaded file."""
    result, linked = row.result, row.result.linked
    status = _STATUS_NAMES[result.status]
    messages = [*result.errors, *result.warnings]
    if linked is not None:
        label = sheet.spec.linked_label
        status = f"{status} · {label}: {_STATUS_NAMES[linked.status]}"
        messages += [f"{label}: {m}" for m in (*linked.errors, *linked.warnings)]
    return status, " ".join(messages)


@dataclass
class _Checked:
    parsed: dict[str, ParsedSheet]
    plan: directory.DirectoryPlan
    # The monthly parking list's sheet, read by Directory's #26 importer after the others.
    monthly: str | None
    spaces: parking.SpacesPlan | None = None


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
    spaces = None
    if parking.SPACES.kind in good:
        spaces = parking.check_spaces(
            session, tenant_id, good[parking.SPACES.kind], _file_vehicles(good, plan)
        )
    # The checks read with this session; nothing is written until the load.
    report.sheets[:0] = [_sheet_report(sheet) for sheet in parsed.values()]
    return _Checked(parsed, plan, monthly[0] if monthly else None, spaces)


def _file_vehicles(
    good: dict[str, ParsedSheet], plan: directory.DirectoryPlan
) -> dict[str, parking.FileVehicle]:
    """The Vehicles sheet's rows by plate, for the Parking spaces sheet's holders."""
    sheet = good.get(directory.VEHICLES.kind)
    if sheet is None:
        return {}
    plans = {v.row.number: (g, v) for g in plan.groups.values() for v in g.vehicles}
    found: dict[str, parking.FileVehicle] = {}
    for row in sheet.rows:
        plate = text(row.cell("plate"))
        if not plate or not (plate := directory_service.normalize_plate(plate)):
            continue
        group, vehicle = plans.get(row.number, (None, None))
        create = (group.create or {}) if group else {}
        found[plate] = parking.FileVehicle(
            row=row.number,
            will_load=row.result.status in _WILL_LOAD,
            vehicle_type=(vehicle.create or {}).get("vehicle_type") if vehicle else None,
            company=group.name if group else text(row.cell("company")) or "",
            company_id=group.company_id if group else None,
            space_limits={
                "car": create.get("car_space_limit"),
                "scooter": create.get("scooter_space_limit"),
            },
        )
    return found


def _effects(session: Session, tenant_id: uuid.UUID, checked: _Checked) -> ImportEffects:
    """What the load will set off, for the check screen's What will happen box."""
    effects = ImportEffects()
    if checked.spaces is not None:
        effects.offers = parking.offers_planned(session, tenant_id, checked.spaces)
        effects.billing_gaps = _billing_gaps(session, tenant_id, checked)
    emails = {
        email
        for group in checked.plan.groups.values()
        for member in group.members
        if member.row.result.status in ("new", "filled")
        and (email := (member.create or {}).get("email") or member.fill.get("email"))
    }
    effects.resumed_requests = channels.count_waiting_on_senders(
        session, tenant_id, "email", emails
    )
    return effects


def _billing_gaps(session: Session, tenant_id: uuid.UUID, checked: _Checked) -> list[BillingGap]:
    """Companies with holders in the file that miss what payment notices need: a notice
    email (notices are held as "no address"), a tax code or a billing address. What the file
    adds to the company counts."""
    groups = {same_text(g.name): g for g in checked.plan.groups.values()}
    companies: dict[str, tuple[str, uuid.UUID | None]] = {}
    for holder in checked.spaces.holders():
        companies.setdefault(same_text(holder.company), (holder.company, holder.company_id))
    saved = directory_service.get_companies(
        session, tenant_id, {cid for _, cid in companies.values() if cid}
    )
    gaps = []
    for key, (name, company_id) in companies.items():
        group = groups.get(key)
        added = {**((group.create or {}) if group else {}), **(group.fill if group else {})}
        company = saved.get(company_id) if company_id else None
        has_email = bool(group and group.emails) or bool(
            company_id and directory_service.get_notice_recipients(session, tenant_id, company_id)
        )
        missing = [
            what
            for what, present in (
                ("notice email", has_email),
                ("tax code", bool(added.get("tax_code") or (company and company.tax_code))),
                (
                    "billing address",
                    bool(added.get("billing_address") or (company and company.billing_address)),
                ),
            )
            if not present
        ]
        if missing:
            gaps.append(BillingGap(company=name, missing=missing))
    return sorted(gaps, key=lambda gap: same_text(gap.company))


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
        linked_label=sheet.spec.linked_label,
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
        sheet_report.rows = [_row_report(sheet, sheet_report, row) for row in sheet.rows]
        sheet_report.counts = dict(Counter(r.status for r in sheet_report.rows))
        sheet_report.loaded = sum(r.loaded for r in sheet_report.rows)
        if sheet.spec.linked_label:
            linked = [r for r in sheet_report.rows if r.linked_status is not None]
            sheet_report.linked_counts = dict(Counter(r.linked_status for r in linked))
            sheet_report.linked_loaded = sum(r.linked_loaded for r in linked)


def _row_report(sheet: ParsedSheet, sheet_report: SheetReport, row) -> RowReport:
    result, linked = row.result, row.result.linked
    report = RowReport(
        row=row.number,
        key=result.key,
        status=result.status,
        cells={column.field: text(row.cell(column.field)) for column in sheet_report.columns},
        errors=list(result.errors),
        warnings=list(result.warnings),
        loaded=result.loaded,
    )
    if linked is not None:
        label = sheet.spec.linked_label
        report.linked_status = linked.status
        report.linked_loaded = linked.loaded
        report.errors += [f"{label}: {m}" for m in linked.errors]
        report.warnings += [f"{label}: {m}" for m in linked.warnings]
    return report
