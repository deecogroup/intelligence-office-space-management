"""Render BeBee's monthly parking-registration list ("danh sách đăng ký đậu xe") as a PDF.

US-20 attaches this PDF to the payment-notice email so the customer receives the vehicle list
alongside the fee notice. The layout mirrors the XLSX export (`service.export_monthly_list`):
the same 16 template columns, but bilingual (Vietnamese + English) because the file is
customer-facing. This module is a dumb renderer: `service` prepares the already-formatted cell
strings and totals, this lays them out. Fonts: DejaVu (bundled, full Vietnamese coverage) is
registered once; the PDF embeds it so the accents render anywhere.
"""

from __future__ import annotations

import importlib.resources
from collections.abc import Sequence
from io import BytesIO

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

_FONT = "DejaVuSans"
_FONT_BOLD = "DejaVuSans-Bold"
_fonts_registered = False

# Template columns, in order. Each header is Vietnamese over English.
# Columns 10 and 11 (the fee basis) sit under one merged "Tính phí / Fee" title.
_HEADERS = [
    ("STT", "No."),
    ("Tên CTY", "Company"),
    ("Mã Thẻ (Tòa nhà cấp)", "Card no."),
    ("Chủ xe", "Owner"),
    ("Số xe", "Plate"),
    ("Loại nhãn hiệu xe", "Brand / model"),
    ("Xe 04 bánh", "Car"),
    ("Xe 02 bánh", "Scooter"),
    ("Ngày bắt đầu", "Start date"),
    ("Ngày kết thúc", "End date"),
    ("1 Tháng", "Full"),
    ("1/2 Tháng", "Half"),
    ("Thành tiền", "Amount"),
    ("Thuế (10%)", "VAT"),
    ("Tổng cộng", "Total"),
    ("Ghi chú", "Note"),
]
# Relative column widths (same proportions as the XLSX template).
_WIDTH_UNITS = [5, 17, 12, 15, 12, 16, 7, 7, 11, 11, 8, 8, 13, 12, 13, 13]
_RIGHT_COLS = {12, 13, 14}  # money columns
_CENTER_COLS = {0, 6, 7, 10, 11}  # counter and tick columns
_WRAP_COLS = {1, 3, 5, 15}  # free-text columns that may be long


def _ensure_fonts() -> None:
    """Register the bundled DejaVu faces once (idempotent, process-wide)."""
    global _fonts_registered
    if _fonts_registered:
        return
    fonts_dir = importlib.resources.files("deeco.modules.billing").joinpath("assets/fonts")
    for name, filename in ((_FONT, "DejaVuSans.ttf"), (_FONT_BOLD, "DejaVuSans-Bold.ttf")):
        with importlib.resources.as_file(fonts_dir.joinpath(filename)) as path:
            pdfmetrics.registerFont(TTFont(name, str(path)))
    pdfmetrics.registerFontFamily(_FONT, normal=_FONT, bold=_FONT_BOLD)
    _fonts_registered = True


def render_monthly_list_pdf(
    *,
    year: int,
    month: int,
    rows: Sequence[Sequence[str]],
    totals: tuple[str, str, str],
) -> bytes:
    """Lay out the monthly vehicle list as a landscape-A4 PDF and return its bytes.

    `rows` is one sequence of 16 pre-formatted cell strings per vehicle, in column order.
    `totals` is the (amount, VAT, total) footer, already formatted.
    """
    _ensure_fonts()

    page = landscape(A4)
    usable = page[0] - 20 * mm  # 10 mm margins each side
    unit = usable / sum(_WIDTH_UNITS)
    col_widths = [u * unit for u in _WIDTH_UNITS]

    head_style = ParagraphStyle(
        "head", fontName=_FONT_BOLD, fontSize=6, leading=7, alignment=1, textColor=colors.black
    )
    cell_style = ParagraphStyle("cell", fontName=_FONT, fontSize=6, leading=7)
    title_style = ParagraphStyle("title", fontName=_FONT_BOLD, fontSize=12, leading=15, alignment=1)
    subtitle_style = ParagraphStyle("subtitle", fontName=_FONT, fontSize=9, leading=12, alignment=1)

    # Header: a top row of labels and a sub row. Every column spans both rows except the two
    # fee-basis columns, whose top cell is the merged "Tính phí / Fee" title.
    top_row: list = []
    sub_row: list = []
    for idx, (vi, en) in enumerate(_HEADERS):
        if idx == 10:
            top_row.append(Paragraph("Tính Phí<br/>Fee", head_style))
            top_row.append("")  # merged into the cell above
            sub_row.append(Paragraph(f"{vi}<br/>{en}", head_style))
        elif idx == 11:
            sub_row.append(Paragraph(f"{vi}<br/>{en}", head_style))
        else:
            top_row.append(Paragraph(f"{vi}<br/>{en}", head_style))
            sub_row.append("")  # merged into the cell above

    body: list[list] = [top_row, sub_row]
    for row in rows:
        body.append(
            [
                Paragraph(str(cell), cell_style) if col in _WRAP_COLS else str(cell)
                for col, cell in enumerate(row)
            ]
        )

    amount_t, vat_t, total_t = totals
    totals_row = ["TỔNG / Total"] + [""] * 11 + [amount_t, vat_t, total_t, ""]
    body.append(totals_row)
    last = len(body) - 1

    style = TableStyle(
        [
            ("FONTNAME", (0, 0), (-1, -1), _FONT),
            ("FONTSIZE", (0, 0), (-1, -1), 6),
            ("GRID", (0, 0), (-1, -1), 0.3, colors.HexColor("#999999")),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            # Tight cell padding so 16 columns fit the page without labels stacking.
            ("LEFTPADDING", (0, 0), (-1, -1), 2),
            ("RIGHTPADDING", (0, 0), (-1, -1), 2),
            ("TOPPADDING", (0, 0), (-1, -1), 2),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
            # Header band.
            ("BACKGROUND", (0, 0), (-1, 1), colors.HexColor("#D9E1F2")),
            ("FONTNAME", (0, 0), (-1, 1), _FONT_BOLD),
            ("ALIGN", (0, 0), (-1, 1), "CENTER"),
            ("SPAN", (10, 0), (11, 0)),  # "Tính phí / Fee" spans the two basis columns
            # Totals footer.
            ("SPAN", (0, last), (11, last)),
            ("FONTNAME", (0, last), (-1, last), _FONT_BOLD),
            ("BACKGROUND", (0, last), (-1, last), colors.HexColor("#F2F2F2")),
            ("ALIGN", (0, last), (11, last), "RIGHT"),
        ]
    )
    # Every header column except the fee-basis pair spans the two header rows.
    for col in range(16):
        if col not in (10, 11):
            style.add("SPAN", (col, 0), (col, 1))
    for col in _RIGHT_COLS:
        style.add("ALIGN", (col, 2), (col, last - 1), "RIGHT")
    for col in _CENTER_COLS:
        style.add("ALIGN", (col, 2), (col, last - 1), "CENTER")

    table = Table(body, colWidths=col_widths, repeatRows=2)
    table.setStyle(style)

    buffer = BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=page,
        leftMargin=10 * mm,
        rightMargin=10 * mm,
        topMargin=10 * mm,
        bottomMargin=10 * mm,
        title=f"Danh sách đăng ký đậu xe {month:02d}/{year}",
    )
    story = [
        Paragraph(f"DANH SÁCH ĐĂNG KÝ ĐẬU XE THÁNG {month:02d}/{year}", title_style),
        Paragraph(f"Parking registration list — {month:02d}/{year}", subtitle_style),
        Spacer(1, 6),
        table,
    ]
    doc.build(story)
    return buffer.getvalue()
