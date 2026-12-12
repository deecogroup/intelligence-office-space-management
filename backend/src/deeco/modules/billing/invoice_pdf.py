"""Render the BIZONE vehicle list PDF and the BeBee PAYMENT REQUEST invoice PDF.

US-20 attaches both to the monthly payment-notice email. Both renderers are dumb:
all business logic and DB lookups happen in service.py; the renderers receive
pre-formatted display data and produce bytes.

Layout ported verbatim from the approved preview_pdfs.py script. The only change
from the preview is replacing the module-level fake sample data with function
parameters.

Fonts: same bundled DejaVu family as notice_pdf.py — registered once,
       process-wide; the PDF embeds them so accents render on any reader.
"""

from __future__ import annotations

from dataclasses import dataclass
from io import BytesIO

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

# Reuse font registration from notice_pdf — same bundled DejaVu faces, same guard.
from deeco.modules.billing.notice_pdf import _ensure_fonts

FONT = "DejaVuSans"
FONT_BOLD = "DejaVuSans-Bold"

NAVY = colors.HexColor("#1F3864")
YELLOW = colors.HexColor("#FFF2CC")
GREY = colors.HexColor("#F2F2F2")


def _money(value: int) -> str:
    """Whole VND, dotted the Vietnamese way: 2750000 → 2.750.000."""
    return f"{value:,}".replace(",", ".")


def _money_vnd(value: int) -> str:
    """Invoice style: 2750000 → 2.750.000 VND. VND has no sub-unit, so no ",0"."""
    return f"{value:,}".replace(",", ".") + " VND"


# ---------------------------------------------------------------------------
# Constants — ported verbatim from the approved preview
# ---------------------------------------------------------------------------

LIST_HEADERS = [
    ("STT", "No."),
    ("Mã thẻ", "Card no."),
    ("Chủ xe", "Owner"),
    ("Biển số", "Plate"),
    ("Loại xe", "Type"),
    ("Nhãn hiệu", "Brand"),
    ("Ngày bắt đầu", "Start"),
    ("Ngày kết thúc", "End"),
    ("Trạng thái thẻ", "Card status"),
    ("Hệ số tháng", "Factor"),
    ("Đơn giá", "Unit price"),
    ("Thành tiền\n(trước VAT)", "Amount (excl. VAT)"),
    ("Ghi chú", "Note"),
]
LIST_WIDTHS = [4, 7, 16, 11, 7, 10, 9, 9, 9, 7, 10, 11, 13]

RULES_TITLE = "QUY ĐỊNH ĐĂNG KÝ / HUỶ THẺ XE"
RULES = [
    "1. Đăng ký thẻ xe 01 ngày trước ngày bắt đầu.",
    # Matches billing.service.fee_basis: the 15th itself is charged half on both sides.
    "2. Bắt đầu gửi xe trước ngày 15 của tháng được tính tròn 01 tháng. Bắt đầu từ ngày 15 "
    "trở đi được tính 0,5 tháng.",
    "3. Huỷ xe (ngày kết thúc) từ ngày 15 trở về trước được tính 0,5 tháng. Huỷ xe sau ngày "
    "15 của tháng được tính tròn 01 tháng.",
    "4. Tất cả thẻ mới được bảo hành 06 tháng đối với lỗi kỹ thuật của chip thẻ, áp dụng trong "
    "trường hợp chip không thể đọc được trên hệ thống và thẻ không có dấu hiệu nứt, gãy, cong, "
    "méo, biến dạng hoặc bị ảnh hưởng bởi các tác động từ môi trường như nước, độ ẩm, hoá chất "
    "hoặc các tác động khác trong quá trình sử dụng.",
    "5. Phí làm mất thẻ / thẻ bị hư hỏng có dấu hiệu nứt, gãy, cong, méo, biến dạng hoặc bị ảnh "
    "hưởng bởi các tác động từ môi trường như nước, độ ẩm, hoá chất hoặc các tác động khác trong "
    "quá trình sử dụng không do lỗi của chip trong thẻ: 120.000 VNĐ / thẻ.",
]

# No unit price (BeBee, 12 Dec 2026): a parking or card row holds lines at several prices.
INV_HEADERS = ["Description", "Quantity", "Amount (excl. VAT)", "VAT (%)", "Total (incl. VAT)"]
INV_WIDTHS = [46, 10, 19, 7, 18]


# ---------------------------------------------------------------------------
# Data holders — passed pre-formatted from service.py (renderers are dumb)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CardFeeRow:
    """One card replacement at the top of the vehicle list PDF, pre-formatted."""

    replaced_on: str  # e.g. "12/12/2026"
    reason: str  # "Mất thẻ" or "Thẻ hỏng"
    cards: str  # "BV007 → 0012"
    member_name: str
    plate: str
    amount: str  # before VAT, e.g. "120.000"


@dataclass(frozen=True)
class VehicleListRow:
    """One vehicle row in the BIZONE vehicle list PDF.

    All string fields are already formatted for display by service.py;
    the renderer just builds Paragraph objects from them.
    """

    card_code: str
    member_name: str
    plate: str
    vehicle_type_vi: str  # "Xe máy" or "Ô tô"
    brand_model: str
    start_date: str  # e.g. "01/11/2026"
    end_date: str  # e.g. "30/11/2026" or ""
    card_status: str  # e.g. "Đang dùng"
    factor: str  # "1.0" or "0.5"
    unit_rate: str  # e.g. "250.000" (full-month rate, pre-formatted)
    amount: str  # e.g. "250.000" (basis-adjusted amount, pre-formatted)
    note: str


@dataclass(frozen=True)
class IssuerInfo:
    """Fixed BeBee billing entity, from config (the right block of the invoice)."""

    name: str
    address: str
    city: str
    tax: str


@dataclass(frozen=True)
class BankInfo:
    """Bank and payee info for the invoice footer, from config."""

    payee_name: str
    bank_name: str
    bank_account: str
    reg_footer: str


# ---------------------------------------------------------------------------
# PDF 1 — BIZONE vehicle list ("DANH SÁCH GỬI XE")
# ---------------------------------------------------------------------------


def render_parking_vehicle_list_pdf(
    *,
    company_name: str,
    year: int,
    month: int,
    rows: list[VehicleListRow],
    scooter_factor: float,
    car_factor: float,
    company_fee: int,
    card_fees: list[CardFeeRow] | None = None,
    card_fee_total: int = 0,
) -> bytes:
    """Render the BIZONE-style monthly vehicle list as a landscape-A4 PDF.

    Card replacements of the month (`card_fees`), when there are any, come first: one row per
    card with its total before VAT, so the customer sees which cards the fee is for (the
    invoice prints them as one line).

    Layout ported verbatim from the approved preview_pdfs.render_vehicle_list_pdf().
    All display data must be pre-formatted by the caller (service.py).

    Args:
        company_name:   Customer company name, used in the title and sub-header.
        year, month:    Billing period.
        rows:           One VehicleListRow per vehicle, all fields pre-formatted.
        scooter_factor: Sum of monthly factors for scooter vehicles (e.g. 2.5).
        car_factor:     Sum of monthly factors for car vehicles.
        company_fee:    Total pre-VAT fee for the company (integer VND).
    """
    _ensure_fonts()

    page = landscape(A4)
    usable = page[0] - 20 * mm  # 10 mm margin each side
    unit = usable / sum(LIST_WIDTHS)
    col_widths = [u * unit for u in LIST_WIDTHS]

    # Paragraph styles — verbatim from preview.
    title = ParagraphStyle("lt", fontName=FONT_BOLD, fontSize=13, leading=16, alignment=TA_LEFT)
    info = ParagraphStyle("li", fontName=FONT, fontSize=9, leading=13)
    head = ParagraphStyle(
        "lh",
        fontName=FONT_BOLD,
        fontSize=7,
        leading=8.5,
        alignment=TA_CENTER,
        textColor=colors.white,
    )
    cell = ParagraphStyle("lc", fontName=FONT, fontSize=7.5, leading=9.5)
    cell_c = ParagraphStyle("lcc", parent=cell, alignment=TA_CENTER)
    cell_r = ParagraphStyle("lcr", parent=cell, alignment=TA_RIGHT)
    red_r = ParagraphStyle(
        "lrr",
        parent=cell_r,
        fontName=FONT_BOLD,
        textColor=colors.HexColor("#C00000"),
    )
    tot_r = ParagraphStyle(
        "ltotr",
        parent=cell_r,
        fontName=FONT_BOLD,
        textColor=colors.white,
    )

    # --- Summary block (top): scooter factor | car factor | total pre-VAT fee ---
    sum_head = [
        Paragraph(t, head)
        for t in (
            "Xe máy (quy đổi tháng)",
            "Ô tô (quy đổi tháng)",
            "PHÍ XUẤT DNTT (trước VAT)",
        )
    ]
    sum_val = [
        Paragraph(f"{scooter_factor:.1f}", cell_c),
        Paragraph(f"{car_factor:.1f}", cell_c),
        Paragraph(_money(company_fee), red_r),
    ]
    sum_table = Table(
        [sum_head, sum_val],
        colWidths=[usable * 0.3, usable * 0.3, usable * 0.4],
    )
    sum_table.setStyle(
        TableStyle(
            [
                ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#888888")),
                ("BACKGROUND", (0, 0), (-1, 0), NAVY),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ]
        )
    )

    # --- Card replacements (top): one row per card + TỔNG ---
    card_table = None
    if card_fees:
        card_rows: list[list] = [
            [
                Paragraph(t, head)
                for t in (
                    "STT<br/>No.",
                    "Ngày<br/>Date",
                    "Lý do<br/>Reason",
                    "Thẻ cũ → thẻ mới<br/>Old → new card",
                    "Chủ xe<br/>Owner",
                    "Biển số<br/>Plate",
                    "Thành tiền (trước VAT)<br/>Amount",
                )
            ]
        ]
        for idx, c in enumerate(card_fees, 1):
            card_rows.append(
                [
                    Paragraph(str(idx), cell_c),
                    Paragraph(c.replaced_on, cell_c),
                    Paragraph(c.reason, cell_c),
                    Paragraph(c.cards, cell_c),
                    Paragraph(c.member_name, cell),
                    Paragraph(c.plate, cell_c),
                    Paragraph(c.amount, cell_r),
                ]
            )
        card_rows.append(
            [Paragraph("TỔNG", head)]
            + [Paragraph("", cell)] * 5
            + [Paragraph(_money(card_fee_total), tot_r)]
        )
        card_last = len(card_rows) - 1
        widths = [0.05, 0.1, 0.1, 0.17, 0.25, 0.15, 0.18]
        card_table = Table(card_rows, colWidths=[usable * w for w in widths], repeatRows=1)
        card_table.setStyle(
            TableStyle(
                [
                    ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#888888")),
                    ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                    ("TOPPADDING", (0, 0), (-1, -1), 3),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
                    ("BACKGROUND", (0, 0), (-1, 0), NAVY),
                    ("SPAN", (0, card_last), (5, card_last)),
                    ("BACKGROUND", (0, card_last), (-1, card_last), NAVY),
                    ("ALIGN", (0, card_last), (5, card_last), "RIGHT"),
                ]
            )
        )

    # --- Main table: one header row + one row per vehicle + TỔNG footer ---
    body: list[list] = [[Paragraph(f"{vi}<br/>{en}", head) for vi, en in LIST_HEADERS]]
    for idx, row in enumerate(rows, 1):
        body.append(
            [
                Paragraph(str(idx), cell_c),
                Paragraph(row.card_code, cell_c),
                Paragraph(row.member_name, cell),
                Paragraph(row.plate, cell_c),
                Paragraph(row.vehicle_type_vi, cell_c),
                Paragraph(row.brand_model, cell),
                Paragraph(row.start_date, cell_c),
                Paragraph(row.end_date, cell_c),
                Paragraph(row.card_status, cell_c),
                Paragraph(row.factor, cell_c),
                Paragraph(row.unit_rate, cell_r),
                Paragraph(row.amount, cell_r),
                Paragraph(row.note, cell),
            ]
        )
    # TỔNG row: columns 0–10 merged, column 11 = total, column 12 = blank.
    body.append(
        [Paragraph("TỔNG", head)]
        + [Paragraph("", cell)] * 10
        + [Paragraph(_money(company_fee), tot_r), Paragraph("", cell)]
    )
    last = len(body) - 1

    table = Table(body, colWidths=col_widths, repeatRows=1)
    style = TableStyle(
        [
            ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#888888")),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("LEFTPADDING", (0, 0), (-1, -1), 3),
            ("RIGHTPADDING", (0, 0), (-1, -1), 3),
            ("TOPPADDING", (0, 0), (-1, -1), 3),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
            ("BACKGROUND", (0, 0), (-1, 0), NAVY),
            ("SPAN", (0, last), (10, last)),
            ("BACKGROUND", (0, last), (-1, last), NAVY),
            ("FONTNAME", (0, last), (-1, last), FONT_BOLD),
            ("ALIGN", (0, last), (10, last), "RIGHT"),
        ]
    )
    # Like the BIZONE original: manual-input cells are yellow, formula cells
    # (Đơn giá col 10, Thành tiền col 11) are grey. Body rows only.
    for col in range(len(LIST_HEADERS)):
        if col not in (10, 11):
            style.add("BACKGROUND", (col, 1), (col, last - 1), YELLOW)
    style.add("BACKGROUND", (10, 1), (11, last - 1), GREY)
    table.setStyle(style)

    # --- Rules block (bottom) ---
    rule_title = ParagraphStyle(
        "rt",
        fontName=FONT_BOLD,
        fontSize=9,
        leading=12,
        alignment=TA_CENTER,
        textColor=colors.white,
    )
    rule_body = ParagraphStyle("rb", fontName=FONT, fontSize=7.5, leading=10)
    rule_rows = [[Paragraph(RULES_TITLE, rule_title)]] + [[Paragraph(r, rule_body)] for r in RULES]
    rule_table = Table(rule_rows, colWidths=[usable])
    rule_table.setStyle(
        TableStyle(
            [
                ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#888888")),
                ("BACKGROUND", (0, 0), (0, 0), NAVY),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                ("LEFTPADDING", (0, 0), (-1, -1), 6),
                ("RIGHTPADDING", (0, 0), (-1, -1), 6),
            ]
        )
    )

    buffer = BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=page,
        leftMargin=10 * mm,
        rightMargin=10 * mm,
        topMargin=10 * mm,
        bottomMargin=12 * mm,
        title=f"Danh sach gui xe {month:02d}-{year}",
    )
    story = [
        Paragraph(f"DANH SÁCH GỬI XE — {company_name}", title),
        Spacer(1, 4),
        Paragraph(
            f"<b>Công ty:</b> {company_name}    "
            f"<b>Kỳ tính phí:</b> {month:02d}/{year}    "
            f"<b>Số lượng xe:</b> {len(rows)}",
            info,
        ),
        Spacer(1, 6),
        *(
            [
                Paragraph(f"<b>PHÍ CẤP LẠI THẺ XE</b> ({len(card_fees)} thẻ)", info),
                Spacer(1, 3),
                card_table,
                Spacer(1, 10),
                Paragraph("<b>PHÍ GỬI XE</b>", info),
                Spacer(1, 3),
            ]
            if card_table is not None
            else []
        ),
        sum_table,
        Spacer(1, 8),
        table,
        Spacer(1, 10),
        rule_table,
    ]
    doc.build(story)
    return buffer.getvalue()


# ---------------------------------------------------------------------------
# PDF 2 — BeBee PAYMENT REQUEST invoice
# ---------------------------------------------------------------------------


def render_payment_request_pdf(
    *,
    buyer_name: str,
    buyer_address: str,
    buyer_tax: str,
    invoice_number: str,
    invoice_date: str,  # pre-formatted, e.g. "01/12/2026"
    due_date: str,  # pre-formatted, e.g. "10/12/2026"
    lines: list[tuple],  # (desc, qty, unit_price, vat_pct, amount, vat_amount, total)
    totals: dict,  # {subtotal, discount, taxable, vat8, vat10, total, due} — all int
    issuer: IssuerInfo,
    bank: BankInfo,
) -> bytes:
    """Render the BeBee PAYMENT REQUEST invoice as a portrait-A4 PDF.

    Layout ported verbatim from the approved preview_pdfs.render_invoice_pdf().
    All business data must be pre-computed and pre-formatted by the caller (service.py).

    Args:
        buyer_name:     The customer company being billed (LEFT header block).
        buyer_address:  Customer billing address.
        buyer_tax:      Customer tax code.
        invoice_number: The notice's notice_number, used as the PDF document title.
        invoice_date:   The notice's invoice date (fixed at its first send), pre-formatted.
        due_date:       Invoice date + 9 days, pre-formatted.
        lines:          One tuple per invoice line; each is
                        (description, qty, unit_price, vat_pct, amount, vat_amount, total).
        totals:         Aggregated totals dict; all values are integers (VND). VAT is
                        `vat_by_rate` ({percent: amount}), or vat8 / vat10.
        issuer:         Fixed BeBee billing entity from config (RIGHT header block).
        bank:           Bank and payee details for the footer.
    """
    _ensure_fonts()

    page = A4
    usable = page[0] - 32 * mm  # 16 mm margins each side
    unit = usable / sum(INV_WIDTHS)
    col_widths = [u * unit for u in INV_WIDTHS]

    # Paragraph styles — verbatim from preview.
    title_s = ParagraphStyle(
        "pt",
        fontName=FONT,
        fontSize=21,
        leading=25,
        textColor=colors.HexColor("#3c3c3c"),
    )
    block = ParagraphStyle(
        "bk",
        fontName=FONT,
        fontSize=8.5,
        leading=12.5,
        textColor=colors.HexColor("#333333"),
    )
    meta = ParagraphStyle(
        "mt",
        fontName=FONT,
        fontSize=8.5,
        leading=13,
        textColor=colors.HexColor("#333333"),
    )
    head = ParagraphStyle("ih", fontName=FONT_BOLD, fontSize=8.5, leading=11)
    head_r = ParagraphStyle("ihr", parent=head, alignment=TA_RIGHT)
    cell = ParagraphStyle(
        "ic",
        fontName=FONT,
        fontSize=8.5,
        leading=12,
        textColor=colors.HexColor("#222222"),
    )
    cell_r = ParagraphStyle("icr", parent=cell, alignment=TA_RIGHT)
    foot = ParagraphStyle(
        "ft",
        fontName=FONT,
        fontSize=8,
        leading=12.5,
        textColor=colors.HexColor("#333333"),
    )
    foot_small = ParagraphStyle(
        "fs",
        fontName=FONT,
        fontSize=7,
        leading=10,
        textColor=colors.HexColor("#888888"),
    )

    # --- Header: 3 columns ---
    # LEFT = buyer (the customer company being billed) with the PAYMENT REQUEST title.
    left_html = f"<b>{buyer_name}</b><br/>{buyer_address}<br/>Tax number: {buyer_tax}"
    left_cell = [
        Paragraph("PAYMENT REQUEST", title_s),
        Spacer(1, 6),
        Paragraph(left_html, block),
    ]
    # MIDDLE = notice number, invoice date and due date.
    meta_html = (
        f"<b>Notice No.</b><br/>{invoice_number}<br/><br/>"
        f"<b>Invoice Date</b><br/>{invoice_date}<br/><br/><b>Due Date</b><br/>{due_date}"
    )
    # RIGHT = BeBee's fixed billing entity from config.
    right_html = f"{issuer.name}<br/>{issuer.address}<br/>{issuer.city}<br/>{issuer.tax}"
    header = Table(
        [[left_cell, Paragraph(meta_html, meta), Paragraph(right_html, block)]],
        colWidths=[usable * 0.50, usable * 0.21, usable * 0.29],
    )
    header.setStyle(
        TableStyle(
            [
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                ("TOPPADDING", (0, 0), (-1, -1), 0),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
            ]
        )
    )

    # --- Line table: header underline + thin row rules, no vertical lines ---
    header_row = [Paragraph(INV_HEADERS[0], head)] + [Paragraph(h, head_r) for h in INV_HEADERS[1:]]
    body: list[list] = [header_row]
    for desc, qty, _unit_price, vat_pct, amount, _vat, _tot in lines:
        # The amount before VAT, the VAT percent, then the VAT-inclusive total.
        body.append(
            [
                Paragraph(desc, cell),
                Paragraph(str(qty), cell_r),
                Paragraph(_money_vnd(amount), cell_r),
                Paragraph(str(vat_pct), cell_r),
                Paragraph(_money_vnd(_tot), cell_r),
            ]
        )
    line_table = Table(body, colWidths=col_widths, repeatRows=1)
    n = len(body)
    line_style = TableStyle(
        [
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), 2),
            ("RIGHTPADDING", (0, 0), (-1, -1), 2),
            ("TOPPADDING", (0, 0), (-1, 0), 6),
            ("BOTTOMPADDING", (0, 0), (-1, 0), 8),
            ("TOPPADDING", (0, 1), (-1, -1), 10),
            ("BOTTOMPADDING", (0, 1), (-1, -1), 10),
            ("LINEBELOW", (0, 0), (-1, 0), 0.8, colors.HexColor("#333333")),  # header rule
        ]
    )
    for r in range(1, n):
        line_style.add("LINEBELOW", (0, r), (-1, r), 0.3, colors.HexColor("#dddddd"))
    line_table.setStyle(line_style)

    # --- Totals block (right-aligned) ---
    def _trow(label_text: str, amt: int, bold: bool = False) -> list:
        s = ParagraphStyle(
            "trl",
            fontName=FONT_BOLD if bold else FONT,
            fontSize=9,
            leading=13,
            alignment=TA_RIGHT,
        )
        return [Paragraph(label_text, s), Paragraph(_money_vnd(amt), s)]

    # One VAT row per rate the lines use (`vat_by_rate`); older callers pass vat8 / vat10.
    vat_by_rate = totals.get("vat_by_rate") or {
        8: totals.get("vat8", 0),
        10: totals.get("vat10", 0),
    }
    vat_rows = [_trow(f"TOTAL VAT {pct:.2f} %", amt) for pct, amt in sorted(vat_by_rate.items())]
    if not vat_rows:
        vat_rows = [_trow("TOTAL VAT", 0)]
    totals_rows = [
        _trow("Subtotal", totals["subtotal"]),
        _trow("Discount", totals["discount"]),
        _trow("Taxable Amount", totals["taxable"]),
        *vat_rows,
        _trow("TOTAL VND", totals["total"], bold=True),
        _trow("Amount Due VND", totals["due"], bold=True),
    ]
    total_row = 3 + len(vat_rows)
    totals_table = Table(totals_rows, colWidths=[usable * 0.34, usable * 0.28])
    totals_table.hAlign = "RIGHT"
    totals_table.setStyle(
        TableStyle(
            [
                ("TOPPADDING", (0, 0), (-1, -1), 7),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
                ("RIGHTPADDING", (0, 0), (-1, -1), 2),
                ("LINEABOVE", (0, 3), (-1, 3), 0.5, colors.HexColor("#bbbbbb")),  # above VAT
                ("LINEABOVE", (0, total_row), (-1, total_row), 0.8, colors.HexColor("#333333")),
            ]
        )
    )

    # --- Footer: payment / bank info ---
    footer = [
        Paragraph(f"Please make Payments to {bank.payee_name}", foot),
        Paragraph(bank.bank_name, foot),
        Paragraph(f"Account No: {bank.bank_account}", foot),
        Paragraph(f"Bank: {bank.bank_name}", foot),
        Spacer(1, 10),
        Paragraph(bank.reg_footer, foot_small),
    ]

    buffer = BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=page,
        leftMargin=16 * mm,
        rightMargin=16 * mm,
        topMargin=14 * mm,
        bottomMargin=16 * mm,
        title=f"INV {invoice_number}",
    )
    story = [
        Spacer(1, 10),
        header,
        Spacer(1, 42),
        line_table,
        Spacer(1, 16),
        totals_table,
        Spacer(1, 48),
        *footer,
    ]
    doc.build(story)
    return buffer.getvalue()
