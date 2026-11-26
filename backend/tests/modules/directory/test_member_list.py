"""Import of the member list with emails (#60), against the Directory seed on PostgreSQL.

Each test builds a small workbook with the template's columns. All names are fictional;
Acme, Lotus and Orchid are the seed's companies, and seed members' emails are
`<key>@<company>.example`.
"""

from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from deeco.core.tenancy import set_tenant
from deeco.modules.directory import service
from deeco.modules.directory.member_list import _folded, import_member_list
from deeco.modules.directory.models import Company, Member
from deeco.modules.directory.schemas import MemberCreate
from deeco.modules.parking import seed as parking_seed

BEBEE = parking_seed.BEBEE_TENANT_ID
HEADER = ["Company", "Full name", "Email", "Phone", "Role"]
ACME, LOTUS, ORCHID = "Công ty TNHH Acme", "Công ty CP Lotus", "Công ty TNHH Orchid"


def workbook(*rows, header=HEADER) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "Members"
    ws.append(["BeBee member list"])
    ws.append(header)
    for row in rows:
        ws.append(list(row))
    buffer = BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


@pytest.fixture
def db(session: Session) -> Session:
    parking_seed.seed(session)
    set_tenant(session, BEBEE)
    return session


def run(db: Session, content: bytes, dry_run: bool = True):
    return import_member_list(db, BEBEE, content, dry_run=dry_run, actor="staff")


def member_by_email(db: Session, email: str) -> Member | None:
    return db.scalar(select(Member).where(Member.tenant_id == BEBEE, Member.email == email))


def count(db: Session, model) -> int:
    return db.scalar(select(func.count()).select_from(model).where(model.tenant_id == BEBEE))


def no_email_member(db: Session, company_key: str, full_name: str) -> Member:
    """A member as the parking list import (#26) leaves them: no email."""
    company_id = parking_seed.seed_id(BEBEE, f"company:{company_key}")
    data = MemberCreate(company_id=company_id, full_name=full_name)
    member = service._add_member(db, BEBEE, data, "system")
    db.commit()
    return member


# Reading


def test_folding_ignores_case_accents_and_spaces() -> None:
    assert _folded("  Nguyễn  Văn ANH ") == "nguyen van anh"
    assert _folded("Đặng Hoàng Giang") == "dang hoang giang"


def test_file_problems_stop_everything(db: Session) -> None:
    assert run(db, b"not a workbook").errors == [
        "The file cannot be read. Send an Excel file (.xlsx)."
    ]
    assert run(db, workbook(header=["Tên", "Ghi chú"])).errors == [
        "No header row was found. Use the member list template."
    ]
    missing = run(db, workbook(header=["Full name", "Email"]))
    assert missing.errors == ["Missing columns: Company."]


def test_vietnamese_headers_are_accepted(db: Session) -> None:
    header = ["Tên công ty", "Họ và tên", "E-mail", "Số điện thoại", "Vai trò"]
    report = run(
        db, workbook((ACME, "Lý Văn Tâm", "tam@acme.example", None, "Quản trị"), header=header)
    )
    assert report.errors == []
    (row,) = report.rows
    assert (row.company, row.full_name, row.role, row.member_action) == (
        ACME,
        "Lý Văn Tâm",
        "administrator",
        "new",
    )


def test_three_bad_rows_are_listed_and_the_valid_rows_load(db: Session) -> None:
    """The scenario of #60: valid rows load and the errors are listed."""
    content = workbook(
        (ACME, "Lý Văn Tâm", "Tam@Acme.example", "0901 234 567", None),
        (None, "Không Công Ty", "nocompany@x.example", None, None),
        (LOTUS, "Sai Email", "not-an-email", None, None),
        (LOTUS, "Trùng Email", "tam@acme.example", None, None),
        ("Công ty Mới", "Mạc Thu Hà", "ha@moi.example", None, "member"),
        (None, None, None, None, None),  # blank rows are skipped
    )
    report = run(db, content, dry_run=False)
    errors = {r.row: r.errors for r in report.rows if r.errors}
    assert errors == {
        4: ["Company name is missing."],
        5: ["'not-an-email' is not a valid email address."],
        6: ["Same email as row 3."],
    }
    loaded = [(r.row, r.company_action, r.member_action) for r in report.rows if r.loaded]
    assert loaded == [(3, "existing", "new"), (7, "new", "new")]

    tam = member_by_email(db, "tam@acme.example")
    assert (tam.full_name, tam.phone, tam.role) == ("Lý Văn Tâm", "0901 234 567", "member")
    assert service.find_company_by_name(db, BEBEE, "Công ty Mới") is not None


def test_a_dry_run_saves_nothing(db: Session) -> None:
    before = (count(db, Company), count(db, Member))
    report = run(db, workbook(("Công ty Mới", "Mạc Thu Hà", "ha@moi.example", None, None)))
    assert report.dry_run and not report.rows[0].loaded
    assert report.rows[0].member_action == "new"
    assert (count(db, Company), count(db, Member)) == before


def test_role_must_be_known(db: Session) -> None:
    (row,) = run(db, workbook((ACME, "Lý Văn Tâm", "tam@acme.example", None, "boss"))).rows
    assert row.errors == ["Role 'boss' is not known. Use administrator or member."]


# Matching


def test_a_member_without_email_is_filled_in_by_company_and_name(db: Session) -> None:
    saved = no_email_member(db, "acme", "Lý Văn Tâm")
    content = workbook((" công ty tnhh acme", "ly van  TAM", "tam@acme.example", "0901", None))
    report = run(db, content, dry_run=False)
    (row,) = report.rows
    assert (row.member_action, row.loaded, row.errors) == ("fill_email", True, [])
    db.refresh(saved)
    assert (saved.email, saved.phone, saved.full_name) == ("tam@acme.example", "0901", "Lý Văn Tâm")


def test_a_second_run_changes_nothing(db: Session) -> None:
    no_email_member(db, "acme", "Lý Văn Tâm")
    content = workbook((ACME, "Lý Văn Tâm", "tam@acme.example", None, None))
    run(db, content, dry_run=False)
    members = count(db, Member)
    (row,) = run(db, content, dry_run=False).rows
    assert (row.member_action, row.errors) == ("existing", [])
    assert count(db, Member) == members


def test_matching_by_email_never_moves_or_renames(db: Session) -> None:
    report = run(
        db,
        workbook(
            (ACME, "Nguyen Van Anh B", "anh@acme.example", None, "administrator"),
            (LOTUS, "Trần Thị Bình", "binh@acme.example", None, None),
        ),
        dry_run=False,
    )
    renamed, moved = report.rows
    assert renamed.member_action == "existing"
    assert renamed.warnings == ["The saved name is Nguyễn Văn Anh. It was not changed."]
    assert moved.errors == ["This email already belongs to Trần Thị Bình (Công ty TNHH Acme)."]
    anh = member_by_email(db, "anh@acme.example")
    assert anh.full_name == "Nguyễn Văn Anh"


def test_a_same_name_member_with_another_email_is_an_error(db: Session) -> None:
    (row,) = run(db, workbook((ACME, "Nguyễn Văn Anh", "anh.other@acme.example", None, None))).rows
    assert row.errors == [
        "Nguyễn Văn Anh already has the email anh@acme.example. "
        "If this is another person, add them by hand."
    ]


def test_two_same_name_members_is_an_error(db: Session) -> None:
    no_email_member(db, "lotus", "Phan Văn Tú")
    no_email_member(db, "lotus", "Phan Van Tu")
    (row,) = run(db, workbook((LOTUS, "Phan Văn Tú", "tu@lotus.example", None, None))).rows
    assert row.errors == ["The company has 2 members named Phan Văn Tú. Add the email by hand."]


def test_two_rows_cannot_fill_the_same_member(db: Session) -> None:
    no_email_member(db, "lotus", "Phan Văn Tú")
    report = run(
        db,
        workbook(
            (LOTUS, "Phan Văn Tú", "tu@lotus.example", None, None),
            (LOTUS, "phan van tu", "tu2@lotus.example", None, None),
        ),
    )
    assert [r.errors for r in report.rows] == [[], ["Same member as row 3."]]


def test_deactivated_company_or_member_is_an_error(db: Session) -> None:
    report = run(
        db,
        workbook(
            (ORCHID, "Đỗ Hải Nam", "nam@orchid.example", None, None),
        ),
    )
    (row,) = report.rows
    assert row.errors == [
        "This email belongs to Đỗ Hải Nam, whose member record or company is deactivated. "
        "Reactivate it first."
    ]


# API


def test_the_import_endpoint(client: TestClient) -> None:
    with Session(client.app.state.engine) as session:
        parking_seed.seed(session)
    content = workbook((ACME, "Lý Văn Tâm", "tam@acme.example", None, None))
    response = client.post(
        "/api/v1/directory/import/member-list",
        files={"file": ("members.xlsx", content)},
        headers={"X-Tenant-Id": str(BEBEE)},
    )
    assert response.status_code == 200
    body = response.json()
    assert (body["dry_run"], body["rows"][0]["member_action"]) == (True, "new")
