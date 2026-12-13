"""Reading .xlsx imports (#79): the helpers every import sheet shares.

A module describes each sheet it imports with a `SheetSpec` (its kind, sheet names and
columns). The `imports` module opens the workbook, finds each sheet's kind and reads its rows
with these helpers; the owning module then checks and loads them. Nothing here knows about
companies, members or spaces.
"""

import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime
from io import BytesIO
from typing import Literal
from zipfile import BadZipFile

from openpyxl import Workbook, load_workbook
from openpyxl.cell.cell import MergedCell
from openpyxl.utils.datetime import from_excel
from openpyxl.utils.exceptions import InvalidFileException
from openpyxl.worksheet.worksheet import Worksheet
from pydantic import BaseModel, Field, TypeAdapter, ValidationError

MAX_BYTES = 5 * 1024 * 1024
MAX_SHEETS = 20
MAX_ROWS = 2000
# The longest text a field may hold (Directory's limit).
MAX_TEXT = 200
# The header row is looked for in the first rows only, as in the #26 and #60 imports.
HEADER_SCAN = 30
# Columns past this are never read: no template comes close.
MAX_COLUMNS = 60

Status = Literal["new", "matched", "filled", "error", "skipped"]


# Text


def fold(value: object) -> str:
    """Lower-case, without accents or extra spaces: "Nguyễn  Văn ANH" -> "nguyen van anh"."""
    if value is None:
        return ""
    text = str(value).replace("đ", "d").replace("Đ", "D")
    plain = "".join(c for c in unicodedata.normalize("NFD", text) if not unicodedata.combining(c))
    return " ".join(plain.lower().split())


def same_text(value: str) -> str:
    """Lower-case with spaces collapsed, accents kept: how company and zone names match."""
    return " ".join(unicodedata.normalize("NFC", value).split()).lower()


def is_number(value: object) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def text(value: object) -> str | None:
    """A cell as trimmed text with inner spaces collapsed; empty is None. A whole number
    loses its ".0", and a date is written dd/mm/yyyy."""
    if value is None:
        return None
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, datetime):
        value = value.date()
    if isinstance(value, date):
        return f"{value:%d/%m/%Y}"
    result = " ".join(unicodedata.normalize("NFC", str(value)).split())
    return result or None


_YES = {"yes", "y", "co", "x", "true", "1"}
_NO = {"no", "n", "khong", "false", "0"}


def yes_no(value: object) -> bool | None:
    """yes, no, có, không, x, true or false; None when the cell is empty. Raises ValueError."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if isinstance(value, bool):
        return value
    folded = fold(text(value))
    if folded in _YES:
        return True
    if folded in _NO:
        return False
    raise ValueError(str(value))


_DAY_MONTH_YEAR = re.compile(r"(\d{1,2})/(\d{1,2})/(\d{4})")


def day(value: object) -> date | None:
    """A date cell: an Excel date, or text written dd/mm/yyyy (as in the monthly list, decided
    25 Nov 2026); None when the cell is empty. Raises ValueError."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if is_number(value):
        try:
            return from_excel(value).date()
        except (ValueError, OverflowError, AttributeError) as exc:
            raise ValueError(str(value)) from exc
    match = _DAY_MONTH_YEAR.fullmatch(str(value).strip())
    if not match:
        raise ValueError(str(value))
    return date(int(match[3]), int(match[2]), int(match[1]))


# Sheet descriptions


@dataclass(frozen=True)
class Column:
    field: str
    label: str
    aliases: tuple[str, ...] = ()
    required: bool = False
    # Excel drops a leading 0 from a number (tax codes, phones), so a number cell is refused.
    text_only: bool = False
    # A dd/mm/yyyy date. The template formats it as Text: Excel set to another language
    # would read a typed 01/06/2026 as 6 January.
    is_date: bool = False
    # For the downloadable template (#79): what to enter, an example, the values allowed (a
    # dropdown in Excel) and the column's width in characters.
    hint: str = ""
    example: str = ""
    choices: tuple[str, ...] = ()
    width: int = 18

    def matches(self, header: str) -> bool:
        return header in {fold(self.label), *(fold(a) for a in self.aliases)}


@dataclass(frozen=True)
class RetiredColumn:
    """A column older files have and the import no longer reads: one sheet warning that
    says why, instead of the generic "Columns not used"."""

    names: tuple[str, ...]
    warning: str

    def matches(self, header: str) -> bool:
        return header in {fold(n) for n in self.names}


@dataclass(frozen=True)
class SheetSpec:
    kind: str
    label: str
    sheet_names: tuple[str, ...]
    columns: tuple[Column, ...]
    # A second record a row can also make, reported on its own (a space's registration).
    linked_label: str | None = None
    retired: tuple[RetiredColumn, ...] = ()

    @property
    def required(self) -> tuple[Column, ...]:
        return tuple(c for c in self.columns if c.required)

    def column(self, field_name: str) -> Column:
        return next(c for c in self.columns if c.field == field_name)

    def named(self, sheet_title: str) -> bool:
        return fold(sheet_title) in {fold(n) for n in (self.label, *self.sheet_names)}


def header_key(value: object) -> str:
    """A header cell for matching: folded, without a trailing "*" (required mark)."""
    return fold(text(value)).rstrip("*").strip()


# Reading


@dataclass
class RowResult:
    """One data row: what the check decided and, after a load, whether it was saved."""

    row: int
    key: str | None = None
    status: Status = "new"
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    loaded: bool = False
    # The second record the row makes, when its sheet has one (`SheetSpec.linked_label`):
    # it has its own status, so a space still loads when its registration cannot.
    linked: "RowResult | None" = None

    def error(self, message: str) -> None:
        self.errors.append(message)
        self.status = "error"

    def skip(self, reason: str) -> None:
        """Left out because a row it depends on has an error."""
        if self.status != "error":
            self.status = "skipped"
            self.errors.append(reason)


@dataclass
class SheetRow:
    number: int  # the Excel row number, for staff
    values: dict[str, object]
    result: RowResult

    def cell(self, field_name: str) -> object:
        return self.values.get(field_name)


@dataclass
class RawSheet:
    """A visible sheet's non-empty rows, each with its Excel row number."""

    title: str
    rows: list[tuple[int, list[object]]]
    too_many_rows: bool = False


@dataclass
class ParsedSheet:
    title: str
    spec: SheetSpec
    header_row: int
    columns: dict[str, int]
    rows: list[SheetRow]
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


class WorkbookError(Exception):
    """The file cannot be read at all."""


def open_workbook(content: bytes) -> tuple[list[RawSheet], list[str]]:
    """The visible sheets' rows, and a note for each hidden sheet. Raises WorkbookError."""
    if len(content) > MAX_BYTES:
        raise WorkbookError("The file is larger than 5 MB.")
    try:
        workbook = load_workbook(BytesIO(content), read_only=True, data_only=True)
    except (BadZipFile, InvalidFileException, KeyError, OSError, ValueError) as exc:
        raise WorkbookError("The file cannot be read. Send an Excel file (.xlsx).") from exc
    try:
        if len(workbook.worksheets) > MAX_SHEETS:
            raise WorkbookError(f"The file has more than {MAX_SHEETS} sheets.")
        sheets, hidden = [], []
        for sheet in workbook.worksheets:
            if sheet.sheet_state != "visible":
                hidden.append(sheet.title)
                continue
            sheets.append(_raw_sheet(sheet))
        return sheets, hidden
    finally:
        workbook.close()


def _raw_sheet(sheet: Worksheet) -> RawSheet:
    rows: list[tuple[int, list[object]]] = []
    limit = HEADER_SCAN + MAX_ROWS
    for number, cells in enumerate(sheet.iter_rows(max_col=MAX_COLUMNS, values_only=True), start=1):
        values = list(cells)
        if not any(text(v) for v in values):
            continue
        if len(rows) == limit:
            return RawSheet(sheet.title, rows, too_many_rows=True)
        rows.append((number, values))
    return RawSheet(sheet.title, rows)


def find_header(
    rows: list[tuple[int, list[object]]], spec: SheetSpec
) -> tuple[int, dict[str, int]]:
    """The first row (within HEADER_SCAN) holding every required column of `spec`, and the
    column of each field found in it; (-1, {}) when there is none."""
    for index, (_, cells) in enumerate(rows[:HEADER_SCAN]):
        columns = header_columns(cells, spec)
        if all(c.field in columns for c in spec.required):
            return index, columns
    return -1, {}


def header_columns(cells: Iterable[object], spec: SheetSpec) -> dict[str, int]:
    columns: dict[str, int] = {}
    for position, value in enumerate(cells):
        key = header_key(value)
        if not key:
            continue
        for column in spec.columns:
            if column.field not in columns and column.matches(key):
                columns[column.field] = position
                break
    return columns


def parse_sheet(raw: RawSheet, spec: SheetSpec) -> ParsedSheet:
    """Read a sheet against its spec. Sheet errors (a missing column, too many rows) leave
    no rows; unknown columns give one warning."""
    index, columns = find_header(raw.rows, spec)
    parsed = ParsedSheet(raw.title, spec, header_row=-1, columns=columns, rows=[])
    if index < 0:
        found = max(
            (header_columns(cells, spec) for _, cells in raw.rows[:HEADER_SCAN]),
            key=len,
            default={},
        )
        missing = [c.label for c in spec.required if c.field not in found]
        parsed.errors.append(f"Missing columns: {', '.join(missing)}.")
        return parsed
    header_number, header_cells = raw.rows[index]
    parsed.header_row = header_number
    data = raw.rows[index + 1 :]
    if raw.too_many_rows or len(data) > MAX_ROWS:
        parsed.errors.append(
            f"The sheet has more than {MAX_ROWS:,} rows. Split it into smaller files."
        )
        return parsed
    unknown = []
    for position, value in enumerate(header_cells):
        if not text(value) or position in columns.values():
            continue
        retired = next((r for r in spec.retired if r.matches(header_key(value))), None)
        if retired is None:
            unknown.append(text(value))
        elif retired.warning not in parsed.warnings:
            parsed.warnings.append(retired.warning)
    if unknown:
        parsed.warnings.append(f"Columns not used: {', '.join(str(u) for u in unknown)}.")
    for number, cells in data:
        values = {
            name: (cells[position] if position < len(cells) else None)
            for name, position in columns.items()
        }
        if not any(text(v) for v in values.values()):
            continue
        parsed.rows.append(SheetRow(number, values, RowResult(row=number)))
    return parsed


# Corrections made on the check screen


# At most this many corrected cells per check, each at most this long.
MAX_EDITS = 500
MAX_EDIT_TEXT = 500


class CellEdit(BaseModel):
    """A cell staff corrected on the check screen: written into the uploaded file before it
    is read, so the corrected value goes through the same checks as the rest of the file."""

    sheet: str = Field(min_length=1, max_length=31)  # Excel's longest sheet name
    row: int = Field(ge=2, le=1_048_576)  # Excel row numbers (blank rows count); never row 1
    column: int = Field(ge=1, le=MAX_COLUMNS)
    value: str | None = Field(default=None, max_length=MAX_EDIT_TEXT)


_EDITS = TypeAdapter(list[CellEdit])


def parse_edits(raw: str | None) -> list[CellEdit]:
    """The `edits` form field (a JSON list). Raises WorkbookError."""
    if not raw:
        return []
    try:
        edits = _EDITS.validate_json(raw)
    except ValidationError as exc:
        raise WorkbookError("The corrections cannot be read. Upload the file again.") from exc
    if len(edits) > MAX_EDITS:
        raise WorkbookError(
            f"More than {MAX_EDITS} cells were corrected. Fix the file in Excel instead."
        )
    return edits


def apply_edits(content: bytes, edits: list[CellEdit]) -> bytes:
    """The workbook with each corrected cell set (as text; empty clears it). Raises
    WorkbookError. A value starting with "=" stays text, never a formula.

    Formula cells keep the value Excel last worked out, which is what the import reads:
    openpyxl saves a formula without that value, so the file is opened with values only."""
    if not edits:
        return content
    if len(content) > MAX_BYTES:
        raise WorkbookError("The file is larger than 5 MB.")
    try:
        workbook = load_workbook(BytesIO(content), data_only=True)
    except (BadZipFile, InvalidFileException, KeyError, OSError, ValueError) as exc:
        raise WorkbookError("The file cannot be read. Send an Excel file (.xlsx).") from exc
    for edit in edits:
        if edit.sheet not in workbook.sheetnames:
            raise WorkbookError(f"The file has no sheet named {edit.sheet}.")
        cell = workbook[edit.sheet].cell(edit.row, edit.column)
        if isinstance(cell, MergedCell):
            raise WorkbookError(
                f"Row {edit.row} of {edit.sheet} is a merged cell there. Fix it in Excel."
            )
        value = " ".join(edit.value.split()) if edit.value else None
        cell.value = value or None
        if value:
            cell.data_type = "s"
    buffer = BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


# Writing the report back


def annotate(content: bytes, notes: dict[str, tuple[int, dict[int, tuple[str, str]]]]) -> bytes:
    """The uploaded workbook with Status and Messages columns added to each sheet in `notes`
    (title -> header row, {row number: (status, messages)})."""
    workbook: Workbook = load_workbook(BytesIO(content))
    for title, (header_row, rows) in notes.items():
        if title not in workbook.sheetnames:
            continue
        sheet = workbook[title]
        status_col = sheet.max_column + 1
        sheet.cell(header_row, status_col, "Status")
        sheet.cell(header_row, status_col + 1, "Messages")
        for number, (status, messages) in rows.items():
            sheet.cell(number, status_col, status)
            sheet.cell(number, status_col + 1, messages)
    buffer = BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()
