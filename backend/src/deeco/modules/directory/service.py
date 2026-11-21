"""Public Directory functions. Other modules call these; they never query Directory tables."""

import re
import uuid
from collections.abc import Iterable
from datetime import UTC, datetime

from pydantic import BaseModel
from sqlalchemy import and_, false, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from deeco.core import audit
from deeco.core.exceptions import BusinessRuleError, ConflictError, NotFoundError
from deeco.modules.directory.models import Company, Member, Vehicle
from deeco.modules.directory.schemas import (
    CompanyCreate,
    CompanyListItem,
    CompanyRead,
    CompanyUpdate,
    MemberCreate,
    MemberListItem,
    MemberRead,
    MemberUpdate,
    VehicleCreate,
    VehicleListItem,
    VehicleRead,
    VehicleUpdate,
)

# Two province digits, one or two series letters, then 4-6 digits (scooters carry a series
# digit before the number): 51A-123.45 -> 51A12345, 59-B1 234.56 -> 59B123456.
_PLATE_FORMAT = re.compile(r"^[0-9]{2}[A-Z]{1,2}[0-9]{4,6}$")


def normalise_plate(raw: str) -> str:
    """Upper-case and drop spaces, dots and dashes: the form plates are stored and matched in."""
    return re.sub(r"[^0-9A-Z]", "", raw.upper())


def is_valid_plate(plate: str) -> bool:
    """Whether a normalised plate matches the Vietnamese format."""
    return bool(_PLATE_FORMAT.match(plate))


def get_company(
    session: Session, tenant_id: uuid.UUID, company_id: uuid.UUID
) -> CompanyRead | None:
    return get_companies(session, tenant_id, [company_id]).get(company_id)


def find_member_by_email(session: Session, tenant_id: uuid.UUID, email: str) -> MemberRead | None:
    """The active member with this email, ignoring case and surrounding spaces."""
    member = session.scalar(
        select(Member).where(
            Member.tenant_id == tenant_id,
            Member.email == email.strip().lower(),
            Member.deactivated_at.is_(None),
        )
    )
    return MemberRead.model_validate(member) if member else None


def find_vehicle_by_plate(session: Session, tenant_id: uuid.UUID, plate: str) -> VehicleRead | None:
    """The active vehicle with this plate, however it is spaced or punctuated."""
    vehicle = session.scalar(
        select(Vehicle).where(
            Vehicle.tenant_id == tenant_id,
            Vehicle.plate == normalise_plate(plate),
            Vehicle.deactivated_at.is_(None),
        )
    )
    return VehicleRead.model_validate(vehicle) if vehicle else None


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
    session: Session, tenant_id: uuid.UUID, *, search: str | None = None, include_inactive: bool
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
                Vehicle.plate.contains(normalise_plate(search))
                if normalise_plate(search)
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
    "email",
    "role",
    "plate",
    "vehicle_type",
    "member_id",
    "company_id",
    "is_company_contact",
}


def create_company(
    session: Session, tenant_id: uuid.UUID, data: CompanyCreate, actor: str
) -> CompanyRead:
    company = Company(tenant_id=tenant_id, created_by=actor, **data.model_dump())
    session.add(company)
    _save(session, "Tên công ty đã tồn tại.")
    audit.record(
        tenant_id=tenant_id,
        actor=actor,
        action="create",
        entity="company",
        entity_id=company.id,
        changes=data.model_dump(),
    )
    session.commit()
    return CompanyRead.model_validate(company)


def update_company(
    session: Session, tenant_id: uuid.UUID, company_id: uuid.UUID, data: CompanyUpdate, actor: str
) -> CompanyRead:
    company = _get(session, Company, tenant_id, company_id, "Không tìm thấy công ty.")
    changes = _apply(company, data)
    _save(session, "Tên công ty đã tồn tại.")
    audit.record(
        tenant_id=tenant_id,
        actor=actor,
        action="update",
        entity="company",
        entity_id=company.id,
        changes=changes,
    )
    session.commit()
    return CompanyRead.model_validate(company)


def deactivate_company(
    session: Session, tenant_id: uuid.UUID, company_id: uuid.UUID, reason: str, actor: str
) -> CompanyRead:
    company = _get(session, Company, tenant_id, company_id, "Không tìm thấy công ty.")
    active_members = session.scalar(
        select(func.count()).where(
            Member.tenant_id == tenant_id,
            Member.company_id == company_id,
            Member.deactivated_at.is_(None),
        )
    )
    if active_members:
        raise BusinessRuleError(
            f"Công ty còn {active_members} thành viên đang hoạt động; ngưng dùng họ trước."
        )
    return _deactivate(session, company, reason, actor, "company", CompanyRead)


def reactivate_company(
    session: Session, tenant_id: uuid.UUID, company_id: uuid.UUID, actor: str
) -> CompanyRead:
    company = _get(session, Company, tenant_id, company_id, "Không tìm thấy công ty.")
    return _reactivate(session, company, actor, "company", CompanyRead, "Tên công ty đã tồn tại.")


def create_member(
    session: Session, tenant_id: uuid.UUID, data: MemberCreate, actor: str
) -> MemberRead:
    _active_company(session, tenant_id, data.company_id)
    values = data.model_dump()
    values["email"] = values["email"].lower()
    member = Member(tenant_id=tenant_id, created_by=actor, **values)
    session.add(member)
    _save(session, "Email này đã thuộc về một thành viên khác.")
    audit.record(
        tenant_id=tenant_id,
        actor=actor,
        action="create",
        entity="member",
        entity_id=member.id,
        changes=values,
    )
    session.commit()
    return MemberRead.model_validate(member)


def update_member(
    session: Session, tenant_id: uuid.UUID, member_id: uuid.UUID, data: MemberUpdate, actor: str
) -> MemberRead:
    """Moving a member to another company moves their vehicles with them; past Parking
    allocations keep the company they were created with."""
    member = _get(session, Member, tenant_id, member_id, "Không tìm thấy thành viên.")
    if data.company_id and data.company_id != member.company_id:
        _active_company(session, tenant_id, data.company_id)
    if data.email:
        data.email = data.email.lower()
    changes = _apply(member, data)
    _save(session, "Email này đã thuộc về một thành viên khác.")
    audit.record(
        tenant_id=tenant_id,
        actor=actor,
        action="update",
        entity="member",
        entity_id=member.id,
        changes=changes,
    )
    session.commit()
    return MemberRead.model_validate(member)


def deactivate_member(
    session: Session, tenant_id: uuid.UUID, member_id: uuid.UUID, reason: str, actor: str
) -> MemberRead:
    member = _get(session, Member, tenant_id, member_id, "Không tìm thấy thành viên.")
    active_vehicles = session.scalar(
        select(func.count()).where(
            Vehicle.tenant_id == tenant_id,
            Vehicle.member_id == member_id,
            Vehicle.deactivated_at.is_(None),
        )
    )
    if active_vehicles:
        raise BusinessRuleError(
            f"Thành viên còn {active_vehicles} xe đang hoạt động; ngưng dùng xe trước."
        )
    return _deactivate(session, member, reason, actor, "member", MemberRead)


def reactivate_member(
    session: Session, tenant_id: uuid.UUID, member_id: uuid.UUID, actor: str
) -> MemberRead:
    member = _get(session, Member, tenant_id, member_id, "Không tìm thấy thành viên.")
    _active_company(session, tenant_id, member.company_id)
    return _reactivate(session, member, actor, "member", MemberRead, "Email đã được dùng.")


def create_vehicle(
    session: Session, tenant_id: uuid.UUID, data: VehicleCreate, actor: str
) -> VehicleRead:
    _active_member(session, tenant_id, data.member_id)
    plate, verified = _checked_plate(data.plate, data.plate_confirmed)
    vehicle = Vehicle(
        tenant_id=tenant_id,
        created_by=actor,
        member_id=data.member_id,
        plate=plate,
        plate_raw=data.plate,
        plate_verified=verified,
        vehicle_type=data.vehicle_type,
        brand_model=data.brand_model,
    )
    session.add(vehicle)
    _save(session, "Biển số này đã được đăng ký cho một xe đang hoạt động.")
    audit.record(
        tenant_id=tenant_id,
        actor=actor,
        action="create",
        entity="vehicle",
        entity_id=vehicle.id,
        changes={"member_id": data.member_id, "plate": "…"},
    )
    session.commit()
    return VehicleRead.model_validate(vehicle)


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
    vehicle = _get(session, Vehicle, tenant_id, vehicle_id, "Không tìm thấy xe.")
    if has_active_allocation:
        if data.vehicle_type and data.vehicle_type != vehicle.vehicle_type:
            raise BusinessRuleError("Xe đang có chỗ đậu nên không đổi được loại xe.")
        if data.member_id and data.member_id != vehicle.member_id:
            raise BusinessRuleError("Xe đang có chỗ đậu nên không đổi được chủ xe.")
    if data.member_id and data.member_id != vehicle.member_id:
        _active_member(session, tenant_id, data.member_id)
    fields = data.model_dump(exclude_unset=True, exclude={"plate_confirmed"})
    if "plate" in fields:
        plate_raw = fields.pop("plate")
        if plate_raw is None:
            raise BusinessRuleError("Biển số không được để trống.")
        vehicle.plate, vehicle.plate_verified = _checked_plate(plate_raw, data.plate_confirmed)
        vehicle.plate_raw = plate_raw
    changes = _apply(vehicle, VehicleUpdate.model_construct(**fields), fields)
    _save(session, "Biển số này đã được đăng ký cho một xe đang hoạt động.")
    audit.record(
        tenant_id=tenant_id,
        actor=actor,
        action="update",
        entity="vehicle",
        entity_id=vehicle.id,
        changes=changes,
    )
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
    vehicle = _get(session, Vehicle, tenant_id, vehicle_id, "Không tìm thấy xe.")
    if has_active_allocation:
        raise BusinessRuleError("Xe đang có chỗ đậu; kết thúc đăng ký đậu xe trước.")
    return _deactivate(session, vehicle, reason, actor, "vehicle", VehicleRead)


def reactivate_vehicle(
    session: Session, tenant_id: uuid.UUID, vehicle_id: uuid.UUID, actor: str
) -> VehicleRead:
    vehicle = _get(session, Vehicle, tenant_id, vehicle_id, "Không tìm thấy xe.")
    _active_member(session, tenant_id, vehicle.member_id)
    return _reactivate(
        session,
        vehicle,
        actor,
        "vehicle",
        VehicleRead,
        "Biển số này đã được đăng ký cho một xe đang hoạt động.",
    )


# Helpers


def _get(session: Session, model, tenant_id: uuid.UUID, row_id: uuid.UUID, missing: str):
    row = session.scalar(
        select(model).where(model.tenant_id == tenant_id, model.id == row_id).with_for_update()
    )
    if row is None:
        raise NotFoundError(missing)
    return row


def _active_company(session: Session, tenant_id: uuid.UUID, company_id: uuid.UUID) -> Company:
    company = _get(session, Company, tenant_id, company_id, "Không tìm thấy công ty.")
    if company.deactivated_at is not None:
        raise BusinessRuleError("Công ty đã ngưng dùng.")
    return company


def _active_member(session: Session, tenant_id: uuid.UUID, member_id: uuid.UUID) -> Member:
    member = _get(session, Member, tenant_id, member_id, "Không tìm thấy thành viên.")
    if member.deactivated_at is not None:
        raise BusinessRuleError("Thành viên đã ngưng dùng.")
    return member


def _checked_plate(raw: str, confirmed: bool) -> tuple[str, bool]:
    plate = normalise_plate(raw)
    if not plate:
        raise BusinessRuleError("Biển số không hợp lệ.")
    valid = is_valid_plate(plate)
    if not valid and not confirmed:
        raise BusinessRuleError(
            "Biển số không đúng định dạng Việt Nam (ví dụ 51A-123.45). "
            "Nếu biển số đúng là như vậy, hãy xác nhận để lưu."
        )
    # A confirmed unusual plate is kept but stays unverified (spec #23).
    return plate, valid


def _apply(row, data: BaseModel, fields: dict | None = None) -> dict[str, object]:
    fields = data.model_dump(exclude_unset=True) if fields is None else fields
    changes = {}
    for name, value in fields.items():
        if value is None and name in _REQUIRED:
            raise BusinessRuleError(f"Trường {name} không được để trống.")
        if getattr(row, name) != value:
            setattr(row, name, value)
            changes[name] = value
    return changes


def _save(session: Session, duplicate_message: str) -> None:
    try:
        session.flush()
    except IntegrityError as exc:
        session.rollback()
        if "unique" in str(exc.orig).lower() or "duplicate" in str(exc.orig).lower():
            raise ConflictError(duplicate_message) from exc
        raise


def _deactivate(session: Session, row, reason: str, actor: str, entity: str, schema):
    if row.deactivated_at is not None:
        raise BusinessRuleError("Đã ngưng dùng từ trước.")
    row.deactivated_at = datetime.now(UTC)
    row.deactivated_reason = reason
    session.flush()
    audit.record(
        tenant_id=row.tenant_id,
        actor=actor,
        action="deactivate",
        entity=entity,
        entity_id=row.id,
        changes={"deactivated_reason": reason},
    )
    session.commit()
    return schema.model_validate(row)


def _reactivate(session: Session, row, actor: str, entity: str, schema, duplicate: str):
    if row.deactivated_at is None:
        raise BusinessRuleError("Đang hoạt động, không cần dùng lại.")
    row.deactivated_at = None
    row.deactivated_reason = None
    _save(session, duplicate)
    audit.record(
        tenant_id=row.tenant_id, actor=actor, action="reactivate", entity=entity, entity_id=row.id
    )
    session.commit()
    return schema.model_validate(row)
