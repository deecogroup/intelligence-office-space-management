"""Build the data-import sample files in this folder from the templates (#79).

Run from backend/: uv run --locked python ../docs/samples/import/make_samples.py
Each file is a filled-in copy of a template in frontend/public/templates, so rerun this after a
template changes. The rows are meant for the local sample data (python -m deeco.modules.parking.seed);
README.md lists what each row tests. All names, emails, plates and tax codes are made up.
"""

import sys
from pathlib import Path

from openpyxl import load_workbook

HERE = Path(__file__).resolve().parent
TEMPLATES = HERE.parents[2] / "frontend" / "public" / "templates"
OUT = Path(sys.argv[1]) if len(sys.argv) > 1 else HERE

ACME, LOTUS, ORCHID = "Công ty TNHH Acme", "Công ty CP Lotus", "Công ty TNHH Orchid"
SEN, MAI, MAY = "Công ty TNHH Sen Vàng", "Công ty Hoa Mai", "Công ty CP Mây Trắng"


def fill(ws, rows, start=2):
    for r, row in enumerate(rows, start=start):
        for c, value in enumerate(row, start=1):
            if value is not None:
                ws.cell(r, c, value)


def monthly(ws, month, rows):
    """Fill a monthly parking list (the "Parking Tháng" layout) for month "mm/yyyy"."""
    mm, yyyy = month.split("/")
    ws["A1"] = f"DANH SÁCH ĐĂNG KÝ ĐẬU XE THÁNG {month}"
    ws["A2"] = f"Từ ngày: 01/{mm}/{yyyy} (ngày bắt đầu sử dụng _ do khách hàng cung cấp)"
    ws["A3"] = f"Đến ngày: 31/{mm}/{yyyy} (ngày cuối sử dụng _ do khách hàng yêu cầu đóng / khóa thẻ)"
    for r, (company, card, owner, plate, brand, kind, start, end, note) in enumerate(rows, start=6):
        for col, value in zip("BCDEFIJP", (company, card, owner, plate, brand, start, end, note), strict=True):
            if value is not None:
                ws[f"{col}{r}"] = value
        ws[f"{'G' if kind == 'car' else 'H'}{r}"] = 1


def template(name):
    return load_workbook(TEMPLATES / name)


# Companies: name, tax code, billing address, phone, unit, notice language, car limit, scooter limit, emails
wb = template("company-list-template.xlsx")
fill(wb["Companies"], [
    ["Công ty TNHH Hải Âu", "0315551234", "88 Lê Lợi, Phường Bến Thành, Quận 1", "028 3829 5566", "Tầng 4", "en",
     1, 6, "accounts@haiau.vn"],
    [ORCHID, None, None, "028 3933 4455"],
    ["CÔNG TY TNHH ACME", "0312345678"],
    [LOTUS, None, None, None, "Tầng 9"],
    ["Công ty TNHH Phương Nam", "12345", None, None, None, "fr"],
    ["Công ty CP Ánh Dương", "0398765432", None, None, "Tầng 2"],
    ["Công ty TNHH Biển Xanh", None, None, None, None, None, "hai", None, "ketoan@bienxanh"],
])
wb.save(OUT / "companies.xlsx")

# Members: company, full name, email, phone, role, job title, language
wb = template("member-list-template.xlsx")
fill(wb["Members"], [
    [LOTUS, "Trương Mỹ Lan", "lan.truong@lotus.example", "0912 345 678", "member", "Lễ tân", "vi"],
    [LOTUS, "Pham Quoc Dung", "dung@lotus.example", "0987 111 222", None, "Kỹ sư"],
    ["Công ty TNHH Gió Mới", "Đinh Thị Nga", "nga@giomoi.vn", None, "administrator"],
    [LOTUS, "Lê Minh Chi", "chi.le@other.example"],
    [LOTUS, None, "nobody@lotus.example"],
    [LOTUS, "Bùi Thị Hoa", "hoa@lotus.example", None, "boss"],
])
wb.save(OUT / "members.xlsx")

# Vehicles: company, owner, owner email, plate, vehicle type, brand and model, plate confirmed
wb = template("vehicle-list-template.xlsx")
fill(wb["Vehicles"], [
    [ACME, "Trần Thị Bình", None, "51G-111.22", "car", "Mazda 3", "yes"],
    [ACME, "Nguyen Van Anh", None, "51A-123.45", "ô tô", "Toyota Vios"],
    [LOTUS, "Lê Minh Chi", "chi@lotus.example", "51F-777.66", "car", "VinFast VF 5"],
    [LOTUS, "Hồ Gia Khánh", None, "51G-678.90", "car"],
    [ACME, "Người Lạ", None, "59-F8 333.44", "scooter"],
    [LOTUS, "Bùi Thị Hoa", None, "59-T1 555.66", "xe tải"],
    ["Công ty Không Có", "Ai Đó", None, "59-F9 444.55", "scooter"],
    [ORCHID, "Đỗ Hải Nam", None, "59-G1 666.77", "scooter", "Honda Vision"],
])
wb.save(OUT / "vehicles.xlsx")

# Parking spaces: zone, vehicle type, space number, holder plate, card code, card issued on, start, end
wb = template("parking-space-list-template.xlsx")
fill(wb["Parking spaces"], [
    ["C3", "car", "C3-01", "51A-999.01", "0009", "28/11/2026", "01/12/2026"],
    ["C3", None, "C3-02"],
    ["C3", None, "C3-03", "51C-202.02", None, None, "01/12/2026"],
    ["S3", "scooter", "S3-01"],
    ["S3", None, "S3-02"],
    ["S3", None, "S3-03"],
    ["C1", None, "C1-01", "51A-123.45", "0001", None, "01/06/2026"],
    ["C1", None, "C1-02", "51G-678.90", None, None, "01/07/2026"],
    ["C1", None, "C1-05", "51F-246.80", "0003", None, "01/12/2026"],
    ["C1", None, "C1-04", "51K-135.79", None, None, "01/12/2026", "31/12/2026"],
    ["C2", None, "C2-01", "59-C2 345.67", None, None, "01/12/2026"],
    ["S2", None, "S2-01", "59-E4 567.89", None, None, "01/12/2026"],
    ["S2", None, "S2-02", "59-B1 234.56", None, None, "15/01/2027", "01/01/2027"],
    ["S2", None, "S2-03", "59-D3 456.78", None, None, "1 Dec 2026"],
    ["S2", None, "S2-04", None, "0010"],
    ["S1", "car", "S1-09"],
    ["P9", None, "P9-01"],
    ["S2", None, "S2/05"],
    ["S2", None, "S2-06"],
    ["S2", None, "s2-06"],
])
wb.save(OUT / "parking-spaces.xlsx")

# Monthly parking list (the format staff keep today)
wb = template("monthly-parking-list-template.xlsx")
monthly(wb["Parking Tháng"], "12/2026", [
    (LOTUS, "2010", "Bui Thi Hoa", "59-C9 888.77", "Honda Lead", "scooter", "01/12/2026", None, "Xe thứ hai"),
    (LOTUS, "2011", "Hồ Gia Khánh", "51A-123.45", "Toyota Vios", "car", "01/12/2026", None, None),
    ("Công ty TNHH Bình Minh", "2012", "Vũ Đức Thịnh", "59-H1 456.78", "Yamaha Janus", "scooter", "18/12/2026", None,
     "Đăng ký mới"),
])
wb.save(OUT / "monthly-parking-list.xlsx")

# Whole workbook: every sheet, plus a monthly list tab and a tab the import ignores
wb = template("import-workbook-template.xlsx")
fill(wb["Companies"], [
    [SEN, "0319876543", "12 Nguyễn Huệ, Phường Bến Nghé, Quận 1", "028 3822 1234", "Tầng 3", "vi", 2, 10,
     "ketoan@senvang.vn; admin@senvang.vn"],
    [ACME, None, None, "028 3911 2233", "Tầng 6"],
    [MAI, "12345"],
    [MAY, None, None, None, None, None, 1],
])
fill(wb["Members"], [
    [SEN, "Phan Thị Hạnh", "hanh.phan@senvang.vn", "0903 123 456", "administrator", "Giám đốc", "vi"],
    [SEN, "Lý Văn Tâm", "tam.ly@senvang.vn", None, "member"],
    [ACME, "Tran Thi Binh", "binh@acme.example", "0908 765 432", None, "Kế toán"],
    [MAI, "Đỗ Văn Tư", "tu@hoamai.vn"],
    [SEN, "Ngô Bảo", "not-an-email"],
    [MAY, "Trịnh Văn Khoa", "khoa@maytrang.vn"],
])
fill(wb["Vehicles"], [
    [SEN, "Phan Thị Hạnh", None, "51H-777.88", "car", "Ford Ranger"],
    [SEN, "Lý Văn Tâm", None, "59-F5 678.12", "xe máy", "Honda Lead"],
    [ACME, "Nguyễn Văn Anh", None, "51A-123.45", "car", "Toyota Vios"],
    [SEN, "Lý Văn Tâm", None, "51G-678.90", "car"],
    [MAI, "Đỗ Văn Tư", None, "59-F6 111.22", "scooter"],
    [SEN, "Ngô Bảo", None, "59-F7 222.33", "scooter"],
    [MAY, "Trịnh Văn Khoa", None, "51K-246.01", "car", "Kia Seltos"],
    [MAY, "Trịnh Văn Khoa", None, "51K-246.02", "car", "Kia Carnival"],
    [ORCHID, "Hoàng Thanh Mai", None, "59-G2 789.01", "scooter", "Honda Vision"],
])
# Zones C4 and S4, so this file and parking-spaces.xlsx (C3, S3) load in either order.
fill(wb["Parking spaces"], [
    ["C4", "car", "C4-01", "51H-777.88", "0010", None, "01/12/2026"],
    ["C4", None, "C4-02", "51K-246.01", None, None, "01/12/2026"],
    ["C4", None, "C4-03", "51K-246.02", None, None, "01/12/2026"],
    ["S4", "scooter", "S4-01", "59-F5 678.12", "BB-3001", "25/11/2026", "01/12/2026", "31/12/2026"],
    ["S4", None, "S4-02", "59-G2 789.01", None, None, "01/12/2026"],
    ["S4", None, "S4-03", "59-F7 222.33", None, None, "01/12/2026"],
    ["S4", None, "S4-04"],
    ["S4", None, "S4-05"],
    ["C1", None, "C1-01", "51A-123.45", "0001", None, "01/06/2026"],
])
month = template("monthly-parking-list-template.xlsx")["Parking Tháng"]
monthly(month, "12/2026", [
    (SEN, "2006", "Ly Van Tam", "59-F5 999.01", "Honda Vision", "scooter", "01/12/2026", "31/12/2026", "Đăng ký mới"),
    (ACME, "1005", "Võ Thị Em", "51A-999.01", "Hyundai Accent", "car", "15/12/2026", None, None),
    (SEN, "2007", "Lý Văn Tâm", None, "Honda Wave", "scooter", "01/12/2026", None, None),
])
tab = wb.create_sheet("Tháng 12")
for row in month.iter_rows():
    for cell in row:
        if cell.value is not None:
            tab.cell(cell.row, cell.column, cell.value)
for letter, dim in month.column_dimensions.items():
    tab.column_dimensions[letter].width = dim.width
wb.create_sheet("Notes")["A1"] = "Ghi chú nội bộ: không nhập."
wb.save(OUT / "whole-workbook.xlsx")

print("\n".join(str(p) for p in sorted(OUT.glob("*.xlsx"))))
