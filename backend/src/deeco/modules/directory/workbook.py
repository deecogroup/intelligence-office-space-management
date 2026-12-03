"""The Companies, Members and Vehicles sheets of the data import (#79).

The `imports` module reads the workbook and hands Directory its sheets. `check_sheets`
checks every row against the file and the saved directory and returns a plan, grouped by
company; `load_group` saves one company's rows, each row in a savepoint, and never commits:
the caller commits once per company.

Rules (issue #79):
- Companies match by name, ignoring case and extra spaces (accents count). Members match by
  email, then by company and full name ignoring case and accents (the #60 rule). Vehicles
  match by normalised plate among active vehicles.
- An import never overwrites: an empty saved field gets the file's value ("filled"), a
  different value gives a warning. Space limits and notice language are set only on a new
  company, since empty already means "no limit" or "Vietnamese".
- Nothing is deactivated, deleted or moved. Every good row loads; a row whose company or owner
  row has an error is skipped.
"""

import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field

from pydantic import EmailStr, TypeAdapter, ValidationError
from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session

from deeco.core.exceptions import BusinessRuleError, ConflictError, NotFoundError
from deeco.modules.directory import service
from deeco.modules.directory.models import Company, CompanyEmail, Member, MemberIdentity, Vehicle
from deeco.modules.directory.schemas import (
    CompanyCreate,
    CompanyEmailCreate,
    MemberCreate,
    VehicleCreate,
)
from deeco.shared.spreadsheet import (
    MAX_TEXT,
    Column,
    ParsedSheet,
    RowResult,
    SheetRow,
    SheetSpec,
    fold,
    is_number,
    same_text,
    text,
    yes_no,
)

# Sheets

_COMPANY_ALIASES = ("Tên công ty", "Tên CTY", "Công ty", "Tên doanh nghiệp")
_COMPANY = Column(
    "company",
    "Company",
    ("Company name", *_COMPANY_ALIASES),
    required=True,
    hint="The customer company, written as on the Companies sheet or in Directory. Upper and "
    "lower case do not matter.",
    example="Công ty TNHH Sen Vàng",
    width=30,
)

COMPANIES = SheetSpec(
    kind="companies",
    label="Companies",
    sheet_names=("Company", "Công ty", "Khách hàng"),
    columns=(
        Column(
            "company",
            "Company name",
            ("Company", *_COMPANY_ALIASES),
            required=True,
            hint="The company's name as it should appear in Directory. A name already saved "
            "is matched (upper and lower case do not matter), not added again.",
            example="Công ty TNHH Sen Vàng",
            width=32,
        ),
        Column(
            "tax_code",
            "Tax code",
            ("Mã số thuế", "MST"),
            text_only=True,
            hint="10 digits, or 10 digits, a dash and 3 digits for a branch. Type it as text "
            "so Excel keeps a leading 0.",
            example="0319876543",
            width=16,
        ),
        Column(
            "billing_address",
            "Billing address",
            ("Địa chỉ xuất hóa đơn", "Địa chỉ"),
            hint="The address printed on payment notices.",
            example="12 Nguyễn Huệ, Phường Bến Nghé, Quận 1, TP.HCM",
            width=40,
        ),
        Column(
            "phone",
            "Phone",
            ("Điện thoại", "Số điện thoại", "SĐT"),
            text_only=True,
            hint="The company's phone number, typed as text.",
            example="028 3822 1234",
            width=16,
        ),
        Column(
            "unit",
            "Unit",
            ("Đơn vị", "Tầng"),
            hint="Floor or office in the building.",
            example="Tầng 5",
            width=12,
        ),
        Column(
            "language",
            "Notice language",
            ("Language", "Ngôn ngữ"),
            hint="The language of the company's notices: vi or en. Empty means vi.",
            example="vi",
            choices=("vi", "en"),
            width=12,
        ),
        Column(
            "car_space_limit",
            "Car space limit",
            ("Car spaces", "Số chỗ ô tô"),
            hint="Most car spaces the company may hold, a whole number. Empty means no limit.",
            example="2",
            width=12,
        ),
        Column(
            "scooter_space_limit",
            "Scooter space limit",
            ("Scooter spaces", "Số chỗ xe máy"),
            hint="Most scooter spaces the company may hold, a whole number. Empty means no limit.",
            example="10",
            width=12,
        ),
        Column(
            "notice_emails",
            "Notice emails",
            ("Notice email", "Email nhận thông báo"),
            hint="Where payment notices go. Several addresses are separated by ; or a comma.",
            example="ketoan@senvang.vn; admin@senvang.vn",
            width=36,
        ),
    ),
)

MEMBERS = SheetSpec(
    kind="members",
    label="Members",
    sheet_names=("Member", "Thành viên", "Nhân viên"),
    columns=(
        _COMPANY,
        Column(
            "full_name",
            "Full name",
            ("Name", "Họ tên", "Họ và tên"),
            required=True,
            hint="With accents, as on their ID. A row without an email matches the saved "
            "member of the company with this name, ignoring case and accents.",
            example="Trần Thị Bình",
            width=26,
        ),
        Column(
            "email",
            "Email",
            ("E-mail",),
            hint="Their own work email: it identifies the member. A saved member with this "
            "email is matched; the same name with another email is a new member.",
            example="binh.tran@senvang.vn",
            width=30,
        ),
        Column(
            "phone",
            "Phone",
            ("Điện thoại", "Số điện thoại", "SĐT"),
            text_only=True,
            hint="Mobile number, typed as text so Excel keeps the leading 0.",
            example="0903 123 456",
            width=16,
        ),
        Column(
            "role",
            "Role",
            ("Vai trò",),
            hint="administrator or member. Empty means member.",
            example="member",
            choices=("member", "administrator"),
            width=16,
        ),
        Column(
            "job_title",
            "Job title",
            ("Chức vụ",),
            hint="Shown on the member's profile.",
            example="Kế toán",
            width=18,
        ),
        Column(
            "language",
            "Language",
            ("Ngôn ngữ",),
            hint="The language for this member: vi or en. May be left empty.",
            example="vi",
            choices=("vi", "en"),
            width=12,
        ),
    ),
)

VEHICLES = SheetSpec(
    kind="vehicles",
    label="Vehicles",
    sheet_names=("Vehicle", "Xe", "Phương tiện"),
    columns=(
        _COMPANY,
        Column(
            "owner",
            "Owner",
            ("Chủ xe", "Owner name"),
            required=True,
            hint="The member who owns the vehicle: on the Members sheet or already in "
            "Directory, in the same company.",
            example="Trần Thị Bình",
            width=26,
        ),
        Column(
            "owner_email",
            "Owner email",
            ("Email chủ xe",),
            hint="Only needed when two members of the company share the owner's name.",
            example="binh.tran@senvang.vn",
            width=28,
        ),
        Column(
            "plate",
            "Plate",
            ("Số xe", "Biển số", "Biển số xe"),
            required=True,
            text_only=True,
            hint="As on the plate. Dashes, dots and spaces do not matter.",
            example="59-F5 678.12",
            width=16,
        ),
        Column(
            "vehicle_type",
            "Vehicle type",
            ("Loại xe", "Type"),
            required=True,
            hint="car or scooter (ô tô or xe máy also work).",
            example="scooter",
            choices=("car", "scooter"),
            width=14,
        ),
        Column(
            "brand_model",
            "Brand and model",
            ("Loại nhãn hiệu xe", "Brand", "Model"),
            hint="Helps the guards recognise the vehicle.",
            example="Honda Vision",
            width=20,
        ),
        Column(
            "plate_confirmed",
            "Plate confirmed",
            ("Xác nhận biển số",),
            hint="yes when a plate that is not in the Vietnamese format is right as typed "
            "(a foreign plate, for example). It is then saved as unverified.",
            example="no",
            choices=("yes", "no"),
            width=14,
        ),
    ),
)

SHEETS = (COMPANIES, MEMBERS, VEHICLES)

_EMAIL = TypeAdapter(EmailStr)
_EMAIL_SPLIT = re.compile(r"[;,\s]+")
_LANGUAGES = {
    "vi": "vi",
    "vietnamese": "vi",
    "tieng viet": "vi",
    "en": "en",
    "english": "en",
    "tieng anh": "en",
}
_LANGUAGE_NAMES = {"vi": "Vietnamese", "en": "English", None: "Vietnamese (default)"}
_ROLES = {
    "administrator": "administrator",
    "admin": "administrator",
    "quan tri": "administrator",
    "member": "member",
    "thanh vien": "member",
}
_VEHICLE_TYPES = {
    "car": "car",
    "o to": "car",
    "oto": "car",
    "xe hoi": "car",
    "xe 04 banh": "car",
    "4 banh": "car",
    "scooter": "scooter",
    "motorbike": "scooter",
    "motorcycle": "scooter",
    "xe may": "scooter",
    "xe 02 banh": "scooter",
    "2 banh": "scooter",
}
_TYPE_NAMES = {"car": "car", "scooter": "scooter"}
_COMPANY_TEXT = ("tax_code", "billing_address", "phone", "unit")
_FIELD_NAMES = {
    "tax_code": "tax code",
    "billing_address": "billing address",
    "phone": "phone",
    "unit": "unit",
    "job_title": "job title",
    "brand_model": "brand and model",
}
_LOAD_ERRORS = (BusinessRuleError, ConflictError, NotFoundError, ValidationError)


# The plan


@dataclass
class MemberPlan:
    row: SheetRow
    full_name: str
    email: str | None
    member_id: uuid.UUID | None = None  # the saved member, or the new one once loaded
    create: dict | None = None  # MemberCreate fields, without company_id
    fill: dict = field(default_factory=dict)


@dataclass
class VehiclePlan:
    row: SheetRow
    owner: MemberPlan | None  # an owner on the Members sheet
    owner_id: uuid.UUID | None  # or a saved owner
    vehicle_id: uuid.UUID | None = None
    create: dict | None = None  # VehicleCreate fields, without member_id
    brand_model: str | None = None  # to fill on a saved vehicle


@dataclass
class CompanyGroup:
    """One company's rows: they load together, in one transaction."""

    name: str
    company_id: uuid.UUID | None
    deactivated: bool = False
    row: SheetRow | None = None  # its Companies row
    create: dict | None = None  # CompanyCreate fields, for a new company
    fill: dict = field(default_factory=dict)
    emails: list[str] = field(default_factory=list)
    members: list[MemberPlan] = field(default_factory=list)
    vehicles: list[VehiclePlan] = field(default_factory=list)
    # Members rows of this company that will not load, for the owner lookup.
    failed_members: list[tuple[str, str | None, int]] = field(default_factory=list)
    # Saved members of the company, once read: (active by folded name, deactivated names).
    saved: tuple[dict[str, list[Member]], set[str]] | None = None


@dataclass
class DirectoryPlan:
    groups: dict[str, CompanyGroup] = field(default_factory=dict)


def check_sheets(
    session: Session, tenant_id: uuid.UUID, sheets: dict[str, ParsedSheet]
) -> DirectoryPlan:
    """Check the Companies, Members and Vehicles sheets that are present. Saves nothing."""
    checker = _Checker(session, tenant_id, sheets)
    if COMPANIES.kind in sheets:
        checker.companies(sheets[COMPANIES.kind].rows)
    if MEMBERS.kind in sheets:
        checker.members(sheets[MEMBERS.kind].rows)
    if VEHICLES.kind in sheets:
        checker.vehicles(sheets[VEHICLES.kind].rows)
    return checker.plan


# Checking


def _duplicates(rows: list[SheetRow], key: Callable[[SheetRow], str | None], what: str) -> None:
    """Rows of one sheet with the same key: every one of them is an error."""
    first: dict[str, SheetRow] = {}
    for row in rows:
        value = key(row)
        if not value:
            continue
        if value in first:
            earlier = first[value]
            row.result.error(f"Same {what} as row {earlier.number}.")
            if not any(m.startswith(f"Same {what} as row") for m in earlier.result.errors):
                earlier.result.error(f"Same {what} as row {row.number}.")
        else:
            first[value] = row


class _Checker:
    def __init__(self, session: Session, tenant_id: uuid.UUID, sheets: dict[str, ParsedSheet]):
        self.session = session
        self.tenant_id = tenant_id
        self.plan = DirectoryPlan()
        emails = {
            e
            for kind, column in ((MEMBERS.kind, "email"), (VEHICLES.kind, "owner_email"))
            if kind in sheets
            for row in sheets[kind].rows
            if (e := (text(row.cell(column)) or "").lower())
        }
        self.by_email = self._members_by_email(emails)
        self.identities = self._identities(emails)
        plates = {
            service.normalize_plate(p)
            for row in (sheets[VEHICLES.kind].rows if VEHICLES.kind in sheets else [])
            if (p := text(row.cell("plate")))
        }
        self.by_plate = self._vehicles_by_plate(plates)

    # Reading the saved directory once

    def _members_by_email(self, emails: set[str]) -> dict[str, tuple[Member, Company]]:
        if not emails:
            return {}
        rows = self.session.execute(
            select(Member, Company)
            .join(
                Company,
                and_(Company.tenant_id == Member.tenant_id, Company.id == Member.company_id),
            )
            .where(Member.tenant_id == self.tenant_id, Member.email.in_(emails))
        )
        return {member.email: (member, company) for member, company in rows}

    def _identities(self, emails: set[str]) -> dict[str, tuple[Member, Company]]:
        if not emails:
            return {}
        rows = self.session.execute(
            select(MemberIdentity.external_id, Member, Company)
            .join(
                Member,
                and_(
                    Member.tenant_id == MemberIdentity.tenant_id,
                    Member.id == MemberIdentity.member_id,
                ),
            )
            .join(
                Company,
                and_(Company.tenant_id == Member.tenant_id, Company.id == Member.company_id),
            )
            .where(
                MemberIdentity.tenant_id == self.tenant_id,
                MemberIdentity.channel == "email",
                MemberIdentity.status == "active",
                MemberIdentity.external_id.in_(emails),
            )
        )
        return {external_id: (member, company) for external_id, member, company in rows}

    def _vehicles_by_plate(
        self, plates: set[str]
    ) -> dict[str, list[tuple[Vehicle, Member, Company]]]:
        if not plates:
            return {}
        rows = self.session.execute(
            select(Vehicle, Member, Company)
            .join(
                Member, and_(Member.tenant_id == Vehicle.tenant_id, Member.id == Vehicle.member_id)
            )
            .join(
                Company,
                and_(Company.tenant_id == Member.tenant_id, Company.id == Member.company_id),
            )
            .where(Vehicle.tenant_id == self.tenant_id, Vehicle.plate.in_(plates))
        )
        found: dict[str, list[tuple[Vehicle, Member, Company]]] = {}
        for vehicle, member, company in rows:
            found.setdefault(vehicle.plate, []).append((vehicle, member, company))
        return found

    def group(self, name: str) -> CompanyGroup:
        key = same_text(name)
        if key not in self.plan.groups:
            company = self.session.scalar(
                select(Company).where(
                    Company.tenant_id == self.tenant_id,
                    func.lower(Company.name) == func.lower(name),
                )
            )
            self.plan.groups[key] = CompanyGroup(
                name=company.name if company else name,
                company_id=company.id if company else None,
                deactivated=bool(company and company.deactivated_at),
            )
        return self.plan.groups[key]

    def saved_members(self, group: CompanyGroup) -> tuple[dict[str, list[Member]], set[str]]:
        if group.saved is None:
            active: dict[str, list[Member]] = {}
            deactivated: set[str] = set()
            if group.company_id:
                for member in self.session.scalars(
                    select(Member).where(
                        Member.tenant_id == self.tenant_id, Member.company_id == group.company_id
                    )
                ):
                    if member.deactivated_at:
                        deactivated.add(fold(member.full_name))
                    else:
                        active.setdefault(fold(member.full_name), []).append(member)
            group.saved = (active, deactivated)
        return group.saved

    # Companies

    def companies(self, rows: list[SheetRow]) -> None:
        for row in rows:
            row.result.key = text(row.cell("company"))
        _duplicates(rows, lambda r: same_text(r.result.key or ""), "company")
        values = {id(row): self._company_values(row) for row in rows}
        _duplicates(rows, lambda r: values[id(r)].get("tax_code"), "tax code")
        for row in rows:
            name = row.result.key
            if not name:
                continue
            group = self.group(name)
            if group.row is None:
                group.row = row
            if row.result.status == "error":
                continue
            if group.deactivated:
                row.result.error("The company is deactivated. Reactivate it first.")
                continue
            self._company_changes(row, group, values[id(row)])

    def _company_values(self, row: SheetRow) -> dict:
        result = row.result
        values: dict = {}
        if not result.key:
            result.error("Company name is missing.")
        elif len(result.key) > MAX_TEXT:
            result.error(f"Company name is longer than {MAX_TEXT} characters.")
        for name in _COMPANY_TEXT:
            values[name] = _text_cell(row, COMPANIES.column(name))
        tax_code = values["tax_code"]
        if tax_code and not service._TAX_CODE.fullmatch(tax_code):
            result.error(
                "The tax code must be 10 digits, or 10 digits, a dash and 3 digits for a branch "
                "(for example 0312345678-001)."
            )
        values["language"] = _choice(row, "language", _LANGUAGES, "Notice language", "vi or en")
        for name, label in (("car_space_limit", "Car"), ("scooter_space_limit", "Scooter")):
            values[name] = _space_limit(row, name, f"{label} space limit")
        values["notice_emails"] = _emails(row)
        return values

    def _company_changes(self, row: SheetRow, group: CompanyGroup, values: dict) -> None:
        result = row.result
        tax_code = values["tax_code"]
        if group.company_id is None:
            if tax_code and (other := self._tax_code_holder(tax_code, None)):
                result.error(other)
                return
            group.create = {
                "name": group.name,
                **{
                    name: values[name]
                    for name in (
                        *_COMPANY_TEXT,
                        "language",
                        "car_space_limit",
                        "scooter_space_limit",
                    )
                },
            }
            group.emails = values["notice_emails"]
            result.status = "new"
            return

        company = self.session.get(Company, group.company_id)
        for name in _COMPANY_TEXT:
            value, saved = values[name], getattr(company, name)
            if value is None or value == saved:
                continue
            if saved is None:
                if name == "tax_code" and (other := self._tax_code_holder(value, company.id)):
                    result.error(other)
                    return
                group.fill[name] = value
            else:
                result.warnings.append(f"Not changed: the saved {_FIELD_NAMES[name]} is {saved}.")
        if values["language"] is not None and values["language"] != company.language:
            result.warnings.append(
                f"Not changed: the saved notice language is {_LANGUAGE_NAMES[company.language]}. "
                "Change it on the company."
            )
        for name, label in (("car_space_limit", "car"), ("scooter_space_limit", "scooter")):
            value, saved = values[name], getattr(company, name)
            if value is not None and value != saved:
                shown = "no limit" if saved is None else saved
                result.warnings.append(
                    f"Not changed: the saved {label} space limit is {shown}. "
                    "Change it on the company."
                )
        saved_emails = set(
            self.session.scalars(
                select(CompanyEmail.email).where(
                    CompanyEmail.tenant_id == self.tenant_id,
                    CompanyEmail.company_id == company.id,
                    CompanyEmail.status == "active",
                )
            )
        )
        group.emails = [e for e in values["notice_emails"] if e not in saved_emails]
        result.status = "filled" if group.fill or group.emails else "matched"

    def _tax_code_holder(self, tax_code: str, company_id: uuid.UUID | None) -> str | None:
        other = self.session.scalar(
            select(Company)
            .where(
                Company.tenant_id == self.tenant_id,
                Company.tax_code == tax_code,
                *([Company.id != company_id] if company_id else []),
            )
            .limit(1)
        )
        if other is None:
            return None
        deactivated = " (deactivated)" if other.deactivated_at else ""
        return f"This tax code already belongs to {other.name}{deactivated}."

    # Members

    def members(self, rows: list[SheetRow]) -> None:
        values = {id(row): self._member_values(row) for row in rows}
        _duplicates(rows, lambda r: values[id(r)]["email"], "email")
        claimed: dict[uuid.UUID, int] = {}  # saved members already matched by a row
        new_names: dict[tuple[str, str], int] = {}  # new members without email, by name
        for row in rows:
            if row.result.status == "error":
                continue
            group = self._group_for(row)
            if group is None:
                continue
            plan = self._member_plan(row, group, values[id(row)], claimed, new_names)
            if plan is not None:
                group.members.append(plan)
        for row in rows:
            if row.result.status in ("error", "skipped") and (company := text(row.cell("company"))):
                self.group(company).failed_members.append(
                    (fold(text(row.cell("full_name"))), values[id(row)]["email"], row.number)
                )

    def _member_values(self, row: SheetRow) -> dict:
        result = row.result
        full_name = text(row.cell("full_name"))
        result.key = full_name
        company = text(row.cell("company"))
        if not company:
            result.error("Company name is missing.")
        if not full_name:
            result.error("Full name is missing.")
        for value, label in ((company, "Company name"), (full_name, "Full name")):
            if value and len(value) > MAX_TEXT:
                result.error(f"{label} is longer than {MAX_TEXT} characters.")
        email = _email(row, "email", "Email")
        return {
            "full_name": full_name,
            "email": email,
            "phone": _text_cell(row, MEMBERS.column("phone")),
            "role": _choice(row, "role", _ROLES, "Role", "administrator or member"),
            "job_title": _text_cell(row, MEMBERS.column("job_title")),
            "language": _choice(row, "language", _LANGUAGES, "Language", "vi or en"),
        }

    def _group_for(self, row: SheetRow) -> CompanyGroup | None:
        """The row's company group, or None when the row cannot go on (error or skipped)."""
        group = self.group(text(row.cell("company")) or "")
        if group.deactivated:
            row.result.error("The company is deactivated. Reactivate it first.")
            return None
        if (
            group.company_id is None
            and group.row is not None
            and group.row.result.status == "error"
        ):
            row.result.skip(f"Skipped: the company's row {group.row.number} has an error.")
            return None
        if group.company_id is None and group.create is None:
            # Not saved and not on the Companies sheet: added with its name, as in #60.
            group.create = {"name": group.name}
            row.result.warnings.append(f"New company: {group.name} will be added.")
        return group

    def _member_plan(
        self,
        row: SheetRow,
        group: CompanyGroup,
        values: dict,
        claimed: dict[uuid.UUID, int],
        new_names: dict[tuple[str, str], int],
    ) -> MemberPlan | None:
        result = row.result
        email = values["email"]
        plan = MemberPlan(row, values["full_name"], email)
        if email and email in self.identities:
            holder, company = self.identities[email]
            result.error(
                f"This email is another address of {holder.full_name} ({company.name}). "
                "Use their own email, or remove that link first."
            )
            return None

        saved = None
        if email and email in self.by_email:
            saved, company = self.by_email[email]
            if saved.deactivated_at or company.deactivated_at:
                result.error(
                    f"This email belongs to {saved.full_name}, whose member record or company "
                    "is deactivated. Reactivate it first."
                )
                return None
            if saved.company_id != group.company_id:
                result.error(f"This email already belongs to {saved.full_name} ({company.name}).")
                return None
            if fold(saved.full_name) != fold(plan.full_name):
                result.warnings.append(f"Not changed: the saved name is {saved.full_name}.")
        elif group.company_id is not None:
            active, deactivated = self.saved_members(group)
            matches = active.get(fold(plan.full_name), [])
            namesakes: list[Member] = []
            if email:
                # A member is who their email says (decided 2026-12-04): a saved member with
                # the same name and another email is another person. Only a member saved
                # without an email (from the parking list) can be this row and get the email.
                namesakes = [m for m in matches if m.email]
                matches = [m for m in matches if not m.email]
            if len(matches) > 1:
                result.error(
                    f"The company has {len(matches)} members named {plan.full_name}"
                    + (" without an email" if email else "")
                    + ". Add their email to the row, or add them by hand."
                )
                return None
            if matches:
                saved = matches[0]
            elif namesakes:
                shown = ", ".join(f"{m.full_name} ({m.email})" for m in namesakes)
                result.warnings.append(
                    f"New member with the same name as {shown}, as the email is different. "
                    "Vehicle rows for this name then need the owner email."
                )
            elif fold(plan.full_name) in deactivated:
                if not email:
                    result.error(
                        f"{plan.full_name} is deactivated in this company. Reactivate them first."
                    )
                    return None
                result.warnings.append(
                    f"New member: a deactivated member of the company is also named "
                    f"{plan.full_name}. If this is them, reactivate them instead."
                )

        if saved is None:
            key = (same_text(group.name), fold(plan.full_name))
            if not email:
                if key in new_names:
                    result.error(f"Same member as row {new_names[key]}.")
                    return None
                new_names[key] = row.number
            plan.create = {
                name: values[name]
                for name in ("full_name", "email", "phone", "job_title", "language")
            }
            plan.create["role"] = values["role"] or "member"
            result.status = "new"
            return plan

        if saved.id in claimed:
            result.error(f"Same member as row {claimed[saved.id]}.")
            return None
        claimed[saved.id] = row.number
        plan.member_id = saved.id
        for name in ("email", "phone", "job_title"):
            value, current = values[name], getattr(saved, name)
            if value is None or value == current:
                continue
            if current is None:
                plan.fill[name] = value
            elif name != "email":
                result.warnings.append(f"Not changed: the saved {_FIELD_NAMES[name]} is {current}.")
        if values["role"] and values["role"] != saved.role:
            result.warnings.append(
                f"Not changed: the saved role is {saved.role}. Change it by hand if needed."
            )
        if values["language"] and values["language"] != saved.language:
            result.warnings.append(
                f"Not changed: the saved language is {_LANGUAGE_NAMES[saved.language]}."
            )
        result.status = "filled" if plan.fill else "matched"
        return plan

    # Vehicles

    def vehicles(self, rows: list[SheetRow]) -> None:
        values = {id(row): self._vehicle_values(row) for row in rows}
        _duplicates(rows, lambda r: values[id(r)]["plate"], "plate")
        for row in rows:
            if row.result.status == "error":
                continue
            group = self.group(text(row.cell("company")) or "")
            if group.deactivated:
                row.result.error("The company is deactivated. Reactivate it first.")
                continue
            if group.company_id is None and group.row and group.row.result.status == "error":
                row.result.skip(f"Skipped: the company's row {group.row.number} has an error.")
                continue
            if group.company_id is None and group.create is None:
                row.result.error(
                    f"Company {group.name} is not in Directory. Add it on the Companies sheet."
                )
                continue
            plan = self._vehicle_plan(row, group, values[id(row)])
            if plan is not None:
                group.vehicles.append(plan)

    def _vehicle_values(self, row: SheetRow) -> dict:
        result = row.result
        plate_text = _text_cell(row, VEHICLES.column("plate"))
        result.key = plate_text
        for name, label in (("company", "Company name"), ("owner", "Owner")):
            if not text(row.cell(name)):
                result.error(f"{label} is missing.")
        try:
            confirmed = bool(yes_no(row.cell("plate_confirmed")))
        except ValueError:
            confirmed = False
            result.error("Plate confirmed must be yes or no.")
        plate = None
        if plate_text is None:
            if text(row.cell("plate")) is None:
                result.error("Plate is missing.")
        else:
            plate = service.normalize_plate(plate_text)
            if not plate:
                result.error("The plate is not valid.")
            elif not service.check_plate_format(plate):
                if confirmed:
                    result.warnings.append(
                        "The plate is not in the Vietnamese format; it is saved as unverified."
                    )
                else:
                    result.error(
                        "The plate is not in the Vietnamese format (for example 51A-123.45). "
                        "If it is correct as typed, set Plate confirmed to yes."
                    )
        vehicle_type = _choice(
            row, "vehicle_type", _VEHICLE_TYPES, "Vehicle type", "car or scooter"
        )
        if vehicle_type is None and text(row.cell("vehicle_type")) is None:
            result.error("Vehicle type is missing.")
        brand_model = _text_cell(row, VEHICLES.column("brand_model"))
        return {
            "plate_raw": plate_text,
            "plate": plate,
            "vehicle_type": vehicle_type,
            "brand_model": brand_model,
            "confirmed": confirmed,
            "owner_email": _email(row, "owner_email", "Owner email"),
        }

    def _owner(self, row: SheetRow, group: CompanyGroup, owner_email: str | None):
        """(member plan on the Members sheet, saved member id), or None after an error."""
        result = row.result
        owner_name = text(row.cell("owner")) or ""
        in_file = group.members
        wanted = fold(owner_name)

        def failed_row() -> int | None:
            """A Members row for this owner that will not load (checked last: a good row
            for the same person wins)."""
            for name, email, number in group.failed_members:
                if (owner_email and email == owner_email) or (not owner_email and name == wanted):
                    return number
            return None

        if owner_email:
            plans = [m for m in in_file if m.email == owner_email]
            if plans:
                return plans[0], plans[0].member_id
            if (number := failed_row()) is not None:
                result.skip(f"Skipped: the owner's row {number} has an error.")
                return None
            if owner_email in self.by_email:
                member, company = self.by_email[owner_email]
                if member.deactivated_at or company.deactivated_at:
                    result.error(
                        f"The owner {member.full_name} is deactivated. Reactivate them first."
                    )
                    return None
                if member.company_id != group.company_id:
                    result.error(f"The owner email belongs to {member.full_name} ({company.name}).")
                    return None
                return None, member.id
            result.error(
                f"No member has the owner email {owner_email}. Add them on the Members sheet."
            )
            return None

        plans = [m for m in in_file if fold(m.full_name) == wanted]
        active, deactivated = self.saved_members(group)
        saved = [m for m in active.get(wanted, []) if all(p.member_id != m.id for p in plans)]
        candidates = len(plans) + len(saved)
        if candidates > 1:
            result.error(
                f"The company has {candidates} members named {owner_name}. Add the owner email."
            )
            return None
        if plans:
            return plans[0], plans[0].member_id
        if (number := failed_row()) is not None:
            result.skip(f"Skipped: the owner's row {number} has an error.")
            return None
        if saved:
            return None, saved[0].id
        if wanted in deactivated:
            result.error(f"The owner {owner_name} is deactivated. Reactivate them first.")
        else:
            result.error(
                f"The owner {owner_name} is not a member of {group.name}. "
                "Add them on the Members sheet."
            )
        return None

    def _vehicle_plan(self, row: SheetRow, group: CompanyGroup, values: dict) -> VehiclePlan | None:
        result = row.result
        owner = self._owner(row, group, values["owner_email"])
        if owner is None:
            return None
        owner_plan, owner_id = owner
        if owner_plan is not None and owner_plan.row.result.status in ("error", "skipped"):
            result.skip(f"Skipped: the owner's row {owner_plan.row.number} has an error.")
            return None
        plan = VehiclePlan(row, owner_plan, owner_id)

        saved = self.by_plate.get(values["plate"], [])
        active = [s for s in saved if s[0].deactivated_at is None]
        if active:
            vehicle, member, company = active[0]
            if member.id != owner_id:
                result.error(f"This plate belongs to {member.full_name} ({company.name}).")
                return None
            if vehicle.vehicle_type != values["vehicle_type"]:
                result.error(
                    f"This plate is saved as a {_TYPE_NAMES[vehicle.vehicle_type]}. "
                    "Change it on Vehicles if that is wrong."
                )
                return None
            plan.vehicle_id = vehicle.id
            brand = values["brand_model"]
            if brand and vehicle.brand_model is None:
                plan.brand_model = brand
            elif brand and brand != vehicle.brand_model:
                result.warnings.append(
                    f"Not changed: the saved brand and model is {vehicle.brand_model}."
                )
            result.status = "filled" if plan.brand_model else "matched"
            return plan
        if saved:
            result.error("A deactivated vehicle has this plate. Reactivate it on Vehicles.")
            return None
        plan.create = {
            "plate": values["plate_raw"],
            "vehicle_type": values["vehicle_type"],
            "brand_model": values["brand_model"],
            "plate_confirmed": values["confirmed"],
        }
        result.status = "new"
        return plan


# Cells


def _text_cell(row: SheetRow, column: Column) -> str | None:
    value = row.cell(column.field)
    if column.text_only and is_number(value):
        row.result.error(
            f"{column.label} is a number in Excel, so a leading 0 may be lost. "
            "Format the column as Text and type it again."
        )
        return None
    result = text(value)
    if result and len(result) > MAX_TEXT:
        row.result.error(f"{column.label} is longer than {MAX_TEXT} characters.")
        return None
    return result


def _choice(
    row: SheetRow, name: str, choices: dict[str, str], label: str, allowed: str
) -> str | None:
    value = text(row.cell(name))
    if value is None:
        return None
    choice = choices.get(fold(value))
    if choice is None:
        row.result.error(f"{label} '{value}' is not known. Use {allowed}.")
    return choice


def _space_limit(row: SheetRow, name: str, label: str) -> int | None:
    value = row.cell(name)
    shown = text(value)
    if shown is None:
        return None
    number = None
    if is_number(value) and float(value).is_integer():
        number = int(value)
    elif isinstance(value, str) and shown.isdigit():
        number = int(shown)
    if number is None or not 0 <= number <= 10_000:
        row.result.error(f"{label} '{shown}' must be a whole number from 0 to 10,000.")
        return None
    return number


def _email(row: SheetRow, name: str, label: str) -> str | None:
    value = text(row.cell(name))
    if value is None:
        return None
    try:
        return str(_EMAIL.validate_python(value)).lower()
    except ValidationError:
        row.result.error(f"{label} '{value}' is not a valid email address.")
        return None


def _emails(row: SheetRow) -> list[str]:
    value = text(row.cell("notice_emails"))
    found: list[str] = []
    for part in _EMAIL_SPLIT.split(value or ""):
        if not part:
            continue
        try:
            email = str(_EMAIL.validate_python(part)).lower()
        except ValidationError:
            row.result.error(f"Notice email '{part}' is not a valid email address.")
            continue
        if email not in found:
            found.append(email)
    return found


# Loading


def _attempt(session: Session, result: RowResult, action: Callable[[], None]) -> bool:
    """Run one row's writes in a savepoint: a failure undoes that row only."""
    try:
        with session.begin_nested():
            action()
    except _LOAD_ERRORS as exc:
        result.error(str(exc))
        return False
    return True


def load_group(session: Session, tenant_id: uuid.UUID, group: CompanyGroup, actor: str) -> None:
    """Save one company's good rows. Flush only: the caller commits."""
    members = [m for m in group.members if m.row.result.status in ("new", "filled", "matched")]
    vehicles = [v for v in group.vehicles if v.row.result.status in ("new", "filled", "matched")]
    company_row = group.row.result if group.row and group.row.result.status != "error" else None

    company_id = group.company_id
    if company_id is None:
        if group.create is None or (company_row is None and not members and not vehicles):
            return
        created: list[uuid.UUID] = []

        def add_company() -> None:
            company = service._add_company(session, tenant_id, CompanyCreate(**group.create), actor)
            for email in group.emails:
                service._add_company_email(
                    session, tenant_id, company.id, CompanyEmailCreate(email=email), actor
                )
            created.append(company.id)

        target = company_row or (members[0].row.result if members else vehicles[0].row.result)
        if not _attempt(session, target, add_company):
            for plan in (*members, *vehicles):
                plan.row.result.skip(f"Skipped: the company {group.name} could not be added.")
            return
        company_id = created[0]
        if company_row:
            company_row.loaded = True
    elif company_row and (group.fill or group.emails):

        def fill_company() -> None:
            if group.fill:
                service._fill_company(session, tenant_id, company_id, dict(group.fill), actor)
            for email in group.emails:
                service._add_company_email(
                    session, tenant_id, company_id, CompanyEmailCreate(email=email), actor
                )

        if _attempt(session, company_row, fill_company):
            company_row.loaded = True

    for plan in members:
        _load_member(session, tenant_id, company_id, plan, actor)
    for plan in vehicles:
        _load_vehicle(session, tenant_id, plan, actor)


def _load_member(
    session: Session, tenant_id: uuid.UUID, company_id: uuid.UUID, plan: MemberPlan, actor: str
) -> None:
    result = plan.row.result
    if result.status == "error":
        return
    if plan.create is not None:

        def add() -> None:
            data = MemberCreate(company_id=company_id, **plan.create)
            plan.member_id = service._add_member(session, tenant_id, data, actor).id

        result.loaded = _attempt(session, result, add)
    elif plan.fill:
        result.loaded = _attempt(
            session,
            result,
            lambda: service._fill_member_contact(
                session,
                tenant_id,
                plan.member_id,
                email=plan.fill.get("email"),
                phone=plan.fill.get("phone"),
                job_title=plan.fill.get("job_title"),
                actor=actor,
            ),
        )


def _load_vehicle(session: Session, tenant_id: uuid.UUID, plan: VehiclePlan, actor: str) -> None:
    result = plan.row.result
    if result.status == "error":
        return
    owner_id = plan.owner_id
    if plan.owner is not None:
        if plan.owner.row.result.status == "error" or plan.owner.member_id is None:
            result.skip(f"Skipped: the owner's row {plan.owner.row.number} was not loaded.")
            return
        owner_id = plan.owner.member_id
    if plan.create is not None:

        def add() -> None:
            data = VehicleCreate(member_id=owner_id, **plan.create)
            plan.vehicle_id = service._add_vehicle(session, tenant_id, data, actor).id

        result.loaded = _attempt(session, result, add)
    elif plan.brand_model:
        result.loaded = _attempt(
            session,
            result,
            lambda: service._fill_vehicle_brand(
                session, tenant_id, plan.vehicle_id, plan.brand_model, actor
            ),
        )
