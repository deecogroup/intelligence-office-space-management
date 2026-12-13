"""The downloadable import templates (#79), built from the same sheet specs the import reads.

`scripts/import_templates.py` writes them to `frontend/public/templates/`; a test checks that
the files there still match what this module builds. Each template has a Read me sheet (steps,
rules and a table of the columns) and one empty sheet per kind, with styled headers (required
columns marked *), a hint on each column, dropdowns for fixed values, text format where Excel
would drop a leading 0, frozen headers and filters.

The monthly parking list keeps BeBee's own layout (#26, Di's template), so it is built
separately below.
"""

from io import BytesIO

from openpyxl import Workbook
from openpyxl.comments import Comment
from openpyxl.formatting.rule import FormulaRule
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.worksheet.worksheet import Worksheet

from deeco.modules.directory.workbook import COMPANIES, MEMBERS, VEHICLES
from deeco.modules.parking.sheets import SPACES
from deeco.shared.spreadsheet import MAX_ROWS, SheetSpec

# Colours of the staff app: the header's navy, its pale greys and BeBee's amber.
NAVY = "1F2A37"
INK = "1F1E1D"
MUTED = "6B6A68"
LINE = "D5DAE1"
PALE = "F3F5F8"
HEADER_OPTIONAL = "E4E9F0"
AMBER = "F2B705"
AMBER_PALE = "FFF6D6"

_THIN = Side(style="thin", color=LINE)
_BOX = Border(left=_THIN, right=_THIN, top=_THIN, bottom=_THIN)
_WRAP_TOP = Alignment(wrap_text=True, vertical="top")
_LAST_ROW = MAX_ROWS + 1  # styles, hints and dropdowns reach the 2,000th data row

GUIDE_TITLE = "Read me"


def build_templates() -> dict[str, bytes]:
    """File name -> workbook bytes, for every template."""
    return {
        "import-workbook-template.xlsx": _directory_template(
            "Whole workbook",
            "Companies, members, vehicles and parking spaces in one file",
            "Whole workbook",
            (COMPANIES, MEMBERS, VEHICLES, SPACES),
        ),
        "company-list-template.xlsx": _directory_template(
            "Company list", "Customer companies", "Companies", (COMPANIES,)
        ),
        "member-list-template.xlsx": _directory_template(
            "Member list", "Members of customer companies", "Members", (MEMBERS,)
        ),
        "vehicle-list-template.xlsx": _directory_template(
            "Vehicle list", "Members' vehicles", "Vehicles", (VEHICLES,)
        ),
        "parking-space-list-template.xlsx": _directory_template(
            "Parking space list",
            "Zones, their places and who holds them",
            "Parking spaces",
            (SPACES,),
        ),
        "monthly-parking-list-template.xlsx": _monthly_template(),
    }


def header_text(column) -> str:
    return f"{column.label} *" if column.required else column.label


# Companies, Members, Vehicles and Parking spaces

_SHEET_NOTES = {
    "companies": [
        "One row per company. A company already in Directory is matched by name: its empty "
        "fields are filled, and other differences are shown for you to change by hand.",
    ],
    "members": [
        "One row per person. The email identifies the member: a saved member with the same "
        "email is matched, and the same name with another email is a new member.",
        "A row matches by company and full name (ignoring case and accents) only when it has "
        "no email, or when the saved member has none: that member then gets the email here.",
        "A company that is neither on the Companies sheet nor in Directory is added with its "
        "name only; the check shows it as a warning.",
    ],
    "vehicles": [
        "One row per vehicle. The owner must be a member of the company: on the Members sheet "
        "of the same file, or already in Directory.",
        "A plate already saved for the same owner is matched; a plate held by someone else is "
        "an error.",
    ],
    "spaces": [
        "One row per holder or free place of a zone. There is no space number: code numbers "
        "the spaces (B1-001, B1-002...). Places gives the zone's number of places, on any one "
        "of its rows; without it a new zone gets one place per row and a saved zone keeps its "
        "places. A zone that is not saved yet is added with the Vehicle type of its rows.",
        "A Holder plate registers the zone's next free place to that vehicle from the Start "
        "date, with the card if one is given. When the holders need more free places than the "
        "zone has, it grows, with a warning. The same vehicle, zone and start date as a saved "
        "registration is matched. Places left free are offered to customers on the waitlist "
        "after loading.",
        "The registration follows the usual rules: no other registration for the vehicle on "
        "those dates, and within the company's space limit. A smaller Places takes free places "
        "away from the highest number, and is refused when too few are free. Loading never "
        "ends, moves or changes a saved registration.",
    ],
}


def _directory_template(title: str, subtitle: str, tab: str, specs: tuple[SheetSpec, ...]) -> bytes:
    wb = Workbook()
    guide = wb.active
    guide.title = GUIDE_TITLE
    _guide(guide, title, subtitle, tab, specs)
    for spec in specs:
        _data_sheet(wb.create_sheet(spec.label), spec)
    wb.active = 0
    return _bytes(wb)


def _guide(ws: Worksheet, title: str, subtitle: str, tab: str, specs) -> None:
    ws.sheet_properties.tabColor = AMBER
    ws.sheet_view.showGridLines = False
    for letter, width in zip("ABCDEFG", (2, 26, 12, 62, 30, 20, 2), strict=True):
        ws.column_dimensions[letter].width = width

    # Title band
    for row in (1, 2, 3):
        for col in range(1, 8):
            ws.cell(row, col).fill = PatternFill("solid", fgColor=NAVY)
    ws.row_dimensions[1].height = 10
    ws.row_dimensions[2].height = 34
    ws.row_dimensions[3].height = 22
    ws["B2"] = f"{title} · import template"
    ws["B2"].font = Font(size=20, bold=True, color="FFFFFF")
    ws["B2"].alignment = Alignment(vertical="center")
    ws["B3"] = f"BeBee Operations · Ops Hub › Data import › {tab} · {subtitle}"
    ws["B3"].font = Font(size=11, color="D9DEE6")
    ws["B3"].alignment = Alignment(vertical="top")
    ws.row_dimensions[4].height = 6
    for col in range(1, 8):
        ws.cell(4, col).fill = PatternFill("solid", fgColor=AMBER)

    row = 6
    names = ", ".join(spec.label for spec in specs)
    sheets = f"the {names} sheet" if len(specs) == 1 else f"the {names} sheets, in that order"
    row = _section(ws, row, "How to use it")
    steps = [
        f"Fill in {sheets}: one row per record, from row 2. Keep the header row as it is.",
        "Save the file as an Excel workbook (.xlsx).",
        f"In BeBee Operations, open Ops Hub › Data import › {tab} and upload the file.",
        "Read the check. Nothing is saved until you press Load. Fix the rows with errors and "
        "upload the file again: rows already loaded are matched, not added twice.",
    ]
    for number, step in enumerate(steps, start=1):
        badge = ws.cell(row, 2, number)
        badge.font = Font(bold=True, color="FFFFFF", size=12)
        badge.fill = PatternFill("solid", fgColor=NAVY)
        badge.alignment = Alignment(horizontal="center", vertical="center")
        _merged_text(ws, row, step, first=3, last=6, height=32)
        row += 1
    row += 1

    row = _section(ws, row, "Good to know")
    rules = [
        "Every row without an error loads. A row with an error is skipped on its own and "
        "listed with the reason.",
        "Saved records are never overwritten: empty fields are filled, and differences are "
        "shown as warnings for you to change by hand.",
        "Columns are found by their header (English or Vietnamese), so their order does not "
        "matter and extra columns are ignored.",
        f"Up to {MAX_ROWS:,} rows per sheet and 5 MB per file. Dates are dd/mm/yyyy.",
        "Select a cell to see what to enter in its column. Columns with a fixed list of values "
        "have a dropdown.",
    ]
    if len(specs) > 1:
        rules.append(
            "Sheets are recognised by their name or their header row, and load in order: "
            "companies, members, vehicles, then parking spaces. Leave out a sheet you do not "
            "need."
        )
    for spec in specs:
        rules += _SHEET_NOTES[spec.kind]
    for rule in rules:
        bullet = ws.cell(row, 2, "•")
        bullet.font = Font(bold=True, color=AMBER, size=14)
        bullet.alignment = Alignment(horizontal="right", vertical="top")
        _merged_text(ws, row, rule, first=3, last=6, height=32)
        row += 1
    row += 1

    row = _section(ws, row, "Header colours")
    for fill, colour, text in (
        (NAVY, "FFFFFF", "Required column, marked *: a row without it is skipped."),
        (HEADER_OPTIONAL, NAVY, "Optional column: may be left empty."),
    ):
        swatch = ws.cell(row, 2, "Column *" if fill == NAVY else "Column")
        swatch.font = Font(bold=True, color=colour)
        swatch.fill = PatternFill("solid", fgColor=fill)
        swatch.alignment = Alignment(horizontal="center", vertical="center")
        swatch.border = _BOX
        _merged_text(ws, row, text, first=3, last=6, height=22)
        row += 1
    row += 1

    for spec in specs:
        row = _section(ws, row, f"Columns of the {spec.label} sheet")
        heads = ("Column", "Required", "What to enter", "Example", "Allowed values")
        for col, head in enumerate(heads, start=2):
            cell = ws.cell(row, col, head)
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor=NAVY)
            cell.alignment = Alignment(vertical="center", wrap_text=True)
            cell.border = _BOX
        ws.row_dimensions[row].height = 22
        row += 1
        for index, column in enumerate(spec.columns):
            values = (
                column.label,
                "Required" if column.required else "Optional",
                column.hint,
                column.example,
                ", ".join(column.choices)
                or ("dd/mm/yyyy" if column.is_date else "Text" if column.text_only else ""),
            )
            for col, value in enumerate(values, start=2):
                cell = ws.cell(row, col, value)
                cell.alignment = _WRAP_TOP
                cell.border = _BOX
                if index % 2:
                    cell.fill = PatternFill("solid", fgColor=PALE)
            ws.cell(row, 2).font = Font(bold=True, color=INK)
            ws.cell(row, 3).font = Font(
                bold=column.required, color=NAVY if column.required else MUTED
            )
            ws.cell(row, 5).font = Font(italic=True, color=MUTED)
            ws.row_dimensions[row].height = 15 * max(2, len(column.hint) // 58 + 1)
            row += 1
        row += 1

    ws.print_options.horizontalCentered = True
    ws.page_setup.orientation = "landscape"
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True


def _section(ws: Worksheet, row: int, title: str) -> int:
    cell = ws.cell(row, 2, title)
    cell.font = Font(bold=True, size=13, color=NAVY)
    for col in range(2, 7):
        ws.cell(row, col).border = Border(bottom=Side(style="medium", color=AMBER))
    ws.row_dimensions[row].height = 24
    return row + 1


def _merged_text(ws: Worksheet, row: int, text: str, *, first: int, last: int, height: int):
    ws.merge_cells(start_row=row, start_column=first, end_row=row, end_column=last)
    cell = ws.cell(row, first, text)
    cell.alignment = Alignment(wrap_text=True, vertical="center")
    cell.font = Font(color=INK)
    ws.row_dimensions[row].height = height


def _data_sheet(ws: Worksheet, spec: SheetSpec) -> None:
    ws.sheet_properties.tabColor = NAVY
    ws.freeze_panes = "A2"
    ws.row_dimensions[1].height = 30
    last = get_column_letter(len(spec.columns))
    for col, column in enumerate(spec.columns, start=1):
        letter = get_column_letter(col)
        cell = ws.cell(1, col, header_text(column))
        cell.font = Font(bold=True, color="FFFFFF" if column.required else NAVY)
        cell.fill = PatternFill("solid", fgColor=NAVY if column.required else HEADER_OPTIONAL)
        cell.alignment = Alignment(vertical="center", wrap_text=True)
        cell.border = _BOX
        comment = Comment(f"{column.hint}\n\nExample: {column.example}", "BeBee")
        comment.width, comment.height = 260, 110
        cell.comment = comment
        # Room for the filter arrow beside the header text.
        ws.column_dimensions[letter].width = max(column.width, len(header_text(column)) + 6)
        cells = f"{letter}2:{letter}{_LAST_ROW}"
        if column.text_only or column.is_date:
            for (data_cell,) in ws[cells]:
                data_cell.number_format = "@"
        if column.choices:
            check = DataValidation(
                type="list",
                formula1='"' + ",".join(column.choices) + '"',
                allow_blank=True,
                errorStyle="warning",
                showErrorMessage=True,
                errorTitle=column.label,
                error=f"Use {' or '.join(column.choices)}.",
            )
        else:
            check = DataValidation(allow_blank=True)
        check.showInputMessage = True
        check.promptTitle = column.label[:32]
        check.prompt = column.hint[:255]
        check.add(cells)
        ws.add_data_validation(check)
    ws.auto_filter.ref = f"A1:{last}1"
    # Light banding on every other row, so long lists stay readable.
    ws.conditional_formatting.add(
        f"A2:{last}{_LAST_ROW}",
        FormulaRule(formula=["MOD(ROW(),2)=1"], fill=PatternFill("solid", fgColor=PALE)),
    )
    ws.page_setup.orientation = "landscape"
    ws.print_title_rows = "1:1"


# The monthly parking list (#26)

MONTHLY_SHEET = "Parking Tháng"
_MONTHLY_HEADER = [
    ("STT", 6),
    ("Tên CTY", 28),
    ("Mã Thẻ\n(Tòa nhà cấp)", 12),
    ("Chủ xe", 24),
    ("Số xe", 14),
    ("Loại nhãn hiệu xe", 18),
    ("Xe 04 bánh", 9),
    ("Xe 02 bánh", 9),
    ("Ngày bắt đầu", 13),
    ("Ngày kết thúc", 13),
    ("Tính Phí", 9),
    (None, 9),
    ("Thành tiền", 13),
    ("Thuế (10%)", 12),
    ("Tổng cộng", 13),
    ("Ghi chú", 18),
]
_MONTHLY_ROWS = 21  # numbered rows in Di's template; more may be inserted above TỔNG
_MONTHLY_NOTES = [
    "1. Đăng ký thẻ xe 01 ngày trước ngày bắt đầu",
    "2. Huỷ xe trước ngày 15 của tháng sẽ được tính 0.5 tháng",
    "3. Huỷ xe sau ngày 15 của tháng sẽ được tính tròn 1 tháng",
    "4. Đăng ký trước ngày 15 của tháng được tính tròn 01 tháng; đăng ký sau ngày 15 của "
    "tháng được tính 0.5 tháng",
    "5. Tất cả thẻ mới được bảo hành 06 tháng đối với lỗi kỹ thuật của chip thẻ.",
    "6. Phí làm mất thẻ / thẻ bị hư hỏng không do lỗi của chip trong thẻ: 120,000 VNĐ / thẻ",
]
_MONTHLY_GUIDE = [
    ("Tên CTY (company)", "Required", "The customer company. A new name adds a company."),
    ("Mã Thẻ (card code)", "Optional", "The building's card code. Read and shown, not saved."),
    (
        "Chủ xe (owner)",
        "Required",
        "The vehicle's owner, matched by name inside the company (ignoring case and "
        "accents). A new name adds a member without an email.",
    ),
    ("Số xe (plate)", "Required", "The plate, in the Vietnamese format, for example 59-F5 678.12."),
    ("Loại nhãn hiệu xe (brand)", "Optional", "Brand and model, for example Honda Vision."),
    ("Xe 04 bánh, Xe 02 bánh", "Required", "Put 1 in exactly one: car (04) or scooter (02)."),
    (
        "Ngày bắt đầu, Ngày kết thúc",
        "Start required",
        "dd/mm/yyyy. Starting before the 15th counts a full month, from the 15th a half "
        "month; ending on or before the 15th counts a half month. Leave the end date empty "
        "while the card stays on.",
    ),
    (
        "Tính Phí, Thành tiền, Thuế, Tổng cộng",
        "Not read",
        "For your own use. The app works out the amount, VAT and total from the rate card.",
    ),
    ("Ghi chú (note)", "Optional", "Read and shown, not saved."),
]


def _monthly_template() -> bytes:
    wb = Workbook()
    guide = wb.active
    guide.title = GUIDE_TITLE
    _monthly_guide(guide)
    _monthly_sheet(wb.create_sheet(MONTHLY_SHEET))
    wb.active = 0
    return _bytes(wb)


def _monthly_guide(ws: Worksheet) -> None:
    ws.sheet_properties.tabColor = AMBER
    ws.sheet_view.showGridLines = False
    for letter, width in zip("ABCDEFG", (2, 30, 14, 70, 2, 2, 2), strict=True):
        ws.column_dimensions[letter].width = width
    for row in (1, 2, 3):
        for col in range(1, 6):
            ws.cell(row, col).fill = PatternFill("solid", fgColor=NAVY)
    ws.row_dimensions[1].height = 10
    ws.row_dimensions[2].height = 34
    ws.row_dimensions[3].height = 22
    ws["B2"] = "Monthly parking list · import template"
    ws["B2"].font = Font(size=20, bold=True, color="FFFFFF")
    ws["B2"].alignment = Alignment(vertical="center")
    ws["B3"] = "BeBee Operations · Ops Hub › Data import › Monthly parking list"
    ws["B3"].font = Font(size=11, color="D9DEE6")
    for col in range(1, 6):
        ws.cell(4, col).fill = PatternFill("solid", fgColor=AMBER)
    ws.row_dimensions[4].height = 6

    row = _section_to(ws, 6, "How to use it", last=4)
    steps = [
        f"On the {MONTHLY_SHEET} sheet, replace mm/yyyy in the title with the month, for "
        "example THÁNG 12/2026, and the dates on the Từ ngày and Đến ngày lines.",
        "Fill one numbered row per vehicle. Insert rows above TỔNG if you need more than 21.",
        "In BeBee Operations, open Ops Hub › Data import › Monthly parking list and upload "
        "the file. It is checked first; nothing is saved until you press Load.",
        "Rows with errors are skipped and listed; fix them and upload the file again. Rows "
        "already loaded are matched, not added twice.",
    ]
    for number, step in enumerate(steps, start=1):
        badge = ws.cell(row, 2, number)
        badge.font = Font(bold=True, color="FFFFFF", size=12)
        badge.fill = PatternFill("solid", fgColor=NAVY)
        badge.alignment = Alignment(horizontal="center", vertical="center")
        _merged_text(ws, row, step, first=3, last=4, height=32)
        row += 1
    row += 1
    row = _section_to(ws, row, "Columns", last=4)
    for col, head in enumerate(("Column", "Needed", "What to enter"), start=2):
        cell = ws.cell(row, col, head)
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor=NAVY)
        cell.border = _BOX
    row += 1
    for index, values in enumerate(_MONTHLY_GUIDE):
        for col, value in enumerate(values, start=2):
            cell = ws.cell(row, col, value)
            cell.alignment = _WRAP_TOP
            cell.border = _BOX
            if index % 2:
                cell.fill = PatternFill("solid", fgColor=PALE)
        ws.cell(row, 2).font = Font(bold=True)
        ws.row_dimensions[row].height = 32
        row += 1


def _section_to(ws: Worksheet, row: int, title: str, *, last: int) -> int:
    cell = ws.cell(row, 2, title)
    cell.font = Font(bold=True, size=13, color=NAVY)
    for col in range(2, last + 1):
        ws.cell(row, col).border = Border(bottom=Side(style="medium", color=AMBER))
    ws.row_dimensions[row].height = 24
    return row + 1


def _monthly_sheet(ws: Worksheet) -> None:
    ws.sheet_properties.tabColor = NAVY
    width = len(_MONTHLY_HEADER)
    end = get_column_letter(width)
    ws.merge_cells(f"A1:{end}1")
    ws["A1"] = "DANH SÁCH ĐĂNG KÝ ĐẬU XE THÁNG mm/yyyy"
    ws["A1"].font = Font(bold=True, size=15, color=NAVY)
    ws["A1"].alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[1].height = 30
    ws.merge_cells("A2:E2")
    ws["A2"] = "Từ ngày: dd/mm/yyyy (ngày bắt đầu sử dụng _ do khách hàng cung cấp)"
    ws.merge_cells("A3:E3")
    ws["A3"] = "Đến ngày: dd/mm/yyyy (ngày cuối sử dụng _ do khách hàng yêu cầu đóng / khóa thẻ)"
    for ref in ("A2", "A3"):
        ws[ref].font = Font(italic=True, color=INK)
    # The month and the two dates are for staff to fill in: amber, like the Read me's accent.
    for ref in ("A1", "A2", "A3"):
        ws[ref].fill = PatternFill("solid", fgColor=AMBER_PALE)
    ws["A1"].comment = Comment(
        "Write the month here, for example THÁNG 12/2026, and the dates on the next two "
        "lines. The import reads the month from this title.",
        "BeBee",
    )

    header_fill = PatternFill("solid", fgColor=HEADER_OPTIONAL)
    for col, (label, col_width) in enumerate(_MONTHLY_HEADER, start=1):
        letter = get_column_letter(col)
        ws.column_dimensions[letter].width = col_width
        for row in (4, 5):
            cell = ws.cell(row, col)
            cell.fill = header_fill
            cell.border = _BOX
            cell.font = Font(bold=True, color=NAVY)
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        if label is not None:
            ws.cell(4, col, label)
        if label not in ("Tính Phí", None):
            ws.merge_cells(f"{letter}4:{letter}5")
    ws.merge_cells("K4:L4")
    ws["K5"], ws["L5"] = "1 Tháng", "1/2 Tháng"
    ws.row_dimensions[4].height = 32
    ws.freeze_panes = "C6"

    first, last = 6, 6 + _MONTHLY_ROWS - 1
    for row in range(first, last + 1):
        ws.cell(row, 1, row - first + 1)
        ws.cell(row, 14, f'=IF(M{row}="","",ROUND(M{row}*10%,0))')
        ws.cell(row, 15, f'=IF(M{row}="","",M{row}+N{row})')
        for col in range(1, width + 1):
            cell = ws.cell(row, col)
            cell.border = _BOX
            if (row - first) % 2:
                cell.fill = PatternFill("solid", fgColor=PALE)
        for col in (3, 5):  # card code and plate stay text
            ws.cell(row, col).number_format = "@"
        for col in (9, 10):
            ws.cell(row, col).number_format = "dd/mm/yyyy"
        for col in (13, 14, 15):
            ws.cell(row, col).number_format = "#,##0"
        for col in (1, 7, 8, 9, 10, 11, 12):
            ws.cell(row, col).alignment = Alignment(horizontal="center")
    hints = {
        2: "The customer company. A new name adds a company.",
        4: "Matched by name inside the company, ignoring case and accents.",
        5: "Vietnamese format, for example 59-F5 678.12.",
        7: "Put 1 for a car.",
        8: "Put 1 for a scooter.",
        9: "dd/mm/yyyy. Before the 15th counts a full month, from the 15th a half month.",
        10: "dd/mm/yyyy, or empty while the card stays on. Up to the 15th counts a half month.",
    }
    for col, hint in hints.items():
        letter = get_column_letter(col)
        check = DataValidation(allow_blank=True, showInputMessage=True)
        check.promptTitle = str(_MONTHLY_HEADER[col - 1][0]).split("\n")[0][:32]
        check.prompt = hint
        check.add(f"{letter}{first}:{letter}{last}")
        ws.add_data_validation(check)

    total = last + 1
    ws.merge_cells(f"A{total}:F{total}")
    ws.cell(total, 1, "TỔNG")
    sums = {
        7: f"=SUM(G{first}:G{last})",
        8: f"=SUM(H{first}:H{last})",
        13: f"=SUM(M{first}:M{last})",
        15: f"=SUM(O{first}:O{last})",
    }
    for col, formula in sums.items():
        ws.cell(total, col, formula)
    for col in range(1, width + 1):
        cell = ws.cell(total, col)
        cell.font = Font(bold=True, color=NAVY)
        cell.fill = PatternFill("solid", fgColor=AMBER_PALE)
        cell.border = _BOX
        if col in (13, 15):
            cell.number_format = "#,##0"
    ws.cell(total, 1).alignment = Alignment(horizontal="center")

    for offset, note in enumerate(_MONTHLY_NOTES, start=2):
        row = total + offset
        ws.merge_cells(f"A{row}:{end}{row}")
        ws.cell(row, 1, note).font = Font(color=MUTED)
    ws.page_setup.orientation = "landscape"
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True


def _bytes(wb: Workbook) -> bytes:
    buffer = BytesIO()
    wb.save(buffer)
    return buffer.getvalue()
