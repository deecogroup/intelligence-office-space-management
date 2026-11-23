import uuid
from datetime import date
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Response, status

from deeco.core.database import SessionDep
from deeco.core.tenancy import STAFF_ACTOR, TenantIdDep
from deeco.modules.parking import service
from deeco.modules.parking.schemas import (
    AllocationCreate,
    AllocationEnd,
    AllocationUpdate,
    AllocationVoid,
    Availability,
    CardStock,
    CompanyVehicles,
    ParkedVehicle,
    VehicleType,
)

router = APIRouter(prefix="/parking", tags=["parking"])
_today = service.tenant_today


def _period(on_date: date | None, to_date: date | None) -> tuple[date, date | None]:
    start = on_date or _today()
    if to_date is not None and to_date < start:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "to_date must be on or after on_date"
        )
    return start, to_date


@router.get("/vehicles")
def list_vehicles(
    tenant_id: TenantIdDep,
    session: SessionDep,
    company_id: uuid.UUID | None = None,
    on_date: date | None = None,
    to_date: date | None = None,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> list[ParkedVehicle]:
    """Vehicles holding a space between `on_date` (default today) and `to_date` (open when
    not given), optionally for one company."""
    start, end = _period(on_date, to_date)
    return service.list_vehicles(
        session,
        tenant_id,
        on_date=start,
        to_date=end,
        company_id=company_id,
        offset=offset,
        limit=limit,
    )


@router.get("/companies")
def list_companies(
    tenant_id: TenantIdDep,
    session: SessionDep,
    on_date: date | None = None,
    to_date: date | None = None,
) -> list[CompanyVehicles]:
    """Companies with vehicles holding a space in the period, with their counts."""
    start, end = _period(on_date, to_date)
    return service.list_companies(session, tenant_id, on_date=start, to_date=end)


@router.get("/availability")
def check_availability(
    tenant_id: TenantIdDep,
    session: SessionDep,
    vehicle_type: VehicleType,
    start_date: date | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 10,
) -> Availability:
    """Spaces free for the vehicle type from `start_date` (default today) onwards."""
    return service.check_availability(
        session, tenant_id, vehicle_type, start_date or _today(), limit=limit
    )


@router.get("/cards/stock")
def cards_in_stock(tenant_id: TenantIdDep, session: SessionDep) -> CardStock:
    """Cards in stock and the card an approval suggests."""
    return service.card_stock(session, tenant_id)


@router.post("/allocations", status_code=status.HTTP_201_CREATED)
def create_allocation(
    data: AllocationCreate, tenant_id: TenantIdDep, session: SessionDep
) -> ParkedVehicle:
    """Staff approve a space for a vehicle (US-07). Refused with 409 and the next free space
    when the space was taken meanwhile; a start date earlier than tomorrow needs
    `confirm_short_notice` (422 `confirmation_required`)."""
    return service.create_allocation(session, tenant_id, data, STAFF_ACTOR)


@router.patch("/allocations/{allocation_id}")
def update_allocation(
    allocation_id: uuid.UUID, data: AllocationUpdate, tenant_id: TenantIdDep, session: SessionDep
) -> ParkedVehicle:
    return service.update_allocation(session, tenant_id, allocation_id, data, STAFF_ACTOR)


@router.post("/allocations/{allocation_id}/end")
def end_allocation(
    allocation_id: uuid.UUID, data: AllocationEnd, tenant_id: TenantIdDep, session: SessionDep
) -> ParkedVehicle:
    return service.end_allocation(session, tenant_id, allocation_id, data, STAFF_ACTOR)


@router.post("/allocations/{allocation_id}/void", status_code=status.HTTP_204_NO_CONTENT)
def void_allocation(
    allocation_id: uuid.UUID, data: AllocationVoid, tenant_id: TenantIdDep, session: SessionDep
) -> Response:
    service.void_allocation(session, tenant_id, allocation_id, data.reason, STAFF_ACTOR)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
