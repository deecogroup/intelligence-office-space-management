"""Import the member list: the first load of members with their emails (#60, US-19).

The monthly parking list (#26) has no email column, so the members it creates cannot be
matched as senders. This list fills that in. It is our own template, one sheet with the
columns Company, Full name, Email, Phone and Role, found by their header text.

Each row is matched to a saved member:

1. by email, ignoring case: the member is already there, and only a blank phone is filled;
2. otherwise by company and full name, ignoring case, accents and extra spaces, among the
   company's active members: a member without an email gets this one (`fill_email`);
3. otherwise a new member, and a new company when no company has that name.

A row with an error is skipped and the other rows still load, each in its own transaction.
Running the same file again changes nothing: every row then matches by email.
"""

import unicodedata
import uuid
from io import BytesIO
from zipfile import BadZipFile

from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException
from pydantic import EmailStr, TypeAdapter, ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from deeco.core.exceptions import BusinessRuleError, ConflictError, NotFoundError
from deeco.modules.directory import service
from deeco.modules.directory.models import Member
from deeco.modules.directory.parking_list import MAX_BYTES, MAX_ROWS, MAX_TEXT, _norm, _text
from deeco.modules.directory.schemas import (
    CompanyCreate,
    MemberCreate,
    MemberImportReport,
    MemberImportRow,
)

# Header text (lower-case, single spaces) to field. The Vietnamese names are accepted too, in
# case BeBee renames the columns.
_HEADERS = {
    "company": "company",
    "company name": "company",
    "tên cty": "company",
    "tên công ty": "company",
    "full name": "full_name",
    "name": "full_name",
    "họ tên": "full_name",
    "họ và tên": "full_name",
    "email": "email",
    "e-mail": "email",
    "phone": "phone",
    "điện thoại": "phone",
    "số điện thoại": "phone",
    "role": "role",
    "vai trò": "role",
}
_REQUIRED = ("company", "full_name", "email")
_COLUMN_NAMES = {"company": "Company", "full_name": "Full name", "email": "Email"}
_ROLES = {
    "administrator": "administrator",
    "admin": "administrator",
    "quản trị": "administrator",
    "member": "member",
    "thành viên": "member",
}
_EMAIL = TypeAdapter(EmailStr)


def import_member_list(
    session: Session, tenant_id: uuid.UUID, content: bytes, *, dry_run: bool, actor: str
) -> MemberImportReport:
    """Read and check the list; unless `dry_run`, load every row without an error."""
    report = _read(content)
    report.dry_run = dry_run
    if report.errors:
        return report
    _check_directory(session, tenant_id, report)
    if not dry_run:
        for row in report.rows:
            _load_row(session, tenant_id, row, actor)
    return report


# Reading the sheet


def _read(content: bytes) -> MemberImportReport:
    report = MemberImportReport(sheet=None, dry_run=True)
    if len(content) > MAX_BYTES:
        report.errors.append("The file is larger than 5 MB.")
        return report
    try:
        workbook = load_workbook(BytesIO(content), read_only=True, data_only=True)
    except (BadZipFile, InvalidFileException, KeyError, OSError):
        report.errors.append("The file cannot be read. Send an Excel file (.xlsx).")
        return report
    sheet = workbook.worksheets[0]
    report.sheet = sheet.title
    rows = [list(r) for r in sheet.iter_rows(max_row=MAX_ROWS, values_only=True)]
    workbook.close()

    header, columns = _find_header(rows)
    if header is None:
        report.errors.append("No header row was found. Use the member list template.")
        return report
    missing = [name for name in _REQUIRED if name not in columns]
    if missing:
        report.errors.append(f"Missing columns: {', '.join(_COLUMN_NAMES[n] for n in missing)}.")
        return report

    emails: dict[str, int] = {}
    for index in range(header + 1, len(rows)):
        row = _read_row(rows[index], index + 1, columns)
        if row is None:
            continue
        if row.email:
            if row.email in emails:
                row.errors.append(f"Same email as row {emails[row.email]}.")
            else:
                emails[row.email] = row.row
        report.rows.append(row)
    return report


def _find_header(rows: list[list]) -> tuple[int | None, dict[str, int]]:
    for index, cells in enumerate(rows[:30]):
        columns: dict[str, int] = {}
        for col, value in enumerate(cells):
            name = _HEADERS.get(_norm(value))
            if name and name not in columns:
                columns[name] = col
        if "email" in columns and ("company" in columns or "full_name" in columns):
            return index, columns
    return None, {}


def _read_row(cells: list, number: int, columns: dict[str, int]) -> MemberImportRow | None:
    def cell(name: str) -> str | None:
        col = columns.get(name)
        return _text(cells[col]) if col is not None and col < len(cells) else None

    values = {name: cell(name) for name in _HEADERS.values()}
    if not any(values.values()):
        return None
    row = MemberImportRow(
        row=number,
        company=values["company"],
        full_name=values["full_name"],
        email=None,
        phone=values["phone"],
        role=None,
    )
    if not row.company:
        row.errors.append("Company name is missing.")
    if not row.full_name:
        row.errors.append("Full name is missing.")
    for name, label in (("company", "Company name"), ("full_name", "Full name")):
        if (getattr(row, name) or "") and len(getattr(row, name)) > MAX_TEXT:
            row.errors.append(f"{label} is longer than {MAX_TEXT} characters.")
    if row.phone and len(row.phone) > MAX_TEXT:
        row.errors.append(f"Phone is longer than {MAX_TEXT} characters.")

    email = values["email"]
    if not email:
        row.errors.append("Email is missing.")
    else:
        try:
            row.email = str(_EMAIL.validate_python(email)).lower()
        except ValidationError:
            row.email = email
            row.errors.append(f"'{email}' is not a valid email address.")

    role = values["role"]
    if role is None:
        row.role = "member"
    elif _norm(role) in _ROLES:
        row.role = _ROLES[_norm(role)]
    else:
        row.errors.append(f"Role '{role}' is not known. Use administrator or member.")
    return row


# Checking against the directory


def _check_directory(session: Session, tenant_id: uuid.UUID, report: MemberImportReport) -> None:
    # Saved members with no email that an earlier row of this file already claimed.
    claimed: dict[uuid.UUID, int] = {}
    for row in report.rows:
        if row.errors:
            continue
        _check_row(session, tenant_id, row, claimed)
        if row.errors:
            row.company_action = row.member_action = None


def _check_row(
    session: Session, tenant_id: uuid.UUID, row: MemberImportRow, claimed: dict[uuid.UUID, int]
) -> None:
    company = service.find_company_by_name(session, tenant_id, row.company)
    if company and company.deactivated_at is not None:
        row.errors.append("The company is deactivated. Reactivate it first.")
        return
    row.company_action = "existing" if company else "new"

    saved = service.find_member_by_email(session, tenant_id, row.email)
    if saved is None:
        # find_member_by_email leaves out deactivated members; the email is still theirs.
        holder = session.scalar(
            select(Member).where(Member.tenant_id == tenant_id, Member.email == row.email)
        )
        if holder is not None:
            row.errors.append(
                f"This email belongs to {holder.full_name}, whose member record or company "
                "is deactivated. Reactivate it first."
            )
            return
    if saved is not None:
        if company is None or saved.company_id != company.id:
            row.errors.append(
                f"This email already belongs to {saved.full_name} ({saved.company.name})."
            )
            return
        row.member_action = "existing"
        if _folded(saved.full_name) != _folded(row.full_name):
            row.warnings.append(f"The saved name is {saved.full_name}. It was not changed.")
        if saved.role != row.role:
            row.warnings.append(f"The saved role is {saved.role}. Change it by hand if needed.")
        return

    if company is None:
        row.member_action = "new"
        return
    matches = _same_name(session, tenant_id, company.id, row.full_name)
    if len(matches) > 1:
        row.errors.append(
            f"The company has {len(matches)} members named {row.full_name}. Add the email by hand."
        )
        return
    if not matches:
        row.member_action = "new"
        return
    member = matches[0]
    if member.email is not None:
        row.errors.append(
            f"{member.full_name} already has the email {member.email}. "
            "If this is another person, add them by hand."
        )
        return
    if member.id in claimed:
        row.errors.append(f"Same member as row {claimed[member.id]}.")
        return
    claimed[member.id] = row.row
    row.member_action = "fill_email"
    if member.role != row.role:
        row.warnings.append(f"The saved role is {member.role}. Change it by hand if needed.")


def _same_name(
    session: Session, tenant_id: uuid.UUID, company_id: uuid.UUID, full_name: str
) -> list[Member]:
    members = session.scalars(
        select(Member).where(
            Member.tenant_id == tenant_id,
            Member.company_id == company_id,
            Member.deactivated_at.is_(None),
        )
    )
    wanted = _folded(full_name)
    return [m for m in members if _folded(m.full_name) == wanted]


def _folded(name: str) -> str:
    """Lower-case, without accents or extra spaces: "Nguyễn  Văn Anh" -> "nguyen van anh"."""
    decomposed = unicodedata.normalize("NFD", name.replace("đ", "d").replace("Đ", "D"))
    plain = "".join(c for c in decomposed if not unicodedata.combining(c))
    return " ".join(plain.lower().split())


# Loading


def _load_row(session: Session, tenant_id: uuid.UUID, row: MemberImportRow, actor: str) -> None:
    """Each row in its own transaction, so one failure leaves the other rows loaded."""
    if row.errors or row.member_action is None:
        return
    try:
        company = service.find_company_by_name(session, tenant_id, row.company)
        if company is None:
            company_id = service._add_company(
                session, tenant_id, CompanyCreate(name=row.company), actor
            ).id
        else:
            company_id = company.id
        if row.member_action == "new":
            data = MemberCreate(
                company_id=company_id,
                full_name=row.full_name,
                email=row.email,
                phone=row.phone,
                role=row.role,
            )
            service._add_member(session, tenant_id, data, actor)
        else:
            member_id = _member_to_fill(session, tenant_id, row, company_id)
            service._fill_member_contact(
                session, tenant_id, member_id, email=row.email, phone=row.phone, actor=actor
            )
        session.commit()
        row.loaded = True
    except (BusinessRuleError, ConflictError, NotFoundError, ValidationError) as exc:
        session.rollback()
        row.errors.append(str(exc))


def _member_to_fill(
    session: Session, tenant_id: uuid.UUID, row: MemberImportRow, company_id: uuid.UUID
) -> uuid.UUID:
    """The member the check matched, looked up again: the directory may have changed."""
    if row.member_action == "existing":
        saved = service.find_member_by_email(session, tenant_id, row.email)
        if saved is None:
            raise NotFoundError("The member with this email was not found any more.")
        return saved.id
    matches = [
        m for m in _same_name(session, tenant_id, company_id, row.full_name) if m.email is None
    ]
    if len(matches) != 1:
        raise ConflictError("The member to fill in changed. Check the file again.")
    return matches[0].id
