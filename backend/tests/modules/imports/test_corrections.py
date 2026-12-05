"""Corrections made on the check screen (#79): `apply_edits` changes the corrected cells only."""

import re
import zipfile
from io import BytesIO

import pytest
from openpyxl import Workbook, load_workbook

from deeco.shared.spreadsheet import CellEdit, WorkbookError, apply_edits, open_workbook


def _with_cached_values(content: bytes) -> bytes:
    """The workbook as Excel saves it: each formula cell also holds its last value, which is
    what the import reads (openpyxl writes formulas without one)."""
    source = zipfile.ZipFile(BytesIO(content))
    out = BytesIO()
    with zipfile.ZipFile(out, "w") as target:
        for item in source.infolist():
            data = source.read(item.filename)
            if item.filename == "xl/worksheets/sheet1.xml":
                xml = data.decode()
                xml = re.sub(
                    r"<f>B2\+1</f><v\s*/>|<f>B2\+1</f><v></v>|<f>B2\+1</f>",
                    "<f>B2+1</f><v>8</v>",
                    xml,
                )
                data = xml.encode()
            target.writestr(item, data)
    return out.getvalue()


def _sheet() -> bytes:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Companies"
    sheet.append(["Company name", "Car space limit", "Scooter space limit"])
    sheet.append(["Công ty TNHH Hải Âu", 7, "=B2+1"])
    buffer = BytesIO()
    workbook.save(buffer)
    return _with_cached_values(buffer.getvalue())


def _values(content: bytes) -> list[object]:
    sheets, _ = open_workbook(content)
    return sheets[0].rows[1][1][:3]


def test_a_correction_keeps_the_values_of_formula_cells() -> None:
    content = _sheet()
    assert _values(content) == ["Công ty TNHH Hải Âu", 7, 8]

    edited = apply_edits(content, [CellEdit(sheet="Companies", row=2, column=1, value="Hải Âu")])

    assert _values(edited) == ["Hải Âu", 7, 8]


def test_a_corrected_value_is_text_even_when_it_looks_like_a_formula() -> None:
    edited = apply_edits(_sheet(), [CellEdit(sheet="Companies", row=2, column=1, value="=1+1")])
    assert _values(edited)[0] == "=1+1"
    assert load_workbook(BytesIO(edited))["Companies"]["A2"].data_type == "s"


def test_an_empty_correction_clears_the_cell() -> None:
    edited = apply_edits(_sheet(), [CellEdit(sheet="Companies", row=2, column=2, value="  ")])
    assert _values(edited)[1] is None


def test_a_correction_on_an_unknown_sheet_is_refused() -> None:
    with pytest.raises(WorkbookError, match="no sheet named Gone"):
        apply_edits(_sheet(), [CellEdit(sheet="Gone", row=2, column=1, value="x")])


def test_a_row_below_blank_rows_can_be_corrected() -> None:
    """Blank rows do not count towards the row limit, so a data row can sit far down."""
    edit = CellEdit(sheet="Companies", row=5000, column=1, value="x")
    assert load_workbook(BytesIO(apply_edits(_sheet(), [edit])))["Companies"]["A5000"].value == "x"
