import uuid
from typing import Annotated

from fastapi import APIRouter, File, Query, UploadFile, status

from deeco.core.database import SessionDep
from deeco.core.tenancy import STAFF_ACTOR, TenantIdDep
from deeco.modules.directory import member_list, parking_list, service
from deeco.modules.directory.schemas import (
    CompanyCreate,
    CompanyEmailCreate,
    CompanyEmailRead,
    CompanyListItem,
    CompanyProfile,
    CompanyRead,
    CompanyUpdate,
    Deactivate,
    ImportReport,
    MemberCreate,
    MemberDeactivate,
    MemberIdentityCreate,
    MemberIdentityRead,
    MemberImportReport,
    MemberListItem,
    MemberProfile,
    MemberRead,
    MemberUpdate,
    Remove,
    VehicleCreate,
    VehicleListItem,
    VehicleRead,
    VehicleUpdate,
)
from deeco.modules.parking import service as parking

router = APIRouter(prefix="/directory", tags=["directory"])

Search = Annotated[str | None, Query(max_length=100)]


# Companies


@router.get("/companies")
def list_companies(
    tenant_id: TenantIdDep,
    session: SessionDep,
    search: Search = None,
    include_inactive: bool = False,
) -> list[CompanyListItem]:
    return service.list_companies(
        session, tenant_id, search=search, include_inactive=include_inactive
    )


@router.get("/companies/{company_id}")
def get_company(
    company_id: uuid.UUID, tenant_id: TenantIdDep, session: SessionDep
) -> CompanyProfile:
    return service.get_company_profile(session, tenant_id, company_id)


@router.post("/companies/{company_id}/emails", status_code=status.HTTP_201_CREATED)
def add_company_email(
    company_id: uuid.UUID, data: CompanyEmailCreate, tenant_id: TenantIdDep, session: SessionDep
) -> CompanyEmailRead:
    return service.add_company_email(session, tenant_id, company_id, data, STAFF_ACTOR)


@router.post("/companies/{company_id}/emails/{email_id}/remove")
def remove_company_email(
    company_id: uuid.UUID,
    email_id: uuid.UUID,
    data: Remove,
    tenant_id: TenantIdDep,
    session: SessionDep,
) -> CompanyEmailRead:
    return service.remove_company_email(
        session, tenant_id, company_id, email_id, data.reason, STAFF_ACTOR
    )


@router.post("/companies", status_code=status.HTTP_201_CREATED)
def create_company(data: CompanyCreate, tenant_id: TenantIdDep, session: SessionDep) -> CompanyRead:
    return service.create_company(session, tenant_id, data, STAFF_ACTOR)


@router.patch("/companies/{company_id}")
def update_company(
    company_id: uuid.UUID, data: CompanyUpdate, tenant_id: TenantIdDep, session: SessionDep
) -> CompanyRead:
    return service.update_company(session, tenant_id, company_id, data, STAFF_ACTOR)


@router.post("/companies/{company_id}/deactivate")
def deactivate_company(
    company_id: uuid.UUID, data: Deactivate, tenant_id: TenantIdDep, session: SessionDep
) -> CompanyRead:
    return service.deactivate_company(session, tenant_id, company_id, data.reason, STAFF_ACTOR)


@router.post("/companies/{company_id}/reactivate")
def reactivate_company(
    company_id: uuid.UUID, tenant_id: TenantIdDep, session: SessionDep
) -> CompanyRead:
    return service.reactivate_company(session, tenant_id, company_id, STAFF_ACTOR)


# Members


@router.get("/members")
def list_members(
    tenant_id: TenantIdDep,
    session: SessionDep,
    company_id: uuid.UUID | None = None,
    search: Search = None,
    include_inactive: bool = False,
) -> list[MemberListItem]:
    return service.list_members(
        session, tenant_id, company_id=company_id, search=search, include_inactive=include_inactive
    )


@router.get("/members/{member_id}")
def get_member(member_id: uuid.UUID, tenant_id: TenantIdDep, session: SessionDep) -> MemberProfile:
    return service.get_member_profile(session, tenant_id, member_id)


@router.post("/members/{member_id}/identities", status_code=status.HTTP_201_CREATED)
def add_identity(
    member_id: uuid.UUID, data: MemberIdentityCreate, tenant_id: TenantIdDep, session: SessionDep
) -> MemberIdentityRead:
    return service.add_identity(session, tenant_id, member_id, data, STAFF_ACTOR)


@router.post("/members/{member_id}/identities/{identity_id}/remove")
def remove_identity(
    member_id: uuid.UUID,
    identity_id: uuid.UUID,
    data: Remove,
    tenant_id: TenantIdDep,
    session: SessionDep,
) -> MemberIdentityRead:
    return service.remove_identity(
        session, tenant_id, member_id, identity_id, data.reason, STAFF_ACTOR
    )


@router.post("/members", status_code=status.HTTP_201_CREATED)
def create_member(data: MemberCreate, tenant_id: TenantIdDep, session: SessionDep) -> MemberRead:
    return service.create_member(session, tenant_id, data, STAFF_ACTOR)


@router.patch("/members/{member_id}")
def update_member(
    member_id: uuid.UUID, data: MemberUpdate, tenant_id: TenantIdDep, session: SessionDep
) -> MemberRead:
    return service.update_member(session, tenant_id, member_id, data, STAFF_ACTOR)


@router.post("/members/{member_id}/deactivate")
def deactivate_member(
    member_id: uuid.UUID, data: MemberDeactivate, tenant_id: TenantIdDep, session: SessionDep
) -> MemberRead:
    return service.deactivate_member(
        session,
        tenant_id,
        member_id,
        data.reason,
        STAFF_ACTOR,
        confirm_no_administrator=data.confirm_no_administrator,
    )


@router.post("/members/{member_id}/reactivate")
def reactivate_member(
    member_id: uuid.UUID, tenant_id: TenantIdDep, session: SessionDep
) -> MemberRead:
    return service.reactivate_member(session, tenant_id, member_id, STAFF_ACTOR)


# Vehicles


@router.get("/vehicles")
def list_vehicles(
    tenant_id: TenantIdDep,
    session: SessionDep,
    company_id: uuid.UUID | None = None,
    member_id: uuid.UUID | None = None,
    search: Search = None,
    include_inactive: bool = False,
) -> list[VehicleListItem]:
    return service.list_vehicles(
        session,
        tenant_id,
        company_id=company_id,
        member_id=member_id,
        search=search,
        include_inactive=include_inactive,
    )


@router.post("/vehicles", status_code=status.HTTP_201_CREATED)
def create_vehicle(data: VehicleCreate, tenant_id: TenantIdDep, session: SessionDep) -> VehicleRead:
    return service.create_vehicle(session, tenant_id, data, STAFF_ACTOR)


# The vehicle rules below need Parking's view of the vehicle. Directory's service cannot
# import Parking (Parking reads Directory), so the router asks Parking and passes the answer.


@router.patch("/vehicles/{vehicle_id}")
def update_vehicle(
    vehicle_id: uuid.UUID, data: VehicleUpdate, tenant_id: TenantIdDep, session: SessionDep
) -> VehicleRead:
    allocated = parking.has_active_allocation(session, tenant_id, vehicle_id)
    return service.update_vehicle(
        session, tenant_id, vehicle_id, data, STAFF_ACTOR, has_active_allocation=allocated
    )


@router.post("/vehicles/{vehicle_id}/deactivate")
def deactivate_vehicle(
    vehicle_id: uuid.UUID, data: Deactivate, tenant_id: TenantIdDep, session: SessionDep
) -> VehicleRead:
    allocated = parking.has_active_allocation(session, tenant_id, vehicle_id)
    return service.deactivate_vehicle(
        session, tenant_id, vehicle_id, data.reason, STAFF_ACTOR, has_active_allocation=allocated
    )


@router.post("/vehicles/{vehicle_id}/reactivate")
def reactivate_vehicle(
    vehicle_id: uuid.UUID, tenant_id: TenantIdDep, session: SessionDep
) -> VehicleRead:
    return service.reactivate_vehicle(session, tenant_id, vehicle_id, STAFF_ACTOR)


# Monthly parking list import (#26)


@router.post("/import/parking-list")
def import_parking_list(
    file: Annotated[UploadFile, File(description="The monthly parking list (.xlsx)")],
    tenant_id: TenantIdDep,
    session: SessionDep,
    dry_run: bool = True,
) -> ImportReport:
    """Check the list and report per row; with `dry_run=false`, also load the companies
    that have no errors. A dry run is the default, so nothing is saved by mistake."""
    # One byte over the limit is enough for the importer to refuse the file.
    content = file.file.read(parking_list.MAX_BYTES + 1)
    return parking_list.import_parking_list(
        session, tenant_id, content, dry_run=dry_run, actor=STAFF_ACTOR
    )


@router.post("/import/member-list")
def import_member_list(
    file: Annotated[UploadFile, File(description="The member list (.xlsx)")],
    tenant_id: TenantIdDep,
    session: SessionDep,
    dry_run: bool = True,
) -> MemberImportReport:
    """Check the list and report per row; with `dry_run=false`, also load every row without
    an error. A dry run is the default, so nothing is saved by mistake."""
    content = file.file.read(member_list.MAX_BYTES + 1)
    return member_list.import_member_list(
        session, tenant_id, content, dry_run=dry_run, actor=STAFF_ACTOR
    )
