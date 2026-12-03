"""Data import #79: reading the workbook and the Companies, Members and Vehicles sheets.

Against the Directory seed on PostgreSQL. Acme, Lotus and Orchid are the seed's companies;
seed members' emails are `<key>@<company>.example`, BeBee's car plates start with 51 and the
other tenant's with 30. Everything is fictional.
"""

import time

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from deeco.modules.directory import service as directory
from deeco.modules.directory import workbook
from deeco.modules.directory.models import Company, Member, Vehicle
from deeco.modules.directory.schemas import MemberIdentityCreate
from deeco.modules.imports import service
from deeco.shared.spreadsheet import fold, yes_no

from .conftest import BEBEE, book

ACME, LOTUS, ORCHID = "Công ty TNHH Acme", "Công ty CP Lotus", "Công ty TNHH Orchid"
COMPANY_HEADER = [
    "Company name*",
    "Tax code",
    "Billing address",
    "Phone",
    "Unit",
    "Notice language",
    "Car space limit",
    "Scooter space limit",
    "Notice emails",
]
MEMBER_HEADER = ["Company*", "Full name*", "Email", "Phone", "Role", "Job title", "Language"]
VEHICLE_HEADER = [
    "Company*",
    "Owner*",
    "Owner email",
    "Plate*",
    "Vehicle type*",
    "Brand and model",
    "Plate confirmed",
]


def run(db: Session, content: bytes, *, dry_run: bool = True, kind=None):
    return service.run_import(db, BEBEE, content, kind=kind, dry_run=dry_run, actor="staff-1")


def sheet(report, name: str):
    return next(s for s in report.sheets if s.name == name)


def rows(report, name: str) -> dict[int, object]:
    return {r.row: r for r in sheet(report, name).rows}


def count(db: Session, model) -> int:
    return db.scalar(select(func.count()).select_from(model).where(model.tenant_id == BEBEE))


def company(db: Session, name: str) -> Company | None:
    return db.scalar(select(Company).where(Company.tenant_id == BEBEE, Company.name == name))


# Shared reading helpers


def test_fold_and_yes_no() -> None:
    assert fold("  Nguyễn  Văn ANH ") == "nguyen van anh"
    assert fold("Đặng") == "dang"
    assert [yes_no(v) for v in ("yes", "Có", "x", "không", "FALSE", None, True)] == [
        True,
        True,
        True,
        False,
        False,
        None,
        True,
    ]
    with pytest.raises(ValueError):
        yes_no("maybe")


# Finding each sheet's kind


def test_sheets_are_found_by_name_and_by_header(db: Session) -> None:
    content = book(
        ("Công ty", [COMPANY_HEADER, ["Công ty TNHH Sen Vàng"]]),
        (
            "Sheet2",
            [["Họ và tên", "Tên công ty", "E-mail"], ["Lý Văn Tâm", "Công ty TNHH Sen Vàng"]],
        ),
        ("Notes", [["Anything", "else"], ["a", "b"]]),
        ("Old", [VEHICLE_HEADER]),
        hidden=("Old",),
    )
    report = run(db, content)
    assert report.errors == []
    kinds = {s.name: (s.kind, s.status) for s in report.sheets}
    assert kinds == {
        "Công ty": ("companies", "checked"),
        "Sheet2": ("members", "checked"),
        "Notes": (None, "skipped"),
        "Old": (None, "skipped"),
    }
    assert sheet(report, "Notes").warnings == ["Not recognised, skipped."]
    assert sheet(report, "Old").warnings == ["Hidden sheet, skipped."]


MONTHLY_HEADER = [
    "STT", "Tên CTY", "Mã Thẻ", "Chủ xe", "Số xe", "Loại nhãn hiệu xe", "Xe 04 bánh",
    "Xe 02 bánh", "Ngày bắt đầu", "Ngày kết thúc", "Tính Phí", None, "Ghi chú",
]  # fmt: skip


def monthly(*rows: list) -> tuple[str, list[list]]:
    """A "Tháng 11" sheet laid out like the #26 template: rows of (company, owner, plate)."""
    sub_header = [None] * 10 + ["1 Tháng", "1/2 Tháng", None]
    data = [
        [n, company, None, owner, plate, None, None, 1, "01/11/2026", "30/11/2026"]
        for n, (company, owner, plate) in enumerate(rows, start=1)
    ]
    title = ["DANH SÁCH ĐĂNG KÝ ĐẬU XE THÁNG 11/2026"]
    return ("Tháng 11", [title, MONTHLY_HEADER, sub_header, *data, [None, "TỔNG"]])


def test_the_monthly_parking_list_loads_after_the_other_sheets(db: Session) -> None:
    content = book(
        ("Members", [MEMBER_HEADER, ["Công ty TNHH Sen Vàng", "Lý Văn Tâm", "tam@sen.example"]]),
        monthly(
            # Tâm comes from the Members sheet, typed here without accents.
            ["Công ty TNHH Sen Vàng", "Ly Van Tam", "59-F5 111.22"],
            ["Công ty TNHH Sen Vàng", "Lý Văn Tâm", "59-F5 111.33"],
            # Plate held by Anh at Acme.
            [LOTUS, "Lý Thị Quỳnh", "51A-123.45"],
        ),
    )
    checked = run(db, content)
    listing = sheet(checked, "Tháng 11")
    assert (listing.kind, listing.label, listing.detail) == (
        "parking-list",
        "Monthly parking list",
        "Month 11/2026",
    )
    assert listing.counts == {"new": 2, "error": 1}
    assert "another sheet adds shows as New here" in listing.warnings[0]
    assert rows(checked, "Tháng 11")[4].key == "Công ty TNHH Sen Vàng · Ly Van Tam · 59-F5 111.22"

    before = count(db, Member)
    loaded = run(db, content, dry_run=False)
    listing = sheet(loaded, "Tháng 11")
    assert listing.warnings == []
    assert (listing.counts, listing.loaded) == ({"new": 2, "error": 1}, 2)
    # One new member (from the Members sheet) holds both vehicles: no "Ly Van Tam" twin.
    assert count(db, Member) == before + 1
    owners = {
        directory.find_vehicle_by_plate(db, BEBEE, plate).member.email
        for plate in ("59F511122", "59F511133")
    }
    assert owners == {"tam@sen.example"}


def test_a_monthly_list_on_a_single_kind_tab_is_refused(db: Session) -> None:
    content = book(monthly([ACME, "Nguyễn Văn Anh", "51A-123.45"]))
    report = run(db, content, kind="vehicles")
    assert report.errors == [
        "This is the monthly parking list. Import it on the Monthly parking list tab."
    ]


def test_two_monthly_lists_load_neither(db: Session) -> None:
    first = monthly([ACME, "Nguyễn Văn Anh", "51A-123.45"])
    content = book(first, ("Tháng 12", first[1]))
    report = run(db, content)
    assert {s.name: s.status for s in report.sheets} == {"Tháng 11": "error", "Tháng 12": "error"}


def test_two_sheets_of_one_kind_load_neither(db: Session) -> None:
    content = book(
        ("Members", [MEMBER_HEADER, [ACME, "Lý Văn Tâm"]]),
        ("Thành viên", [MEMBER_HEADER, [ACME, "Lý Thị Mến"]]),
    )
    report = run(db, content, dry_run=False)
    assert {s.status for s in report.sheets} == {"error"}
    assert "Two sheets hold Members" in report.sheets[0].errors[0]
    assert count(db, Member) == 11


def test_one_kind_reads_that_sheet_or_the_only_sheet(db: Session) -> None:
    old_template = book(
        ("Members", [["BeBee member list"], ["Company", "Full name", "Email", "Phone", "Role"]]),
        ("Notes", [["How to fill in"]]),
    )
    report = run(db, old_template, kind="members")
    assert [s.name for s in report.sheets] == ["Members"]

    only = book(("Danh sách", [MEMBER_HEADER, [ACME, "Lý Văn Tâm"]]))
    assert rows(run(db, only, kind="members"), "Danh sách")[2].status == "new"

    report = run(db, book(("A", [MEMBER_HEADER]), ("B", [MEMBER_HEADER])), kind="vehicles")
    assert report.errors == [
        "No Vehicles sheet was found. Name the sheet Vehicles, or send a file with only that sheet."
    ]


def test_file_and_sheet_problems(db: Session) -> None:
    assert run(db, b"not a workbook").errors == [
        "The file cannot be read. Send an Excel file (.xlsx)."
    ]
    report = run(db, book(("Members", [["Company", "Email", "Shoe size"], [ACME, "a@b.example"]])))
    assert sheet(report, "Members").errors == ["Missing columns: Full name."]

    many = book(("Members", [MEMBER_HEADER, *([ACME, f"Người {i}"] for i in range(2001))]))
    assert sheet(run(db, many), "Members").errors == [
        "The sheet has more than 2,000 rows. Split it into smaller files."
    ]

    extra = book(("Members", [[*MEMBER_HEADER, "Shoe size"], [ACME, "Lý Văn Tâm"]]))
    assert sheet(run(db, extra), "Members").warnings == ["Columns not used: Shoe size."]


# Companies


def test_new_company_with_its_notice_emails(db: Session) -> None:
    row = [
        "Công ty TNHH Sen Vàng",
        "0311112222",
        "Tầng 3, 12 Nguyễn Huệ",
        "028 3822 1111",
        "Tầng 3",
        "English",
        2,
        "5",
        "ketoan@senvang.example; giamdoc@senvang.example",
    ]
    content = book(("Companies", [COMPANY_HEADER, row]))
    assert rows(run(db, content), "Companies")[2].status == "new"

    report = run(db, content, dry_run=False)
    assert rows(report, "Companies")[2].loaded
    saved = company(db, "Công ty TNHH Sen Vàng")
    assert (saved.tax_code, saved.language, saved.car_space_limit, saved.scooter_space_limit) == (
        "0311112222",
        "en",
        2,
        5,
    )
    assert sorted(directory.get_notice_recipients(db, BEBEE, saved.id)) == [
        "giamdoc@senvang.example",
        "ketoan@senvang.example",
    ]
    again = run(db, content, dry_run=False)
    assert rows(again, "Companies")[2].status == "matched"
    assert count(db, Company) == 4


def test_saved_company_gets_blank_fields_only(db: Session) -> None:
    acme = company(db, ACME)
    acme.phone, acme.tax_code = None, None
    db.commit()
    row = [
        "công ty tnhh  acme",  # case and spaces do not matter
        "0312345679",
        "Somewhere else",
        "028 1111 2222",
        None,
        "en",
        9,
        None,
        "ketoan@acme.example, new@acme.example",
    ]
    report = run(db, book(("Companies", [COMPANY_HEADER, row])), dry_run=False)
    result = rows(report, "Companies")[2]
    assert result.status == "filled" and result.loaded
    assert result.warnings == [
        "Not changed: the saved billing address is Tầng 5, 12 Nguyễn Huệ, Quận 1, TP. Hồ Chí Minh.",
        "Not changed: the saved notice language is Vietnamese (default). Change it on the company.",
        "Not changed: the saved car space limit is 3. Change it on the company.",
    ]
    db.expire_all()
    acme = company(db, ACME)
    assert (acme.phone, acme.tax_code, acme.language, acme.car_space_limit) == (
        "028 1111 2222",
        "0312345679",
        None,
        3,
    )
    assert "new@acme.example" in directory.get_notice_recipients(db, BEBEE, acme.id)


def test_company_row_errors(db: Session) -> None:
    lotus = company(db, LOTUS)
    lotus.deactivated_at, lotus.deactivated_reason = func.now(), "Moved out"
    db.commit()
    content = book(
        (
            "Companies",
            [
                COMPANY_HEADER,
                ["Alpha", "123"],
                ["Beta", "0311112222"],
                ["Gamma", "0311112222"],
                ["Delta", "0398765432"],  # Lotus's
                ["Epsilon", 311113333],  # a number cell
                ["Zeta", None, None, None, None, "fr", -1, "many", "not-an-email"],
                [LOTUS],
                ["Alpha"],
            ],
        )
    )
    result = rows(run(db, content), "Companies")
    assert result[2].errors == [
        "Same company as row 9.",
        "The tax code must be 10 digits, or 10 digits, a dash and 3 digits for a branch "
        "(for example 0312345678-001).",
    ]
    assert result[3].errors == ["Same tax code as row 4."]
    assert result[4].errors == ["Same tax code as row 3."]
    assert result[5].errors == ["This tax code already belongs to Công ty CP Lotus (deactivated)."]
    assert result[6].errors[0].startswith("Tax code is a number in Excel")
    assert result[7].errors == [
        "Notice language 'fr' is not known. Use vi or en.",
        "Car space limit '-1' must be a whole number from 0 to 10,000.",
        "Scooter space limit 'many' must be a whole number from 0 to 10,000.",
        "Notice email 'not-an-email' is not a valid email address.",
    ]
    assert result[8].errors == ["The company is deactivated. Reactivate it first."]
    assert result[9].errors == ["Same company as row 2."]


# Members


def test_members_load_with_their_new_company(db: Session) -> None:
    content = book(
        ("Companies", [COMPANY_HEADER, ["Công ty TNHH Sen Vàng"], ["Bad", "123"]]),
        (
            "Members",
            [
                MEMBER_HEADER,
                ["Công ty TNHH Sen Vàng", "Lý Văn Tâm", "Tam@SenVang.example", None, "Admin"],
                ["Công ty TNHH Sen Vàng", "Lý Thị Mến", None, None, None, "Kế toán", "en"],
                ["Bad", "Trần Văn Tư"],
                ["Công ty Mới", "Phan Văn Năm"],
            ],
        ),
    )
    report = run(db, content, dry_run=False)
    members = rows(report, "Members")
    assert [members[n].status for n in (2, 3, 4, 5)] == ["new", "new", "skipped", "new"]
    assert members[4].errors == ["Skipped: the company's row 3 has an error."]
    assert members[5].warnings == ["New company: Công ty Mới will be added."]
    tam = db.scalar(
        select(Member).where(Member.tenant_id == BEBEE, Member.email == "tam@senvang.example")
    )
    assert tam.role == "administrator"
    men = db.scalar(
        select(Member).where(Member.tenant_id == BEBEE, Member.full_name == "Lý Thị Mến")
    )
    assert (men.email, men.job_title, men.language) == (None, "Kế toán", "en")
    assert company(db, "Công ty Mới") is not None
    assert company(db, "Bad") is None


def test_members_match_by_email_then_by_name(db: Session) -> None:
    binh = db.scalar(
        select(Member).where(Member.tenant_id == BEBEE, Member.email == "binh@acme.example")
    )
    binh.email = None
    db.commit()
    content = book(
        (
            "Members",
            [
                MEMBER_HEADER,
                [ACME, "Nguyen Van Anh", "ANH@acme.example", "0901 000 111", "member"],
                [ACME, "tran thi binh", "binh.tran@acme.example"],
                [ACME, "Võ Thị Em"],
                [ACME, "Võ Thị Em"],
                [ORCHID, "Đỗ Hải Nam"],  # deactivated
                [LOTUS, "Lê Minh Chi", "giang@acme.example"],
                [LOTUS, "Hoa Bui", "chi@lotus.example"],
            ],
        )
    )
    report = run(db, content, dry_run=False)
    r = rows(report, "Members")
    assert (r[2].status, r[2].warnings) == (
        "filled",
        ["Not changed: the saved role is administrator. Change it by hand if needed."],
    )
    assert r[3].status == "filled"
    assert r[4].status == "matched"
    assert r[5].errors == ["Same member as row 4."]
    assert r[6].errors == ["Đỗ Hải Nam is deactivated in this company. Reactivate them first."]
    assert r[7].errors == ["This email already belongs to Đặng Hoàng Giang (Công ty TNHH Acme)."]
    assert r[8].warnings == ["Not changed: the saved name is Lê Minh Chi."]
    db.expire_all()
    assert (
        db.scalar(
            select(Member.phone).where(
                Member.tenant_id == BEBEE, Member.email == "anh@acme.example"
            )
        )
        == "0901 000 111"
    )
    assert (
        db.scalar(
            select(Member.id).where(
                Member.tenant_id == BEBEE, Member.email == "binh.tran@acme.example"
            )
        )
        == binh.id
    )


def test_a_namesake_with_another_email_is_another_person(db: Session) -> None:
    """Decided 2026-12-04: a member is who their email says. Lotus's Lê Minh Chi has
    chi@lotus.example, so a Lê Minh Chi with another email is a new member."""
    before = count(db, Member)
    content = book(
        (
            "Members",
            [
                MEMBER_HEADER,
                [LOTUS, "Lê Minh Chi", "chi.le@other.example"],
                [ORCHID, "Do Hai Nam", "nam.do@new.example"],  # namesake is deactivated
            ],
        ),
        (
            "Vehicles",
            [
                VEHICLE_HEADER,
                [LOTUS, "Lê Minh Chi", None, "59-F8 101.01", "scooter"],
                [LOTUS, "Lê Minh Chi", "chi.le@other.example", "59-F8 202.02", "scooter"],
            ],
        ),
    )
    report = run(db, content, dry_run=False)
    members, vehicles = rows(report, "Members"), rows(report, "Vehicles")
    assert (members[2].status, members[2].errors) == ("new", [])
    assert members[2].warnings == [
        "New member with the same name as Lê Minh Chi (chi@lotus.example), as the email is "
        "different. Vehicle rows for this name then need the owner email."
    ]
    assert members[3].status == "new"
    assert members[3].warnings == [
        "New member: a deactivated member of the company is also named Do Hai Nam. "
        "If this is them, reactivate them instead."
    ]
    assert vehicles[2].errors == [
        "The company has 2 members named Lê Minh Chi. Add the owner email."
    ]
    assert (vehicles[3].status, vehicles[3].loaded) == ("new", True)
    assert count(db, Member) == before + 2
    owner = directory.find_vehicle_by_plate(db, BEBEE, "59F820202").member
    assert owner.email == "chi.le@other.example"


def test_member_email_rules(db: Session) -> None:
    anh = db.scalar(
        select(Member).where(Member.tenant_id == BEBEE, Member.email == "anh@acme.example")
    )
    directory.add_identity(
        db,
        BEBEE,
        anh.id,
        MemberIdentityCreate(channel="email", external_id="anh.personal@gmail.example"),
        "staff",
    )
    content = book(
        (
            "Members",
            [
                MEMBER_HEADER,
                [ACME, "Lý Văn Tâm", "anh.personal@gmail.example"],
                [ACME, "Lý Văn Sáu", "same@acme.example"],
                [ACME, "Lý Văn Bảy", "same@acme.example"],
                [ACME, "Lý Văn Tám", "not an email"],
                [ACME, "Lý Văn Chín", None, 901234567],
                [ACME, "Lý Văn Mười", None, None, "boss"],
            ],
        )
    )
    r = rows(run(db, content), "Members")
    assert r[2].errors == [
        "This email is another address of Nguyễn Văn Anh (Công ty TNHH Acme). Use their own "
        "email, or remove that link first."
    ]
    assert r[3].errors == ["Same email as row 4."] and r[4].errors == ["Same email as row 3."]
    assert r[5].errors == ["Email 'not an email' is not a valid email address."]
    assert r[6].errors[0].startswith("Phone is a number in Excel")
    assert r[7].errors == ["Role 'boss' is not known. Use administrator or member."]


# Vehicles


def test_vehicles_with_owners_on_the_members_sheet(db: Session) -> None:
    content = book(
        (
            "Members",
            [
                MEMBER_HEADER,
                [ACME, "Lý Văn Tâm", "tam@acme.example"],
                [ACME, "Lý Văn Sáu", "bad email"],
            ],
        ),
        (
            "Vehicles",
            [
                VEHICLE_HEADER,
                [ACME, "Ly Van Tam", None, "51H-111.22", "Car", "Mazda 3"],
                [ACME, "Someone", "tam@acme.example", "59-X1 222.33", "xe máy"],
                [ACME, "Lý Văn Sáu", None, "51H-333.44", "car"],
                [ACME, "Nguyễn Văn Anh", None, "29MĐ1-123.45", "scooter", None, "yes"],
                [ACME, "Nguyễn Văn Anh", None, "29MĐ1-678.90", "scooter"],
                [ACME, "Nobody", None, "51H-555.66", "car"],
            ],
        ),
    )
    report = run(db, content, dry_run=False)
    v = rows(report, "Vehicles")
    assert [v[n].status for n in range(2, 8)] == ["new", "new", "skipped", "new", "error", "error"]
    assert v[4].errors == ["Skipped: the owner's row 3 has an error."]
    assert v[5].warnings == [
        "The plate is not in the Vietnamese format; it is saved as unverified."
    ]
    assert v[6].errors[0].startswith("The plate is not in the Vietnamese format")
    assert v[7].errors == [
        "The owner Nobody is not a member of Công ty TNHH Acme. Add them on the Members sheet."
    ]
    tam = db.scalar(
        select(Member).where(Member.tenant_id == BEBEE, Member.email == "tam@acme.example")
    )
    plates = db.execute(
        select(Vehicle.plate, Vehicle.vehicle_type, Vehicle.plate_verified).where(
            Vehicle.member_id == tam.id
        )
    ).all()
    assert sorted(plates) == [("51H11122", "car", True), ("59X122233", "scooter", True)]
    unverified = db.scalar(
        select(Vehicle).where(Vehicle.tenant_id == BEBEE, Vehicle.plate == "29MĐ112345")
    )
    assert unverified.plate_verified is False and unverified.plate_raw == "29MĐ1-123.45"


def test_vehicle_plate_rules(db: Session) -> None:
    content = book(
        (
            "Vehicles",
            [
                VEHICLE_HEADER,
                [ACME, "Nguyễn Văn Anh", None, "51A-123.45", "car", "Toyota Camry"],  # his
                [ACME, "Trần Thị Bình", None, "51F 24680", "car"],  # Chi's, at Lotus
                [ACME, "Nguyễn Văn Anh", None, "51G-678.90", "car"],  # Binh's
                [LOTUS, "Hồ Gia Khánh", None, "59-D3 111.22", "scooter"],  # deactivated
                [ACME, "Võ Thị Em", None, "51A-999.01", "scooter"],  # hers, but a car
                [ACME, "Võ Thị Em", None, "51K-000.11", "car"],
                [ACME, "Ngô Thùy Linh", None, "51k00011", "car"],
                [ACME, "Võ Thị Em", None, "30A-123.45", "car"],  # the other tenant's plate
            ],
        )
    )
    v = rows(run(db, content), "Vehicles")
    assert v[2].status == "matched"
    assert v[2].warnings == ["Not changed: the saved brand and model is Toyota Vios."]
    assert v[3].errors == ["This plate belongs to Lê Minh Chi (Công ty CP Lotus)."]
    assert v[4].errors == ["This plate belongs to Trần Thị Bình (Công ty TNHH Acme)."]
    assert v[5].errors == ["A deactivated vehicle has this plate. Reactivate it on Vehicles."]
    assert v[6].errors == ["This plate is saved as a car. Change it on Vehicles if that is wrong."]
    assert v[7].errors == ["Same plate as row 8."] and v[8].errors == ["Same plate as row 7."]
    assert v[9].status == "new"


# Loading


def test_a_second_run_changes_nothing(db: Session) -> None:
    content = book(
        ("Companies", [COMPANY_HEADER, ["Công ty TNHH Sen Vàng", "0311112222"]]),
        (
            "Members",
            [MEMBER_HEADER, ["Công ty TNHH Sen Vàng", "Lý Văn Tâm", "tam@senvang.example"]],
        ),
        (
            "Vehicles",
            [VEHICLE_HEADER, ["Công ty TNHH Sen Vàng", "Lý Văn Tâm", None, "51H-111.22", "car"]],
        ),
    )
    first = run(db, content, dry_run=False)
    assert [s.loaded for s in first.sheets] == [1, 1, 1]
    counts = (count(db, Company), count(db, Member), count(db, Vehicle))
    second = run(db, content, dry_run=False)
    assert {r.status for s in second.sheets for r in s.rows} == {"matched"}
    assert (count(db, Company), count(db, Member), count(db, Vehicle)) == counts


def test_a_clash_found_while_saving_drops_only_that_row(db: Session, monkeypatch) -> None:
    """The check misses an email another company's member has (as if they were added since);
    the database refuses it, and only that row is undone."""
    monkeypatch.setattr(workbook._Checker, "_members_by_email", lambda self, emails: {})
    content = book(
        (
            "Members",
            [
                MEMBER_HEADER,
                [ACME, "Lý Văn Tâm", "tam@acme.example"],
                [ACME, "Lý Văn Sáu", "chi@lotus.example"],
                [ACME, "Lý Văn Bảy", "bay@acme.example"],
            ],
        )
    )
    r = rows(run(db, content, dry_run=False), "Members")
    assert (r[2].loaded, r[3].loaded, r[4].loaded) == (True, False, True)
    assert r[3].status == "error"
    assert r[3].errors == ["This email already belongs to another member."]
    emails = set(db.scalars(select(Member.email).where(Member.company_id == company(db, ACME).id)))
    assert {"tam@acme.example", "bay@acme.example"} <= emails


def test_new_emails_are_handed_to_sender_matching_after_the_commit(db: Session) -> None:
    seen: list[str] = []
    stop = directory.on_sender_known(
        lambda bind, tenant, channel, address, actor: seen.append(address)
    )
    try:
        content = book(
            (
                "Members",
                [
                    MEMBER_HEADER,
                    [ACME, "Lý Văn Tâm", "tam@acme.example"],
                    [ACME, "Lý Văn Sáu", "anh@acme.example"],  # a match, nothing new
                ],
            )
        )
        run(db, content)
        assert seen == []
        run(db, content, dry_run=False)
        assert seen == ["tam@acme.example"]
    finally:
        stop()


def test_other_tenants_data_is_never_matched(db: Session) -> None:
    """The other tenant's seed has the same companies, members and emails as BeBee's."""
    orchid = company(db, ORCHID)
    orchid.name = "Orchid (renamed)"
    db.commit()
    content = book(
        ("Companies", [COMPANY_HEADER, [ORCHID]]),
        ("Members", [MEMBER_HEADER, [ORCHID, "Hoàng Thanh Mai", "mai@orchid.example"]]),
    )
    report = run(db, content)
    assert rows(report, "Companies")[2].status == "new"
    # BeBee's Mai (in the renamed company) has this email, not the other tenant's Mai.
    assert rows(report, "Members")[2].errors == [
        "This email already belongs to Hoàng Thanh Mai (Orchid (renamed))."
    ]


def test_a_full_sheet_loads_in_time(db: Session) -> None:
    """2,000 members (the row limit) in one company: checked and loaded within a minute,
    well inside the 240 s request timeout of the hosting."""
    members = [[ACME, f"Người Thứ {i}", f"nguoi{i}@acme.example"] for i in range(2000)]
    content = book(("Members", [MEMBER_HEADER, *members]))
    started = time.monotonic()
    report = run(db, content, dry_run=False)
    elapsed = time.monotonic() - started
    assert sheet(report, "Members").loaded == 2000
    assert elapsed < 60, f"took {elapsed:.0f} s"


def test_a_duplicate_member_row_does_not_block_their_vehicle(db: Session) -> None:
    content = book(
        ("Companies", [COMPANY_HEADER, ["Công ty Lỗi", "123"]]),
        ("Members", [MEMBER_HEADER, [ACME, "Lý Văn Tâm"], [ACME, "Lý Văn Tâm"]]),
        (
            "Vehicles",
            [
                VEHICLE_HEADER,
                [ACME, "Lý Văn Tâm", None, "51H-111.22", "car"],
                ["Công ty Lỗi", "Ai Đó", None, "51H-333.44", "car"],
            ],
        ),
    )
    report = run(db, content, dry_run=False)
    assert rows(report, "Members")[3].errors == ["Same member as row 2."]
    vehicles = rows(report, "Vehicles")
    assert vehicles[2].loaded
    assert vehicles[3].errors == ["Skipped: the company's row 2 has an error."]
