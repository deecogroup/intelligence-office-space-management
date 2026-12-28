"""Public Directory functions. Other modules call these; they never query Directory tables.

CONFIRM(#20, Di): functions take `tenant_id` and filter by it, as Parking already calls
them. #20 and #23 say the tenant comes only from the request context.
"""

import logging
import re
import unicodedata
import uuid
from collections.abc import Callable, Iterable
from datetime import UTC, datetime

from pydantic import EmailStr, TypeAdapter, ValidationError
from sqlalchemy import and_, event, false, func, or_, select
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from deeco.core.exceptions import (
    BusinessRuleError,
    ConfirmationRequiredError,
    ConflictError,
    NotFoundError,
)
from deeco.modules.directory import permissions
from deeco.modules.directory.audit import Action, Actor, audit
from deeco.modules.directory.models import Company, CompanyEmail, Member, MemberIdentity, Vehicle
from deeco.modules.directory.schemas import (
    CompanyCreate,
    CompanyEmailCreate,
    CompanyEmailRead,
    CompanyListItem,
    CompanyProfile,
    CompanyRead,
    CompanyUpdate,
    MemberCreate,
    MemberDetail,
    MemberIdentityCreate,
    MemberIdentityRead,
    MemberListItem,
    MemberProfile,
    MemberRead,
    MemberUpdate,
    PermissionResult,
    RequestType,
    Role,
    VehicleCreate,
    VehicleDetail,
    VehicleListItem,
    VehicleRead,
    VehicleType,
    VehicleUpdate,
)

# The format in #23, on the normalised plate: province code, a letter, an optional series
# letter or digit, then 4 or 5 digits. ASCII, so full-width and other Unicode digits fail.
# CONFIRM(#23, BeBee): try on the real list in the #26 dry run. It verifies some diplomatic
# plates (80NG00101) and rejects electric scooter ones (29MĐ112345).
_PLATE_FORMAT = re.compile(r"^\d{2}[A-Z][A-Z0-9]?\d{4,5}$", re.ASCII)
# Only separators are removed. Dropping every other character would merge different plates:
# 29-MĐ1 123.45 and 29-M1 123.45 are two vehicles.
_BICYCLE_REFERENCE = re.compile(r"^BIKE[0-9A-F]{6}$", re.ASCII)
_PLATE_SEPARATORS = re.compile(r"[\s._\-\N{HYPHEN}-\N{HORIZONTAL BAR}\N{MINUS SIGN}]")


def normalize_plate(plate: str) -> str:
    """Upper-case and drop spaces, dots, dashes and underscores: how plates are stored."""
    return _PLATE_SEPARATORS.sub("", plate.upper())


def check_plate_format(plate: str) -> bool:
    """Whether a normalised plate matches the Vietnamese format, or is a bicycle's reference
    (made by code, so there is nothing for staff to confirm)."""
    return _PLATE_FORMAT.fullmatch(plate) is not None or is_bicycle_reference(plate)


def bicycle_reference(seed: str | None = None) -> str:
    """`BIKE-3F9A2C`: stands in for the plate a bicycle does not have, so cards, waitlist and
    notices name it like any vehicle. The same `seed` gives the same reference."""
    key = uuid.uuid5(uuid.NAMESPACE_OID, seed) if seed else uuid.uuid4()
    return f"BIKE-{key.hex[:6].upper()}"


def is_bicycle_reference(plate: str) -> bool:
    """Whether a plate, however it is typed, is a bicycle's reference: the vehicle is a
    bicycle. It is saved as a `scooter`: it takes a scooter space at the scooter price."""
    return _BICYCLE_REFERENCE.fullmatch(normalize_plate(plate)) is not None


# Senders that may now be known (#60)
#
# A request from an address no active member uses waits in Channels as "Unknown sender".
# When a change here could make that address known (a member created or given an email, an
# address added, a member reactivated, an import), the address is noted on the
# session and handed to the subscribers after the commit, so Directory never depends on the
# modules that react (Channels re-checks its waiting requests). A rollback drops the notes.

logger = logging.getLogger("deeco.directory")

KnownSender = tuple[uuid.UUID, str, str, str]  # tenant, channel, external id, actor
SenderListener = Callable[[Engine | Connection, uuid.UUID, str, str, str], None]
_sender_listeners: list[SenderListener] = []
_KNOWN_SENDERS = "directory.known_senders"


def on_sender_known(listener: SenderListener) -> Callable[[], None]:
    """Call `listener(bind, tenant_id, channel, external_id, actor)` after each commit that
    may have made a sender known. It runs after the commit, so it uses its own session on
    `bind`. Returns a function that unsubscribes."""
    _sender_listeners.append(listener)
    return lambda: _sender_listeners.remove(listener)


def _sender_may_be_known(
    session: Session, tenant_id: uuid.UUID, channel: str, external_id: str | None, actor: str
) -> None:
    if external_id:
        session.info.setdefault(_KNOWN_SENDERS, set()).add((tenant_id, channel, external_id, actor))


def _member_may_be_known(session: Session, member: Member, actor: str) -> None:
    """The member's own email and every active address linked to them."""
    _sender_may_be_known(session, member.tenant_id, "email", member.email, actor)
    for identity in session.scalars(
        select(MemberIdentity).where(
            MemberIdentity.tenant_id == member.tenant_id,
            MemberIdentity.member_id == member.id,
            MemberIdentity.status == "active",
        )
    ):
        _sender_may_be_known(
            session, member.tenant_id, identity.channel, identity.external_id, actor
        )


@event.listens_for(Session, "after_commit")
def _publish_known_senders(session: Session) -> None:
    known: set[KnownSender] = session.info.pop(_KNOWN_SENDERS, set())
    if not known or not _sender_listeners:
        return
    bind = session.get_bind()
    for tenant_id, channel, external_id, actor in sorted(known, key=str):
        for listener in list(_sender_listeners):
            try:
                listener(bind, tenant_id, channel, external_id, actor)
            except Exception as exc:
                # Ids and the error type only (PDPL); staff can still check the sender by hand.
                logger.warning(
                    "known sender listener failed tenant=%s channel=%s error=%s",
                    tenant_id,
                    channel,
                    type(exc).__name__,
                )


@event.listens_for(Session, "after_rollback")
def _drop_known_senders(session: Session) -> None:
    session.info.pop(_KNOWN_SENDERS, None)


def get_company(
    session: Session, tenant_id: uuid.UUID, company_id: uuid.UUID
) -> CompanyRead | None:
    return get_companies(session, tenant_id, [company_id]).get(company_id)


_SPACE_LIMIT_COLUMNS = {"car": Company.car_space_limit, "scooter": Company.scooter_space_limit}


def get_space_limit(
    session: Session,
    tenant_id: uuid.UUID,
    company_id: uuid.UUID,
    vehicle_type: VehicleType,
    *,
    lock: bool = False,
) -> int | None:
    """How many spaces of this vehicle type the company's lease allows; none means no limit.

    Parking blocks an allocation that would go past it, and counts the allocations itself.
    It passes `lock=True` in the transaction that creates the allocation: the company row
    then stays locked until that transaction ends, so two allocations for one company are
    counted one after the other and cannot both pass the limit. A limit change waits too.
    """
    column = _SPACE_LIMIT_COLUMNS.get(vehicle_type)
    if column is None:
        raise ValueError(f"Unknown vehicle type: {vehicle_type!r}")
    query = select(Company.id, column).where(
        Company.tenant_id == tenant_id, Company.id == company_id
    )
    if lock:
        query = query.with_for_update(of=Company)
    row = session.execute(query).first()
    if row is None:
        raise NotFoundError("Company not found.")
    return row[1]


def get_notice_recipients(
    session: Session, tenant_id: uuid.UUID, company_id: uuid.UUID
) -> list[str]:
    """The company's active notice addresses, oldest first; empty when there are none."""
    rows = session.scalars(
        select(CompanyEmail.email)
        .where(
            CompanyEmail.tenant_id == tenant_id,
            CompanyEmail.company_id == company_id,
            CompanyEmail.status == "active",
        )
        .order_by(CompanyEmail.created_at, CompanyEmail.email)
    )
    return list(rows)


def get_member(session: Session, tenant_id: uuid.UUID, member_id: uuid.UUID) -> MemberDetail | None:
    """The member with their company, deactivated ones included."""
    row = session.execute(_members_with_company(tenant_id).where(Member.id == member_id)).first()
    return _member_detail(*row) if row else None


def find_member_by_email(session: Session, tenant_id: uuid.UUID, email: str) -> MemberDetail | None:
    """Same as `find_member_by_identity("email", email)`."""
    return find_member_by_identity(session, tenant_id, "email", email)


def find_member_by_identity(
    session: Session, tenant_id: uuid.UUID, channel: str, external_id: str
) -> MemberDetail | None:
    """The sender's member and company; none when either is deactivated.

    Email is trimmed and lower-cased, and the primary address wins over an alias, even when
    its member is deactivated. Other channels' ids are case-sensitive. Company notice
    addresses never match.

    A deactivated match is `find_deactivated_member_by_identity`.
    """
    row = _identity_row(session, tenant_id, channel, external_id)
    if row is None:
        return None
    member, company = row
    if member.deactivated_at or company.deactivated_at:
        return None
    return _member_detail(member, company)


def find_member_by_name(
    session: Session, tenant_id: uuid.UUID, company_id: uuid.UUID, full_name: str
) -> MemberDetail | None:
    """The one active member of this active company with this full name, as a customer
    writes it: case, spacing and Unicode form do not matter, and a name written without
    Vietnamese accents ("Vo Thi Em") matches when no member has it with them. None when no
    member has the name, or when two do (the name alone does not say which)."""
    wanted = _name_key(full_name)
    if not wanted:
        return None
    rows = session.execute(
        _members_with_company(tenant_id).where(
            Member.company_id == company_id,
            Member.deactivated_at.is_(None),
            Company.deactivated_at.is_(None),
        )
    ).all()
    found = [row for row in rows if _name_key(row[0].full_name) == wanted]
    if not found:
        plain = _without_accents(wanted)
        found = [row for row in rows if _without_accents(_name_key(row[0].full_name)) == plain]
    return _member_detail(*found[0]) if len(found) == 1 else None


def _name_key(name: str) -> str:
    return " ".join(unicodedata.normalize("NFC", name).casefold().split())


def _without_accents(name: str) -> str:
    """Accents taken off: "võ thị em" is "vo thi em". Unicode has no mark on đ, so it is
    mapped to d by hand."""
    decomposed = unicodedata.normalize("NFD", name.replace("đ", "d"))
    return "".join(c for c in decomposed if not unicodedata.combining(c))


def count_active_members_on_email_domain(
    session: Session, tenant_id: uuid.UUID, domain: str
) -> int:
    """How many active members (in an active company) have an email address, primary or
    an active alias, at this domain (`example.com`, lower case). Channels refuses to block
    a domain its customers write from (DC-82)."""
    suffix = "@" + domain.strip().lower().lstrip("@")
    alias = (
        select(MemberIdentity.member_id)
        .where(
            MemberIdentity.tenant_id == tenant_id,
            MemberIdentity.channel == "email",
            MemberIdentity.status == "active",
            func.lower(MemberIdentity.external_id).endswith(suffix),
        )
        .scalar_subquery()
    )
    query = (
        select(func.count(func.distinct(Member.id)))
        .select_from(Member)
        .join(Company, and_(Company.tenant_id == Member.tenant_id, Company.id == Member.company_id))
        .where(
            Member.tenant_id == tenant_id,
            Member.deactivated_at.is_(None),
            Company.deactivated_at.is_(None),
            or_(func.lower(Member.email).endswith(suffix), Member.id.in_(alias)),
        )
    )
    return session.scalar(query) or 0


def find_deactivated_member_by_identity(
    session: Session, tenant_id: uuid.UUID, channel: str, external_id: str
) -> MemberDetail | None:
    """The sender's member when the address matches but the member or their company is
    deactivated (the same match as `find_member_by_identity`); none otherwise. Channels
    uses it to offer "Reactivate member" on an unknown sender."""
    row = _identity_row(session, tenant_id, channel, external_id)
    if row is None:
        return None
    member, company = row
    if member.deactivated_at or company.deactivated_at:
        return _member_detail(member, company)
    return None


def _identity_row(session: Session, tenant_id: uuid.UUID, channel: str, external_id: str):
    channel, external_id = channel.strip().lower(), external_id.strip()
    members = _members_with_company(tenant_id)
    row = None
    if channel == "email":
        external_id = external_id.lower()
        row = session.execute(members.where(Member.email == external_id)).first()
    if row is None:
        by_identity = members.join(
            MemberIdentity,
            and_(
                MemberIdentity.tenant_id == Member.tenant_id,
                MemberIdentity.member_id == Member.id,
            ),
        ).where(
            MemberIdentity.channel == channel,
            MemberIdentity.external_id == external_id,
            MemberIdentity.status == "active",
        )
        row = session.execute(by_identity).first()
    return row


def get_vehicle(
    session: Session, tenant_id: uuid.UUID, vehicle_id: uuid.UUID
) -> VehicleDetail | None:
    """The vehicle with its member and company, deactivated ones included."""
    row = session.execute(_vehicles_with_owner(tenant_id).where(Vehicle.id == vehicle_id)).first()
    return _vehicle_detail(*row) if row else None


def find_vehicle_by_plate(
    session: Session, tenant_id: uuid.UUID, plate: str
) -> VehicleDetail | None:
    """The active vehicle with this plate, with its member and company, however it is typed."""
    row = session.execute(
        _vehicles_with_owner(tenant_id).where(
            Vehicle.plate == normalize_plate(plate), Vehicle.deactivated_at.is_(None)
        )
    ).first()
    return _vehicle_detail(*row) if row else None


def check_permission(
    session: Session,
    tenant_id: uuid.UUID,
    member_id: uuid.UUID,
    request_type: RequestType,
    vehicle_id: uuid.UUID | None = None,
) -> PermissionResult:
    """Whether the member may ask for this, from the Permissions table in #23. Reads only.

    A vehicle, when given, must be an active one of the member's own company, for every role.
    """
    request_type = RequestType(request_type)
    member = get_member(session, tenant_id, member_id)
    if member is None or member.deactivated_at or member.company.deactivated_at:
        return _denied("member_not_active", "The sender is not an active member.")
    scope = permissions.scope_for(permissions.matrix_for(tenant_id), member.role, request_type)
    if scope == permissions.NONE:
        return _denied("role_not_allowed", "Only a company administrator may ask for this.")
    if vehicle_id is None:
        if scope == permissions.OWN or request_type in permissions.NEEDS_VEHICLE:
            return _denied("vehicle_required", "The request must say which vehicle it is for.")
    else:
        vehicle = get_vehicle(session, tenant_id, vehicle_id)
        if vehicle is None or vehicle.deactivated_at or vehicle.company.id != member.company_id:
            return _denied("vehicle_not_in_company", "This vehicle is not in the member's company.")
        if scope == permissions.OWN and vehicle.member_id != member_id:
            return _denied(
                "not_vehicle_owner",
                "A member may ask only for their own vehicles; "
                "a company administrator may ask for any of the company's vehicles.",
            )
    return PermissionResult(allowed=True, code="allowed")


def get_companies(
    session: Session, tenant_id: uuid.UUID, ids: Iterable[uuid.UUID]
) -> dict[uuid.UUID, CompanyRead]:
    """Companies by id, deactivated ones included; unknown ids are left out."""
    return {
        row.id: CompanyRead.model_validate(row) for row in _by_ids(session, Company, tenant_id, ids)
    }


def get_members(
    session: Session, tenant_id: uuid.UUID, ids: Iterable[uuid.UUID]
) -> dict[uuid.UUID, MemberRead]:
    """Members by id, deactivated ones included; unknown ids are left out."""
    return {
        row.id: MemberRead.model_validate(row) for row in _by_ids(session, Member, tenant_id, ids)
    }


def get_vehicles(
    session: Session, tenant_id: uuid.UUID, ids: Iterable[uuid.UUID]
) -> dict[uuid.UUID, VehicleRead]:
    """Vehicles by id, deactivated ones included; unknown ids are left out."""
    return {
        row.id: VehicleRead.model_validate(row) for row in _by_ids(session, Vehicle, tenant_id, ids)
    }


def _by_ids(session: Session, model, tenant_id: uuid.UUID, ids: Iterable[uuid.UUID]):
    ids = set(ids)
    if not ids:
        return []
    return session.scalars(select(model).where(model.tenant_id == tenant_id, model.id.in_(ids)))


# Staff lists


def list_companies(
    session: Session,
    tenant_id: uuid.UUID,
    *,
    search: str | None = None,
    include_inactive: bool,
    company_id: uuid.UUID | None = None,
) -> list[CompanyListItem]:
    members = (
        select(func.count())
        .where(
            Member.tenant_id == Company.tenant_id,
            Member.company_id == Company.id,
            Member.deactivated_at.is_(None),
        )
        .scalar_subquery()
    )
    vehicles = (
        select(func.count())
        .select_from(Vehicle)
        .join(Member, and_(Member.tenant_id == Vehicle.tenant_id, Member.id == Vehicle.member_id))
        .where(
            Member.tenant_id == Company.tenant_id,
            Member.company_id == Company.id,
            Vehicle.deactivated_at.is_(None),
        )
        .scalar_subquery()
    )
    query = select(Company, members, vehicles).where(Company.tenant_id == tenant_id)
    if company_id:
        query = query.where(Company.id == company_id)
    if not include_inactive:
        query = query.where(Company.deactivated_at.is_(None))
    if search:
        query = query.where(Company.name.ilike(f"%{search.strip()}%"))
    rows = session.execute(query.order_by(func.lower(Company.name)))
    return [
        CompanyListItem.model_validate(
            {
                **CompanyRead.model_validate(company).model_dump(),
                "is_active": company.deactivated_at is None,
                "member_count": member_count,
                "vehicle_count": vehicle_count,
            }
        )
        for company, member_count, vehicle_count in rows
    ]


def list_members(
    session: Session,
    tenant_id: uuid.UUID,
    *,
    company_id: uuid.UUID | None = None,
    search: str | None = None,
    include_inactive: bool,
    member_id: uuid.UUID | None = None,
) -> list[MemberListItem]:
    vehicles = (
        select(func.count())
        .where(
            Vehicle.tenant_id == Member.tenant_id,
            Vehicle.member_id == Member.id,
            Vehicle.deactivated_at.is_(None),
        )
        .scalar_subquery()
    )
    query = (
        select(Member, Company.name, vehicles)
        .join(Company, and_(Company.tenant_id == Member.tenant_id, Company.id == Member.company_id))
        .where(Member.tenant_id == tenant_id)
    )
    if company_id:
        query = query.where(Member.company_id == company_id)
    if member_id:
        query = query.where(Member.id == member_id)
    if not include_inactive:
        query = query.where(Member.deactivated_at.is_(None))
    if search:
        pattern = f"%{search.strip()}%"
        query = query.where(or_(Member.full_name.ilike(pattern), Member.email.ilike(pattern)))
    rows = session.execute(query.order_by(func.lower(Company.name), func.lower(Member.full_name)))
    return [
        MemberListItem.model_validate(
            {
                **MemberRead.model_validate(member).model_dump(),
                "is_active": member.deactivated_at is None,
                "company_name": company_name,
                "vehicle_count": vehicle_count,
            }
        )
        for member, company_name, vehicle_count in rows
    ]


def list_vehicles(
    session: Session,
    tenant_id: uuid.UUID,
    *,
    company_id: uuid.UUID | None = None,
    member_id: uuid.UUID | None = None,
    search: str | None = None,
    include_inactive: bool,
) -> list[VehicleListItem]:
    query = (
        select(Vehicle, Member.full_name, Company.id, Company.name)
        .join(Member, and_(Member.tenant_id == Vehicle.tenant_id, Member.id == Vehicle.member_id))
        .join(Company, and_(Company.tenant_id == Member.tenant_id, Company.id == Member.company_id))
        .where(Vehicle.tenant_id == tenant_id)
    )
    if company_id:
        query = query.where(Member.company_id == company_id)
    if member_id:
        query = query.where(Vehicle.member_id == member_id)
    if not include_inactive:
        query = query.where(Vehicle.deactivated_at.is_(None))
    if search:
        query = query.where(
            or_(
                # autoescape: normalisation keeps % and other characters that are not separators.
                Vehicle.plate.contains(normalize_plate(search), autoescape=True)
                if normalize_plate(search)
                else false(),
                Member.full_name.ilike(f"%{search.strip()}%"),
            )
        )
    rows = session.execute(query.order_by(func.lower(Company.name), Vehicle.plate))
    return [
        VehicleListItem.model_validate(
            {
                **VehicleRead.model_validate(vehicle).model_dump(),
                "is_active": vehicle.deactivated_at is None,
                "member_name": member_name,
                "company_id": company_id_,
                "company_name": company_name,
            }
        )
        for vehicle, member_name, company_id_, company_name in rows
    ]


# Writes. Each one commits and writes an audit entry; staff actions only.

_REQUIRED = {
    "name",
    "full_name",
    "role",
    "plate",
    "vehicle_type",
    "member_id",
    "company_id",
    "is_company_contact",
}


# A Vietnamese tax code (mã số thuế): 10 digits, or 10 digits, "-" and 3 digits for a branch.
_TAX_CODE = re.compile(r"\d{10}(-\d{3})?")


def _check_tax_code(
    session: Session, tenant_id: uuid.UUID, tax_code: str | None, company_id: uuid.UUID | None
) -> None:
    """A tax code being entered or changed (#73): the Vietnamese format, and no other company
    of the tenant (active or deactivated) has it. Codes already saved are not checked again,
    so a company with an old code can still be saved without touching it."""
    if tax_code is None:
        return
    if not _TAX_CODE.fullmatch(tax_code):
        raise BusinessRuleError(
            "The tax code must be 10 digits, or 10 digits, a dash and 3 digits for a branch "
            "(for example 0312345678-001)."
        )
    other = session.scalar(
        select(Company)
        .where(
            Company.tenant_id == tenant_id,
            Company.tax_code == tax_code,
            *([Company.id != company_id] if company_id else []),
        )
        .limit(1)
    )
    if other is not None:
        deactivated = " (deactivated)" if other.deactivated_at else ""
        raise ConflictError(f"This tax code already belongs to {other.name}{deactivated}.")


def create_company(
    session: Session, tenant_id: uuid.UUID, data: CompanyCreate, actor: str
) -> CompanyRead:
    company = _add_company(session, tenant_id, data, actor)
    session.commit()
    return CompanyRead.model_validate(company)


def _add_company(
    session: Session, tenant_id: uuid.UUID, data: CompanyCreate, actor: str
) -> Company:
    """Flush only: the caller commits (the import saves one company at a time)."""
    _check_tax_code(session, tenant_id, data.tax_code, None)
    company = Company(tenant_id=tenant_id, created_by=actor, **data.model_dump())
    session.add(company)
    _save(session, "A company with this name already exists.")
    _audit(session, Action.COMPANY_CREATED, company.id, actor, after=data.model_dump())
    return company


def find_company_by_name(session: Session, tenant_id: uuid.UUID, name: str) -> CompanyRead | None:
    """The company with this name, ignoring case and surrounding spaces, active or not (#23)."""
    company = session.scalar(
        select(Company).where(
            Company.tenant_id == tenant_id,
            func.lower(Company.name) == func.lower(name.strip()),
        )
    )
    return CompanyRead.model_validate(company) if company else None


def _fill_company(
    session: Session, tenant_id: uuid.UUID, company_id: uuid.UUID, fields: dict, actor: str
) -> None:
    """Flush only, for the #79 import: sets the given fields, which the import only sends
    for blank ones. A tax code is checked as in `update_company`."""
    company = _active_company(session, tenant_id, company_id)
    if fields.get("tax_code") and fields["tax_code"] != company.tax_code:
        _check_tax_code(session, tenant_id, fields["tax_code"], company.id)
    before, after = _apply(company, fields)
    _save(session, "A company with this name already exists.")
    _audit_changes(session, Action.COMPANY_UPDATED, company.id, actor, before, after)


def update_company(
    session: Session, tenant_id: uuid.UUID, company_id: uuid.UUID, data: CompanyUpdate, actor: str
) -> CompanyRead:
    company = _get(session, Company, tenant_id, company_id, "Company not found.")
    fields = data.model_dump(exclude_unset=True)
    if company.space_limit_from_leases and any(
        name in fields and fields[name] != getattr(company, name) for name in _LIMIT_FIELDS
    ):
        raise BusinessRuleError(
            "This company's space limits come from its room leases. Change the leases in "
            "Office spaces instead."
        )
    if "tax_code" in fields and fields["tax_code"] != company.tax_code:
        _check_tax_code(session, tenant_id, fields["tax_code"], company.id)
    before, after = _apply(company, fields)
    _save(session, "A company with this name already exists.")
    _audit_changes(session, Action.COMPANY_UPDATED, company.id, actor, before, after)
    session.commit()
    return CompanyRead.model_validate(company)


_LIMIT_FIELDS = ("car_space_limit", "scooter_space_limit")


def set_space_limits_from_leases(
    session: Session,
    tenant_id: uuid.UUID,
    company_id: uuid.UUID,
    *,
    car: int | None,
    scooter: int | None,
    actor: str,
) -> CompanyRead:
    """DC-77, for Office spaces: the company's space limits from its running room leases.

    With `car` and `scooter` set, they become the limits and staff can no longer type them.
    Both None means the company leases no room today: the limits stay as they are and staff
    can change them again. Locks the company row like `get_space_limit(lock=True)`, so an
    allocation counted at the same moment waits. Flushes; the caller commits.
    """
    company = _get(session, Company, tenant_id, company_id, "Company not found.")
    if car is None and scooter is None:
        fields: dict[str, object] = {"space_limit_from_leases": False}
    else:
        fields = {
            "car_space_limit": car or 0,
            "scooter_space_limit": scooter or 0,
            "space_limit_from_leases": True,
        }
    before, after = {}, {}
    for name, value in fields.items():
        if getattr(company, name) != value:
            before[name], after[name] = getattr(company, name), value
            setattr(company, name, value)
    session.flush()
    _audit_changes(session, Action.COMPANY_UPDATED, company.id, actor, before, after)
    return CompanyRead.model_validate(company)


def companies_with_limits_from_leases(session: Session, tenant_id: uuid.UUID) -> set[uuid.UUID]:
    """DC-77: the companies whose space limits Office spaces keeps."""
    return set(
        session.scalars(
            select(Company.id).where(
                Company.tenant_id == tenant_id, Company.space_limit_from_leases.is_(True)
            )
        ).all()
    )


def deactivate_company(
    session: Session, tenant_id: uuid.UUID, company_id: uuid.UUID, reason: str, actor: str
) -> CompanyRead:
    company = _get(session, Company, tenant_id, company_id, "Company not found.")
    active_members = session.scalar(
        select(func.count()).where(
            Member.tenant_id == tenant_id,
            Member.company_id == company_id,
            Member.deactivated_at.is_(None),
        )
    )
    if active_members:
        raise BusinessRuleError(
            f"The company still has {active_members} active member(s). Deactivate them first."
        )
    return _deactivate(session, company, reason, actor, "company", CompanyRead)


def reactivate_company(
    session: Session, tenant_id: uuid.UUID, company_id: uuid.UUID, actor: str
) -> CompanyRead:
    company = _get(session, Company, tenant_id, company_id, "Company not found.")
    # Its members were deactivated before it (`deactivate_company`), so no sender becomes
    # known here; reactivating each member does that.
    return _reactivate(
        session, company, actor, "company", CompanyRead, "A company with this name already exists."
    )


def create_member(
    session: Session, tenant_id: uuid.UUID, data: MemberCreate, actor: str
) -> MemberRead:
    member = _add_member(session, tenant_id, data, actor)
    session.commit()
    return MemberRead.model_validate(member)


def _add_member(session: Session, tenant_id: uuid.UUID, data: MemberCreate, actor: str) -> Member:
    """Flush only: the caller commits."""
    _active_company(session, tenant_id, data.company_id)
    values = data.model_dump()
    if values["email"]:
        values["email"] = values["email"].lower()
    member = Member(tenant_id=tenant_id, created_by=actor, **values)
    session.add(member)
    _save(session, "This email already belongs to another member.")
    _audit(session, Action.MEMBER_CREATED, member.id, actor, after=values)
    _sender_may_be_known(session, tenant_id, "email", member.email, actor)
    return member


def update_member(
    session: Session, tenant_id: uuid.UUID, member_id: uuid.UUID, data: MemberUpdate, actor: str
) -> MemberRead:
    """Moving a member to another company moves their vehicles with them; past Parking
    allocations keep the company they were created with.

    Demoting or moving a company's last administrator needs `confirm_no_administrator`.
    """
    member = _get(session, Member, tenant_id, member_id, "Member not found.")
    moving = data.company_id is not None and data.company_id != member.company_id
    losing_administrator = (
        member.deactivated_at is None
        and member.role == "administrator"
        and (moving or data.role not in (None, "administrator"))
    )
    to_lock = set()
    if losing_administrator:
        to_lock.add(member.company_id)
    if moving:
        to_lock.add(data.company_id)
    # Always in id order, so two opposite moves cannot deadlock.
    for company_id in sorted(to_lock):
        _get(session, Company, tenant_id, company_id, "Company not found.")
    if moving:
        _active_company(session, tenant_id, data.company_id)
    overridden = losing_administrator and _keep_an_administrator(
        session, member, confirmed=data.confirm_no_administrator
    )
    if data.email:
        data.email = data.email.lower()
    before, after = _apply(
        member, data.model_dump(exclude_unset=True, exclude={"confirm_no_administrator"})
    )
    _save(session, "This email already belongs to another member.")
    # A move and a role change each get their own entry, with the old and the new value.
    for field, action in (
        ("company_id", Action.MEMBER_MOVED),
        ("role", Action.MEMBER_ROLE_CHANGED),
    ):
        if field in after:
            new = {field: after.pop(field)}
            if overridden:
                new["confirmed_no_administrator"] = True
            _audit_changes(session, action, member.id, actor, {field: before.pop(field)}, new)
    _audit_changes(session, Action.MEMBER_UPDATED, member.id, actor, before, after)
    if "email" in after:
        _sender_may_be_known(session, tenant_id, "email", member.email, actor)
    session.commit()
    return MemberRead.model_validate(member)


def _fill_member_contact(
    session: Session,
    tenant_id: uuid.UUID,
    member_id: uuid.UUID,
    *,
    email: str | None,
    phone: str | None,
    actor: str,
    job_title: str | None = None,
) -> None:
    """Flush only, for the member imports: fills a blank email, phone or job title, never
    overwrites."""
    member = _active_member(session, tenant_id, member_id)
    fields = {}
    if email and member.email is None:
        fields["email"] = email.lower()
    if phone and member.phone is None:
        fields["phone"] = phone
    if job_title and member.job_title is None:
        fields["job_title"] = job_title
    before, after = _apply(member, fields)
    _save(session, "This email already belongs to another member.")
    _audit_changes(session, Action.MEMBER_UPDATED, member.id, actor, before, after)
    if "email" in after:
        _sender_may_be_known(session, tenant_id, "email", member.email, actor)


def set_member_role(
    session: Session,
    tenant_id: uuid.UUID,
    member_id: uuid.UUID,
    role: Role,
    actor: str,
    *,
    confirm_no_administrator: bool = False,
) -> MemberRead:
    """Change a role; the last administrator's only with staff confirmation."""
    data = MemberUpdate(role=role, confirm_no_administrator=confirm_no_administrator)
    return update_member(session, tenant_id, member_id, data, actor)


def deactivate_member(
    session: Session,
    tenant_id: uuid.UUID,
    member_id: uuid.UUID,
    reason: str,
    actor: str,
    *,
    confirm_no_administrator: bool = False,
) -> MemberRead:
    """Refused while the member has any active vehicle, and for the last administrator
    unless staff confirm.

    CONFIRM(#23, Vy): #23 only refuses for a vehicle with a current allocation, and
    also wants a staff choice for a company's last active member.
    """
    member = _get(session, Member, tenant_id, member_id, "Member not found.")
    active_vehicles = session.scalar(
        select(func.count()).where(
            Vehicle.tenant_id == tenant_id,
            Vehicle.member_id == member_id,
            Vehicle.deactivated_at.is_(None),
        )
    )
    if active_vehicles:
        raise BusinessRuleError(
            f"The member still has {active_vehicles} active vehicle(s). Deactivate them first."
        )
    overridden = False
    if member.deactivated_at is None and member.role == "administrator":
        overridden = _keep_an_administrator(session, member, confirmed=confirm_no_administrator)
    extra = {"confirmed_no_administrator": True} if overridden else None
    return _deactivate(session, member, reason, actor, "member", MemberRead, extra)


def reactivate_member(
    session: Session, tenant_id: uuid.UUID, member_id: uuid.UUID, actor: str
) -> MemberRead:
    member = _get(session, Member, tenant_id, member_id, "Member not found.")
    _active_company(session, tenant_id, member.company_id)
    _member_may_be_known(session, member, actor)
    return _reactivate(
        session,
        member,
        actor,
        "member",
        MemberRead,
        "This email already belongs to another member.",
    )


def create_vehicle(
    session: Session,
    tenant_id: uuid.UUID,
    data: VehicleCreate,
    actor: str,
    *,
    commit: bool = True,
) -> VehicleRead:
    """`commit=False` flushes only, for a caller that owns the transaction (Channels'
    approval creates the vehicle and its allocation together)."""
    vehicle = _add_vehicle(session, tenant_id, data, actor)
    if commit:
        session.commit()
    else:
        session.flush()
    return VehicleRead.model_validate(vehicle)


def _add_vehicle(
    session: Session, tenant_id: uuid.UUID, data: VehicleCreate, actor: str
) -> Vehicle:
    """Flush only: the caller commits."""
    _active_member(session, tenant_id, data.member_id)
    plate_raw = bicycle_reference() if data.bicycle else data.plate
    assert plate_raw is not None  # checked by VehicleCreate
    plate, verified = _checked_plate(plate_raw, data.plate_confirmed)
    _check_bicycle_type(plate, data.vehicle_type)
    vehicle = Vehicle(
        tenant_id=tenant_id,
        created_by=actor,
        member_id=data.member_id,
        plate=plate,
        plate_raw=plate_raw,
        plate_verified=verified,
        vehicle_type=data.vehicle_type,
        brand_model=data.brand_model,
    )
    session.add(vehicle)
    _save_vehicle(session, tenant_id, plate)
    created = {"member_id": data.member_id, "plate": plate, "vehicle_type": data.vehicle_type}
    _audit(session, Action.VEHICLE_CREATED, vehicle.id, actor, after=created)
    return vehicle


def _fill_vehicle_brand(
    session: Session, tenant_id: uuid.UUID, vehicle_id: uuid.UUID, brand_model: str, actor: str
) -> None:
    """Flush only, for the #79 import: fills a blank brand and model, never overwrites."""
    vehicle = _get(session, Vehicle, tenant_id, vehicle_id, "Vehicle not found.")
    if vehicle.brand_model is not None:
        return
    before, after = _apply(vehicle, {"brand_model": brand_model})
    _save(session, "This plate is already registered to an active vehicle.")
    _audit_changes(session, Action.VEHICLE_UPDATED, vehicle.id, actor, before, after)


def update_vehicle(
    session: Session,
    tenant_id: uuid.UUID,
    vehicle_id: uuid.UUID,
    data: VehicleUpdate,
    actor: str,
    *,
    has_active_allocation: bool,
) -> VehicleRead:
    """`has_active_allocation` comes from Parking: an allocated vehicle cannot change type
    (the space's zone is for one type) or owner (that would be a space transfer)."""
    vehicle = _get(session, Vehicle, tenant_id, vehicle_id, "Vehicle not found.")
    if has_active_allocation:
        if data.vehicle_type and data.vehicle_type != vehicle.vehicle_type:
            raise BusinessRuleError("The vehicle has a parking space, so its type cannot change.")
        if data.member_id and data.member_id != vehicle.member_id:
            raise BusinessRuleError("The vehicle has a parking space, so its owner cannot change.")
    if data.member_id and data.member_id != vehicle.member_id:
        _active_member(session, tenant_id, data.member_id)
    fields = data.model_dump(exclude_unset=True, exclude={"plate_confirmed"})
    if "plate" in fields:
        plate_raw = fields["plate"]
        if plate_raw is None:
            raise BusinessRuleError("Plate is missing.")
        fields["plate"], fields["plate_verified"] = _checked_plate(plate_raw, data.plate_confirmed)
        fields["plate_raw"] = plate_raw
    _check_bicycle_type(
        fields.get("plate", vehicle.plate), fields.get("vehicle_type") or vehicle.vehicle_type
    )
    before, after = _apply(vehicle, fields)
    _save_vehicle(session, tenant_id, vehicle.plate)
    if "member_id" in after:
        old_owner, new_owner = before.pop("member_id"), after.pop("member_id")
        _audit_changes(
            session,
            Action.VEHICLE_TRANSFERRED,
            vehicle.id,
            actor,
            {"member_id": old_owner},
            {"member_id": new_owner},
        )
    _audit_changes(session, Action.VEHICLE_UPDATED, vehicle.id, actor, before, after)
    session.commit()
    return VehicleRead.model_validate(vehicle)


def deactivate_vehicle(
    session: Session,
    tenant_id: uuid.UUID,
    vehicle_id: uuid.UUID,
    reason: str,
    actor: str,
    *,
    has_active_allocation: bool,
) -> VehicleRead:
    vehicle = _get(session, Vehicle, tenant_id, vehicle_id, "Vehicle not found.")
    if has_active_allocation:
        raise BusinessRuleError("The vehicle has a parking space. End its allocation first.")
    return _deactivate(session, vehicle, reason, actor, "vehicle", VehicleRead)


def reactivate_vehicle(
    session: Session, tenant_id: uuid.UUID, vehicle_id: uuid.UUID, actor: str
) -> VehicleRead:
    vehicle = _get(session, Vehicle, tenant_id, vehicle_id, "Vehicle not found.")
    _active_member(session, tenant_id, vehicle.member_id)
    plate = vehicle.plate
    try:
        return _reactivate(
            session,
            vehicle,
            actor,
            "vehicle",
            VehicleRead,
            "This plate is already registered to an active vehicle.",
        )
    except ConflictError as exc:
        raise _plate_taken(session, tenant_id, plate) from exc


# Detail panels: notice addresses and member identities (US-19)


def get_company_profile(
    session: Session, tenant_id: uuid.UUID, company_id: uuid.UUID
) -> CompanyProfile:
    """The company with its counts and every notice address, removed ones last."""
    found = list_companies(session, tenant_id, include_inactive=True, company_id=company_id)
    if not found:
        raise NotFoundError("Company not found.")
    emails = session.scalars(
        select(CompanyEmail)
        .where(CompanyEmail.tenant_id == tenant_id, CompanyEmail.company_id == company_id)
        .order_by(CompanyEmail.status, CompanyEmail.created_at, CompanyEmail.email)
    )
    return CompanyProfile(
        **found[0].model_dump(),
        emails=[CompanyEmailRead.model_validate(row) for row in emails],
    )


def get_member_profile(
    session: Session, tenant_id: uuid.UUID, member_id: uuid.UUID
) -> MemberProfile:
    """The member with their company name, vehicle count and every identity, removed last."""
    found = list_members(session, tenant_id, include_inactive=True, member_id=member_id)
    if not found:
        raise NotFoundError("Member not found.")
    return MemberProfile(
        **found[0].model_dump(),
        identities=list_identities(session, tenant_id, member_id, include_removed=True),
    )


def list_identities(
    session: Session, tenant_id: uuid.UUID, member_id: uuid.UUID, *, include_removed: bool = False
) -> list[MemberIdentityRead]:
    """The member's identities on every channel."""
    query = select(MemberIdentity).where(
        MemberIdentity.tenant_id == tenant_id, MemberIdentity.member_id == member_id
    )
    if not include_removed:
        query = query.where(MemberIdentity.status == "active")
    rows = session.scalars(
        query.order_by(MemberIdentity.status, MemberIdentity.channel, MemberIdentity.created_at)
    )
    return [MemberIdentityRead.model_validate(row) for row in rows]


def add_company_email(
    session: Session,
    tenant_id: uuid.UUID,
    company_id: uuid.UUID,
    data: CompanyEmailCreate,
    actor: str,
) -> CompanyEmailRead:
    """A notice address for the company. It is for sending only and never matches a sender."""
    row = _add_company_email(session, tenant_id, company_id, data, actor)
    session.commit()
    return CompanyEmailRead.model_validate(row)


def _add_company_email(
    session: Session,
    tenant_id: uuid.UUID,
    company_id: uuid.UUID,
    data: CompanyEmailCreate,
    actor: str,
) -> CompanyEmail:
    """Flush only: the caller commits (the #79 import adds them with the company)."""
    _active_company(session, tenant_id, company_id)
    row = CompanyEmail(
        tenant_id=tenant_id,
        created_by=actor,
        company_id=company_id,
        email=str(data.email).lower(),
        label=data.label,
    )
    session.add(row)
    _save(session, "The company already has this email address.")
    _audit(
        session,
        Action.COMPANY_EMAIL_ADDED,
        row.id,
        actor,
        after={"company_id": company_id, "email": row.email, "label": row.label},
    )
    return row


def remove_company_email(
    session: Session,
    tenant_id: uuid.UUID,
    company_id: uuid.UUID,
    email_id: uuid.UUID,
    reason: str,
    actor: str,
) -> CompanyEmailRead:
    row = _get(session, CompanyEmail, tenant_id, email_id, "Email address not found.")
    if row.company_id != company_id:
        raise NotFoundError("Email address not found.")
    _remove(session, row, reason, actor, Action.COMPANY_EMAIL_REMOVED)
    return CompanyEmailRead.model_validate(row)


def add_identity(
    session: Session,
    tenant_id: uuid.UUID,
    member_id: uuid.UUID,
    data: MemberIdentityCreate,
    actor: str,
) -> MemberIdentityRead:
    """Link another account the member writes from, recording who verified it.

    Refused when the id is already active on any member, showing who holds it. An email
    is also refused when it is a member's own email, which already matches them.
    """
    member = _active_member(session, tenant_id, member_id)
    external_id = data.external_id
    if data.channel == "email":
        external_id = _checked_email(external_id)
        holder = session.execute(
            _members_with_company(tenant_id).where(Member.email == external_id)
        ).first()
        if holder:
            raise ConflictError(
                "This is already the member's own email."
                if holder[0].id == member.id
                else f"This email belongs to {holder[0].full_name} ({holder[1].name})."
            )
    row = MemberIdentity(
        tenant_id=tenant_id,
        created_by=actor,
        member_id=member_id,
        channel=data.channel,
        external_id=external_id,
        display_name=data.display_name,
        verified_at=datetime.now(UTC),
        verified_by=actor,
    )
    session.add(row)
    try:
        _save(session, "This account is already linked to a member.")
    except ConflictError as exc:
        raise _identity_taken(session, tenant_id, data.channel, external_id) from exc
    _audit(
        session,
        Action.MEMBER_IDENTITY_ADDED,
        row.id,
        actor,
        after={"member_id": member_id, "channel": data.channel},
    )
    _sender_may_be_known(session, tenant_id, data.channel, external_id, actor)
    session.commit()
    return MemberIdentityRead.model_validate(row)


def remove_identity(
    session: Session,
    tenant_id: uuid.UUID,
    member_id: uuid.UUID,
    identity_id: uuid.UUID,
    reason: str,
    actor: str,
) -> MemberIdentityRead:
    """Marks it removed: messages from it no longer match the member. The audit keeps it."""
    row = _get(session, MemberIdentity, tenant_id, identity_id, "Identity not found.")
    if row.member_id != member_id:
        raise NotFoundError("Identity not found.")
    _remove(session, row, reason, actor, Action.MEMBER_IDENTITY_REMOVED)
    return MemberIdentityRead.model_validate(row)


def _remove(session: Session, row, reason: str, actor: str, action: Action) -> None:
    if row.status == "removed":
        raise BusinessRuleError("Already removed.")
    row.status = "removed"
    row.deactivated_at = datetime.now(UTC)
    row.deactivated_reason = reason
    session.flush()
    _audit(
        session,
        action,
        row.id,
        actor,
        before={"status": "active"},
        after={"status": "removed"},
        reason=reason,
    )
    session.commit()


def _checked_email(value: str) -> str:
    try:
        return str(TypeAdapter(EmailStr).validate_python(value)).lower()
    except ValidationError as exc:
        raise BusinessRuleError("The email address is not valid.") from exc


def _identity_taken(
    session: Session, tenant_id: uuid.UUID, channel: str, external_id: str
) -> ConflictError:
    """The duplicate-identity refusal, showing staff who holds it (spec: add_identity)."""
    holder = session.execute(
        _members_with_company(tenant_id)
        .join(
            MemberIdentity,
            and_(
                MemberIdentity.tenant_id == Member.tenant_id,
                MemberIdentity.member_id == Member.id,
            ),
        )
        .where(
            MemberIdentity.channel == channel,
            MemberIdentity.external_id == external_id,
            MemberIdentity.status == "active",
        )
    ).first()
    if holder is None:
        return ConflictError("This account is already linked to a member.")
    member, company = holder
    return ConflictError(f"This account is already linked to {member.full_name} ({company.name}).")


# Helpers


def _members_with_company(tenant_id: uuid.UUID):
    return (
        select(Member, Company)
        .join(Company, and_(Company.tenant_id == Member.tenant_id, Company.id == Member.company_id))
        .where(Member.tenant_id == tenant_id)
    )


def _vehicles_with_owner(tenant_id: uuid.UUID):
    return (
        select(Vehicle, Member, Company)
        .join(Member, and_(Member.tenant_id == Vehicle.tenant_id, Member.id == Vehicle.member_id))
        .join(Company, and_(Company.tenant_id == Member.tenant_id, Company.id == Member.company_id))
        .where(Vehicle.tenant_id == tenant_id)
    )


def _member_detail(member: Member, company: Company) -> MemberDetail:
    return MemberDetail(
        **MemberRead.model_validate(member).model_dump(),
        company=CompanyRead.model_validate(company),
    )


def _vehicle_detail(vehicle: Vehicle, member: Member, company: Company) -> VehicleDetail:
    return VehicleDetail(
        **VehicleRead.model_validate(vehicle).model_dump(),
        member=MemberRead.model_validate(member),
        company=CompanyRead.model_validate(company),
    )


def _denied(code: str, reason: str) -> PermissionResult:
    return PermissionResult(allowed=False, code=code, reason=reason)


def _keep_an_administrator(session: Session, member: Member, *, confirmed: bool) -> bool:
    """Refuse taking away an active company's last administrator unless staff confirm.

    Returns whether the confirmation was needed. The company row is locked first, so two
    administrators cannot both step down at the same moment, each counting the other.
    """
    company = _get(session, Company, member.tenant_id, member.company_id, "Company not found.")
    if company.deactivated_at is not None:
        return False
    others = session.scalar(
        select(func.count()).where(
            Member.tenant_id == member.tenant_id,
            Member.company_id == member.company_id,
            Member.id != member.id,
            Member.role == "administrator",
            Member.deactivated_at.is_(None),
        )
    )
    if others:
        return False
    if not confirmed:
        raise ConfirmationRequiredError(
            "This is the company's last administrator. Confirm to continue anyway."
        )
    return True


def _audit(
    session: Session,
    action: Action,
    entity_id: uuid.UUID,
    actor: str,
    *,
    before: dict | None = None,
    after: dict | None = None,
    reason: str | None = None,
) -> None:
    def as_json(values: dict | None) -> dict | None:
        if values is None:
            return None
        return {k: str(v) if isinstance(v, uuid.UUID) else v for k, v in values.items()}

    audit(
        session,
        action,
        entity_type=action.split(".")[1],
        entity_id=entity_id,
        actor=Actor.system() if actor == "system" else Actor.staff(actor),
        before=as_json(before),
        after=as_json(after),
        reason=reason,
    )


def _audit_changes(
    session: Session, action: Action, entity_id: uuid.UUID, actor: str, before: dict, after: dict
) -> None:
    if after:
        _audit(session, action, entity_id, actor, before=before, after=after)


def _get(session: Session, model, tenant_id: uuid.UUID, row_id: uuid.UUID, missing: str):
    row = session.scalar(
        select(model).where(model.tenant_id == tenant_id, model.id == row_id).with_for_update()
    )
    if row is None:
        raise NotFoundError(missing)
    return row


def _active_company(session: Session, tenant_id: uuid.UUID, company_id: uuid.UUID) -> Company:
    company = _get(session, Company, tenant_id, company_id, "Company not found.")
    if company.deactivated_at is not None:
        raise BusinessRuleError("The company is deactivated.")
    return company


def _active_member(session: Session, tenant_id: uuid.UUID, member_id: uuid.UUID) -> Member:
    member = _get(session, Member, tenant_id, member_id, "Member not found.")
    if member.deactivated_at is not None:
        raise BusinessRuleError("The member is deactivated.")
    return member


def _checked_plate(raw: str, confirmed: bool) -> tuple[str, bool]:
    plate = normalize_plate(raw)
    if not plate:
        raise BusinessRuleError("The plate is not valid.")
    valid = check_plate_format(plate)
    if not valid and not confirmed:
        # Confirmable, not a hard refusal: staff may keep an unusual-but-correct plate. Raising
        # ConfirmationRequiredError sends `code: confirmation_required`, so the add/edit-vehicle
        # UI shows its "Save as unverified" dialog instead of a dead-end error toast (DC-51/E4).
        raise ConfirmationRequiredError(
            "The plate is not in the Vietnamese format (for example 51A-123.45). "
            "If it is correct as typed, confirm to save it."
        )
    # A confirmed unusual plate is kept but stays unverified (spec #23).
    return plate, valid


def _check_bicycle_type(plate: str, vehicle_type: str) -> None:
    if is_bicycle_reference(plate) and vehicle_type != "scooter":
        raise BusinessRuleError("A bicycle uses a scooter space. For a car, enter its plate.")


def _apply(row, fields: dict[str, object]) -> tuple[dict[str, object], dict[str, object]]:
    """Set the fields; returns the old and new values of those that changed."""
    before, after = {}, {}
    for name, value in fields.items():
        if value is None and name in _REQUIRED:
            raise BusinessRuleError(f"{name.replace('_', ' ').capitalize()} must not be empty.")
        old = getattr(row, name)
        if old != value:
            setattr(row, name, value)
            before[name], after[name] = old, value
    return before, after


def _save(session: Session, duplicate_message: str) -> None:
    try:
        session.flush()
    except IntegrityError as exc:
        # Inside a savepoint (the #79 import saves each row in one) only that row is undone,
        # by the savepoint itself: rolling back here would drop the caller's earlier rows.
        if not session.in_nested_transaction():
            session.rollback()
        if "unique" in str(exc.orig).lower() or "duplicate" in str(exc.orig).lower():
            raise ConflictError(duplicate_message) from exc
        raise


def _save_vehicle(session: Session, tenant_id: uuid.UUID, plate: str) -> None:
    try:
        _save(session, "This plate is already registered to an active vehicle.")
    except ConflictError as exc:
        raise _plate_taken(session, tenant_id, plate) from exc


def _plate_taken(session: Session, tenant_id: uuid.UUID, plate: str) -> ConflictError:
    """The duplicate-plate refusal, showing staff who holds the plate (#23)."""
    message = "This plate is already registered to an active vehicle."
    if holder := find_vehicle_by_plate(session, tenant_id, plate):
        message += f" Owner: {holder.member.full_name} ({holder.company.name})."
    return ConflictError(message)


def _deactivate(
    session: Session, row, reason: str, actor: str, entity: str, schema, extra: dict | None = None
):
    if row.deactivated_at is not None:
        raise BusinessRuleError("Already deactivated.")
    row.deactivated_at = datetime.now(UTC)
    row.deactivated_reason = reason
    session.flush()
    _audit(
        session,
        Action(f"directory.{entity}.deactivated"),
        row.id,
        actor,
        before={"active": True},
        after={"active": False, **(extra or {})},
        reason=reason,
    )
    session.commit()
    return schema.model_validate(row)


def _reactivate(session: Session, row, actor: str, entity: str, schema, duplicate: str):
    if row.deactivated_at is None:
        raise BusinessRuleError("Already active.")
    row.deactivated_at = None
    row.deactivated_reason = None
    _save(session, duplicate)
    _audit(
        session,
        Action(f"directory.{entity}.reactivated"),
        row.id,
        actor,
        before={"active": False},
        after={"active": True},
    )
    session.commit()
    return schema.model_validate(row)
