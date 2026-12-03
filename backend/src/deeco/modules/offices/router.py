"""Office spaces API (DC-75): floors, plan images and rooms.

Routes take the tenant from `TenantIdDep` (which binds the session to it for row-level
security) and the acting staff user from `StaffUserDep`.
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, File, Query, Request, Response, UploadFile, status

from deeco.core.database import SessionDep
from deeco.core.tenancy import TenantIdDep
from deeco.modules.offices import detection, leases, service
from deeco.modules.offices.schemas import (
    DetectRoomsResult,
    FloorCreate,
    FloorRead,
    FloorUpdate,
    LeaseCreate,
    LeaseQuote,
    LeaseRead,
    LeaseUpdate,
    LeaseVoid,
    RoomCreate,
    RoomRead,
    RoomUpdate,
    SeatRule,
)
from deeco.modules.platform.auth import StaffUserDep

router = APIRouter(prefix="/offices", tags=["offices"])


# Floors


@router.get("/floors")
def list_floors(tenant_id: TenantIdDep, session: SessionDep, user: StaffUserDep) -> list[FloorRead]:
    """Floors by sort order then name, with room counts and plan details (not the image)."""
    return service.list_floors(session, tenant_id)


@router.post("/floors", status_code=status.HTTP_201_CREATED)
def add_floor(
    data: FloorCreate, tenant_id: TenantIdDep, session: SessionDep, user: StaffUserDep
) -> FloorRead:
    """Add a floor; 409 when the tenant already has that name."""
    return service.add_floor(session, tenant_id, data, user.id)


@router.get("/floors/{floor_id}")
def get_floor(
    floor_id: uuid.UUID, tenant_id: TenantIdDep, session: SessionDep, user: StaffUserDep
) -> FloorRead:
    return service.get_floor(session, tenant_id, floor_id)


@router.patch("/floors/{floor_id}")
def update_floor(
    floor_id: uuid.UUID,
    data: FloorUpdate,
    tenant_id: TenantIdDep,
    session: SessionDep,
    user: StaffUserDep,
) -> FloorRead:
    """Rename, reorder, deactivate or reactivate a floor."""
    return service.update_floor(session, tenant_id, floor_id, data, user.id)


@router.delete("/floors/{floor_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_floor(
    floor_id: uuid.UUID, tenant_id: TenantIdDep, session: SessionDep, user: StaffUserDep
) -> Response:
    """Delete a floor added by mistake; 422 while it has rooms."""
    service.delete_floor(session, tenant_id, floor_id, user.id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.put("/floors/{floor_id}/plan")
def upload_plan(
    floor_id: uuid.UUID,
    file: Annotated[UploadFile, File(description="PNG, JPEG or WebP, up to 10 MB")],
    tenant_id: TenantIdDep,
    session: SessionDep,
    user: StaffUserDep,
) -> FloorRead:
    """Upload or replace the floor's plan. The type is checked from the file's content."""
    # One byte over the limit is enough to refuse it without reading a huge upload.
    content = file.file.read(service.PLAN_MAX_BYTES + 1)
    return service.upload_plan(session, tenant_id, floor_id, content, user.id)


@router.get(
    "/floors/{floor_id}/plan",
    response_class=Response,
    responses={200: {"content": {"image/png": {}, "image/jpeg": {}, "image/webp": {}}}},
)
def get_plan(
    floor_id: uuid.UUID, tenant_id: TenantIdDep, session: SessionDep, user: StaffUserDep
) -> Response:
    """The plan image itself."""
    data, content_type = service.get_plan(session, tenant_id, floor_id)
    return Response(
        content=data,
        media_type=content_type,
        headers={"Cache-Control": "private, no-cache", "X-Content-Type-Options": "nosniff"},
    )


@router.get("/seat-rule")
def seat_rule(request: Request, user: StaffUserDep) -> SeatRule:
    """The m² per seat the page uses to suggest a room's max seats from its area."""
    return SeatRule(m2_per_seat=request.app.state.settings.offices_m2_per_seat)


@router.post("/floors/{floor_id}/detect-rooms")
def detect_rooms(
    floor_id: uuid.UUID,
    request: Request,
    tenant_id: TenantIdDep,
    session: SessionDep,
    user: StaffUserDep,
) -> DetectRoomsResult:
    """DC-76: the AI's suggested rooms on the floor's plan. Nothing is saved: staff keep a
    suggestion by adding the room (or setting a room's outline). 422 with a message when the
    AI gives no usable answer, so staff draw the rooms themselves; 404 without a plan."""
    return detection.detect_rooms(session, tenant_id, floor_id, user.id, request.app.state.settings)


# Rooms


@router.get("/floors/{floor_id}/rooms")
def list_rooms(
    floor_id: uuid.UUID, tenant_id: TenantIdDep, session: SessionDep, user: StaffUserDep
) -> list[RoomRead]:
    """The floor's rooms by name, inactive ones included."""
    return service.list_rooms(session, tenant_id, floor_id)


@router.post("/floors/{floor_id}/rooms", status_code=status.HTTP_201_CREATED)
def add_room(
    floor_id: uuid.UUID,
    data: RoomCreate,
    tenant_id: TenantIdDep,
    session: SessionDep,
    user: StaffUserDep,
) -> RoomRead:
    """Add a room to the floor, usually with the outline drawn on its plan; 409 when the
    floor already has that room name."""
    return service.add_room(session, tenant_id, floor_id, data, user.id)


@router.patch("/rooms/{room_id}")
def update_room(
    room_id: uuid.UUID,
    data: RoomUpdate,
    tenant_id: TenantIdDep,
    session: SessionDep,
    user: StaffUserDep,
) -> RoomRead:
    """Change a room's details or outline. Only the fields sent change."""
    return service.update_room(session, tenant_id, room_id, data, user.id)


@router.delete("/rooms/{room_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_room(
    room_id: uuid.UUID, tenant_id: TenantIdDep, session: SessionDep, user: StaffUserDep
) -> Response:
    """Delete a room added by mistake."""
    service.delete_room(session, tenant_id, room_id, user.id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# Room leases (DC-77)


@router.get("/rooms/{room_id}/leases")
def list_room_leases(
    room_id: uuid.UUID, tenant_id: TenantIdDep, session: SessionDep, user: StaffUserDep
) -> list[LeaseRead]:
    """The room's leases, newest first, voided ones included."""
    return leases.list_room_leases(session, tenant_id, room_id)


@router.get("/rooms/{room_id}/lease-quote")
def lease_quote(
    room_id: uuid.UUID,
    tenant_id: TenantIdDep,
    session: SessionDep,
    user: StaffUserDep,
    seats: Annotated[int | None, Query(ge=1, le=1000)] = None,
) -> LeaseQuote:
    """What a lease would cost a month, the deposit proposed, and what is free from today."""
    return leases.quote(session, tenant_id, room_id, seats)


@router.post("/rooms/{room_id}/leases", status_code=status.HTTP_201_CREATED)
def create_lease(
    room_id: uuid.UUID,
    data: LeaseCreate,
    tenant_id: TenantIdDep,
    session: SessionDep,
    user: StaffUserDep,
) -> LeaseRead:
    """Lease the room to a company. 409 when it would overbook the room on some day; 422 for
    an inactive room or company, or seats on a private office."""
    return leases.create_lease(session, tenant_id, room_id, data, user.id)


@router.get("/leases")
def list_company_leases(
    company_id: uuid.UUID, tenant_id: TenantIdDep, session: SessionDep, user: StaffUserDep
) -> list[LeaseRead]:
    """A company's leases, newest first (the company page in Directory)."""
    return leases.list_company_leases(session, tenant_id, company_id)


@router.get("/leases/{lease_id}")
def get_lease(
    lease_id: uuid.UUID, tenant_id: TenantIdDep, session: SessionDep, user: StaffUserDep
) -> LeaseRead:
    return leases.get_lease(session, tenant_id, lease_id)


@router.patch("/leases/{lease_id}")
def update_lease(
    lease_id: uuid.UUID,
    data: LeaseUpdate,
    tenant_id: TenantIdDep,
    session: SessionDep,
    user: StaffUserDep,
) -> LeaseRead:
    """Set the last day, the deposit and its dates, or the notes."""
    return leases.update_lease(session, tenant_id, lease_id, data, user.id)


@router.post("/leases/{lease_id}/void")
def void_lease(
    lease_id: uuid.UUID,
    data: LeaseVoid,
    tenant_id: TenantIdDep,
    session: SessionDep,
    user: StaffUserDep,
) -> LeaseRead:
    """Void a lease made by mistake, before its first day; 422 once it has started."""
    return leases.void_lease(session, tenant_id, lease_id, data, user.id)
