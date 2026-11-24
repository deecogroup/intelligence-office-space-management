"""Fictional, repeatable Directory seed data for BeBee and a second tenant.

Loaded by the Parking seed (`python -m deeco.modules.parking.seed`), which needs these
rows first. Ids come from `deeco.shared.seed`, so Parking refers to the same rows.
"""

import uuid
from datetime import UTC, datetime

from sqlalchemy.orm import Session

from deeco.core.tenancy import set_tenant
from deeco.modules.directory.models import Company, CompanyEmail, Member, Vehicle
from deeco.modules.directory.service import check_plate_format, normalize_plate
from deeco.shared.seed import BEBEE_TENANT_ID, seed_id

# key: (name, tax code, unit, notice language: null means Vietnamese)
COMPANIES = {
    "acme": ("Công ty TNHH Acme", "0312345678", "Tầng 5", None),
    "lotus": ("Công ty CP Lotus", "0398765432", "Tầng 8", None),
    "orchid": ("Công ty TNHH Orchid", "0301122334", "Tầng 9", "en"),
}

# key: (car, scooter) space limits; null means no limit. Against the Parking seed: Acme holds
# 2 cars (one more fits: Em's car) and 2 scooters; Lotus 1 car (from Jan 2027) and 2 scooters
# (at its limit); Orchid has no limit.
SPACE_LIMITS = {
    "acme": (3, 3),
    "lotus": (2, 2),
    "orchid": (None, None),
}

# Two notice addresses, one, and none (Orchid).
COMPANY_EMAILS = {
    "acme-accounting": ("acme", "ketoan@acme.example", "Kế toán"),
    "acme-office": ("acme", "vanphong@acme.example", "Văn phòng"),
    "lotus-accounting": ("lotus", "ketoan@lotus.example", "Kế toán"),
}

# key: (full name, company, role)
MEMBERS = {
    "anh": ("Nguyễn Văn Anh", "acme", "administrator"),
    "binh": ("Trần Thị Bình", "acme", "member"),
    "em": ("Võ Thị Em", "acme", "member"),
    "giang": ("Đặng Hoàng Giang", "acme", "member"),
    "linh": ("Ngô Thùy Linh", "acme", "member"),
    "chi": ("Lê Minh Chi", "lotus", "administrator"),
    "dung": ("Phạm Quốc Dũng", "lotus", "member"),
    "hoa": ("Bùi Thị Hoa", "lotus", "member"),
    "khanh": ("Hồ Gia Khánh", "lotus", "member"),
    "mai": ("Hoàng Thanh Mai", "orchid", "administrator"),
    "nam": ("Đỗ Hải Nam", "orchid", "member"),
}

DEACTIVATED_MEMBERS = {"nam": "Nghỉ việc ngày 01/11/2026"}

# key: (member, type, plate with {c}/{s} for the province code, brand and model)
VEHICLES = {
    "car-anh": ("anh", "car", "{c}A-123.45", "Toyota Vios"),
    "car-binh": ("binh", "car", "{c}G-678.90", "Honda City"),
    "car-chi": ("chi", "car", "{c}F-246.80", "Mazda CX-5"),
    "car-dung": ("dung", "car", "{c}K-135.79", "Kia Morning"),
    "car-em": ("em", "car", "{c}A-999.01", "Hyundai Accent"),
    "scooter-giang": ("giang", "scooter", "{s}-B1 234.56", "Honda Vision"),
    "scooter-hoa": ("hoa", "scooter", "{s}-C2 345.67", "Yamaha Exciter"),
    "scooter-khanh-old": ("khanh", "scooter", "{s}-D3 111.22", "Honda Wave Alpha"),
    "scooter-khanh-new": ("khanh", "scooter", "{s}-D3 456.78", "Honda SH Mode"),
    "scooter-linh": ("linh", "scooter", "{s}-E4 567.89", "Honda Air Blade"),
}

# Khanh replaced the old scooter on 1 Nov 2026 (the Parking allocation kept its card).
DEACTIVATED = {"scooter-khanh-old": "Đổi xe ngày 01/11/2026"}

# Province codes: Ho Chi Minh City for BeBee, Hanoi for the second tenant.
PROVINCES = {BEBEE_TENANT_ID: ("51", "59")}
OTHER_PROVINCES = ("30", "29")


def seed_tenant(session: Session, tenant_id: uuid.UUID) -> None:
    set_tenant(session, tenant_id)

    def sid(key: str) -> uuid.UUID:
        return seed_id(tenant_id, key)

    for key, (name, tax_code, unit, language) in COMPANIES.items():
        session.merge(
            Company(
                id=sid(f"company:{key}"),
                tenant_id=tenant_id,
                name=name,
                tax_code=tax_code,
                billing_address=f"{unit}, 12 Nguyễn Huệ, Quận 1, TP. Hồ Chí Minh",
                unit=unit,
                language=language,
                car_space_limit=SPACE_LIMITS[key][0],
                scooter_space_limit=SPACE_LIMITS[key][1],
            )
        )
    session.flush()

    for key, (company, email, label) in COMPANY_EMAILS.items():
        session.merge(
            CompanyEmail(
                id=sid(f"company-email:{key}"),
                tenant_id=tenant_id,
                company_id=sid(f"company:{company}"),
                email=email,
                label=label,
            )
        )
    session.flush()

    for key, (full_name, company, role) in MEMBERS.items():
        reason = DEACTIVATED_MEMBERS.get(key)
        session.merge(
            Member(
                id=sid(f"member:{key}"),
                tenant_id=tenant_id,
                company_id=sid(f"company:{company}"),
                full_name=full_name,
                email=f"{key}@{company}.example",
                role=role,
                is_company_contact=role == "administrator",
                deactivated_at=datetime(2026, 11, 1, tzinfo=UTC) if reason else None,
                deactivated_reason=reason,
            )
        )
    session.flush()

    car, scooter = PROVINCES.get(tenant_id, OTHER_PROVINCES)
    for key, (member, vehicle_type, plate_raw, brand_model) in VEHICLES.items():
        plate_raw = plate_raw.format(c=car, s=scooter)
        plate = normalize_plate(plate_raw)
        reason = DEACTIVATED.get(key)
        session.merge(
            Vehicle(
                id=sid(f"vehicle:{key}"),
                tenant_id=tenant_id,
                member_id=sid(f"member:{member}"),
                plate=plate,
                plate_raw=plate_raw,
                plate_verified=check_plate_format(plate),
                vehicle_type=vehicle_type,
                brand_model=brand_model,
                deactivated_at=datetime(2026, 11, 1, tzinfo=UTC) if reason else None,
                deactivated_reason=reason,
            )
        )
    session.flush()
