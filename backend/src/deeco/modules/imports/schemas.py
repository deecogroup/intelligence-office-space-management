from typing import Literal

from pydantic import BaseModel, Field

# The kinds a tab can import on its own here. Parking spaces join with their sheet (PR 3).
# The monthly parking list keeps its own tab and route (Directory, #26); here it is read only
# as part of the whole workbook.
ImportKind = Literal["companies", "members", "vehicles"]
RowStatus = Literal["new", "matched", "filled", "error", "skipped"]


class SheetColumn(BaseModel):
    field: str
    label: str
    # The column's number in Excel (1 = A), so a cell can be corrected on the check screen;
    # None for a value worked out by the app (such as the monthly list's charge).
    column: int | None = None
    choices: list[str] = Field(default_factory=list)  # the values allowed, when fixed


class RowReport(BaseModel):
    row: int  # the Excel row number
    key: str | None  # what the row is about: a company name, a member's name, a plate
    status: RowStatus
    # The row's cells as text, by field (the sheet's `columns`), for staff to recognise it.
    cells: dict[str, str | None] = Field(default_factory=dict)
    errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    loaded: bool = False


class SheetReport(BaseModel):
    name: str
    kind: str | None  # None when the sheet was not recognised
    label: str | None  # the kind in words, for staff
    detail: str | None = None  # more about the sheet, such as the monthly list's month
    # checked: its rows were read; skipped: not imported; error: nothing from it loads
    status: Literal["checked", "skipped", "error"]
    errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    counts: dict[RowStatus, int] = Field(default_factory=dict)
    loaded: int = 0
    columns: list[SheetColumn] = Field(default_factory=list)  # the columns found, in order
    rows: list[RowReport] = Field(default_factory=list)


class ImportReport(BaseModel):
    dry_run: bool
    kind: ImportKind | None
    errors: list[str] = Field(default_factory=list)  # file problems: nothing was read
    sheets: list[SheetReport] = Field(default_factory=list)
