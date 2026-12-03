"""Office spaces (DC-75): floors, plan images and the rooms marked on them.

Public functions take the tenant id and filter every query by it; writes commit (the route
is the outer caller). Other modules call these functions and read `schemas`, never the models.
"""

import io
import logging
import uuid
import warnings
from datetime import UTC, datetime
from decimal import Decimal

from PIL import Image, UnidentifiedImageError
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from deeco.core import audit
from deeco.core.exceptions import BusinessRuleError, ConflictError, NotFoundError
from deeco.modules.offices import leases
from deeco.modules.offices.models import Floor, FloorPlan, Room
from deeco.modules.offices.rules import monthly_service_fee, seats_for_area  # noqa: F401
from deeco.modules.offices.schemas import (
    FloorCreate,
    FloorRead,
    FloorUpdate,
    PlanInfo,
    RoomCreate,
    RoomFeature,
    RoomKind,
    RoomOccupancy,
    RoomRead,
    RoomUpdate,
)

logger = logging.getLogger("deeco.offices")

PLAN_MAX_BYTES = 10 * 1024 * 1024
# Pillow's formats we accept, with the type the plan is served as.
PLAN_FORMATS = {"PNG": "image/png", "JPEG": "image/jpeg", "WEBP": "image/webp"}
# A larger image is refused before it is decoded (a small file can claim a huge size).
PLAN_MAX_PIXELS = 100_000_000


# Floors


def list_floors(session: Session, tenant_id: uuid.UUID) -> list[FloorRead]:
    """Floors by sort order then name, with their room count and plan details."""
    floors = session.scalars(
        select(Floor)
        .where(Floor.tenant_id == tenant_id)
        .order_by(Floor.sort_order, func.lower(Floor.name))
    ).all()
    return _floor_reads(session, tenant_id, floors)


def get_floor(session: Session, tenant_id: uuid.UUID, floor_id: uuid.UUID) -> FloorRead:
    return _floor_reads(session, tenant_id, [_get_floor(session, tenant_id, floor_id)])[0]


def add_floor(session: Session, tenant_id: uuid.UUID, data: FloorCreate, actor: str) -> FloorRead:
    """Add an active floor; refused when the tenant has a floor of that name (any case)."""
    _check_floor_name(session, tenant_id, data.name)
    floor = Floor(tenant_id=tenant_id, name=data.name, sort_order=data.sort_order, created_by=actor)
    _flush_unique(session, floor, f"There is already a floor named {data.name}.")
    audit.record(
        tenant_id=tenant_id,
        actor=actor,
        action="create",
        entity="office_floor",
        entity_id=floor.id,
        changes={"name": floor.name, "sort_order": floor.sort_order},
    )
    session.commit()
    return get_floor(session, tenant_id, floor.id)


def update_floor(
    session: Session, tenant_id: uuid.UUID, floor_id: uuid.UUID, data: FloorUpdate, actor: str
) -> FloorRead:
    """Rename, reorder, deactivate or reactivate a floor. Only the fields sent change."""
    floor = _get_floor(session, tenant_id, floor_id, lock=True)
    changes: dict[str, object] = {}
    if data.name is not None and data.name != floor.name:
        _check_floor_name(session, tenant_id, data.name, except_id=floor.id)
        changes["name"] = floor.name = data.name
    if data.sort_order is not None and data.sort_order != floor.sort_order:
        changes["sort_order"] = floor.sort_order = data.sort_order
    if data.status is not None and data.status != floor.status:
        changes["status"] = floor.status = data.status
    if changes:
        _flush_unique(session, floor, f"There is already a floor named {data.name}.")
        audit.record(
            tenant_id=tenant_id,
            actor=actor,
            action="update",
            entity="office_floor",
            entity_id=floor.id,
            changes=changes,
        )
    session.commit()
    return get_floor(session, tenant_id, floor.id)


def delete_floor(session: Session, tenant_id: uuid.UUID, floor_id: uuid.UUID, actor: str) -> None:
    """Delete a floor added by mistake, with its plan. Refused while it has rooms."""
    floor = _get_floor(session, tenant_id, floor_id, lock=True)
    rooms = _count(
        session, select(Room.id).where(Room.tenant_id == tenant_id, Room.floor_id == floor.id)
    )
    if rooms:
        raise BusinessRuleError(
            "This floor has rooms. Delete its rooms first, or deactivate the floor."
        )
    plan = _get_plan_row(session, tenant_id, floor.id)
    if plan is not None:
        session.delete(plan)
    session.delete(floor)
    audit.record(
        tenant_id=tenant_id, actor=actor, action="delete", entity="office_floor", entity_id=floor.id
    )
    session.commit()


# Plan images


def read_plan_image(data: bytes) -> tuple[str, int, int]:
    """Check an uploaded plan from its own bytes; return its content type, width and height.

    Refused: over 10 MB, not PNG, JPEG or WebP (whatever the file is called), damaged, or
    larger than 100 million pixels.
    """
    if not data:
        raise BusinessRuleError("The file is empty.")
    if len(data) > PLAN_MAX_BYTES:
        raise BusinessRuleError("The plan image can be at most 10 MB.")
    try:
        with warnings.catch_warnings():
            # Pillow warns, then raises, for very large images; we check the size ourselves.
            warnings.simplefilter("ignore", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data), formats=list(PLAN_FORMATS)) as image:
                content_type = PLAN_FORMATS[image.format or ""]
                width, height = image.size
                if width * height > PLAN_MAX_PIXELS:
                    raise BusinessRuleError("The plan image can be at most 100 megapixels.")
                image.verify()
    except BusinessRuleError:
        raise
    except (UnidentifiedImageError, KeyError):
        raise BusinessRuleError("Upload the plan as a PNG, JPEG or WebP image.") from None
    except Exception:  # Pillow raises many kinds of errors for a damaged file.
        raise BusinessRuleError("The image could not be read. It may be damaged.") from None
    return content_type, width, height


def upload_plan(
    session: Session, tenant_id: uuid.UUID, floor_id: uuid.UUID, data: bytes, actor: str
) -> FloorRead:
    """Save the floor's plan image, replacing the one before. A replaced plan marks the
    floor's outlined rooms "to check", since the old outlines may no longer fit."""
    floor = _get_floor(session, tenant_id, floor_id, lock=True)
    content_type, width, height = read_plan_image(data)
    now = datetime.now(UTC)
    plan = _get_plan_row(session, tenant_id, floor.id)
    replaced = plan is not None
    if plan is None:
        plan = FloorPlan(tenant_id=tenant_id, floor_id=floor.id, created_by=actor)
        session.add(plan)
    plan.content_type = content_type
    plan.size_bytes = len(data)
    plan.width = width
    plan.height = height
    plan.data = data
    plan.uploaded_by = actor
    plan.uploaded_at = now
    to_check = 0
    if replaced:
        rooms = session.scalars(
            select(Room).where(
                Room.tenant_id == tenant_id, Room.floor_id == floor.id, Room.outline.is_not(None)
            )
        ).all()
        for room in rooms:
            room.outline_to_check = True
        to_check = len(rooms)
    session.flush()
    audit.record(
        tenant_id=tenant_id,
        actor=actor,
        action="replace_plan" if replaced else "upload_plan",
        entity="office_floor",
        entity_id=floor.id,
        changes={"content_type": content_type, "width": width, "height": height},
    )
    logger.info(
        "Floor plan saved floor=%s bytes=%d replaced=%s rooms_to_check=%d",
        floor.id,
        len(data),
        replaced,
        to_check,
    )
    session.commit()
    return get_floor(session, tenant_id, floor.id)


def get_plan(session: Session, tenant_id: uuid.UUID, floor_id: uuid.UUID) -> tuple[bytes, str]:
    """The floor's plan image bytes and content type."""
    _get_floor(session, tenant_id, floor_id)
    plan = _get_plan_row(session, tenant_id, floor_id)
    if plan is None:
        raise NotFoundError("This floor has no plan yet.")
    return plan.data, plan.content_type


# Rooms


def list_rooms(session: Session, tenant_id: uuid.UUID, floor_id: uuid.UUID) -> list[RoomRead]:
    """The floor's rooms by name, inactive ones included."""
    _get_floor(session, tenant_id, floor_id)
    rooms = session.scalars(
        select(Room)
        .where(Room.tenant_id == tenant_id, Room.floor_id == floor_id)
        .order_by(func.lower(Room.name))
    ).all()
    used = leases.occupancy(session, tenant_id, [room.id for room in rooms])
    return [_room_read(room, used.get(room.id)) for room in rooms]


def get_room(session: Session, tenant_id: uuid.UUID, room_id: uuid.UUID) -> RoomRead:
    room = _get_room(session, tenant_id, room_id)
    return _room_read(room, leases.occupancy(session, tenant_id, [room.id]).get(room.id))


def add_room(
    session: Session, tenant_id: uuid.UUID, floor_id: uuid.UUID, data: RoomCreate, actor: str
) -> RoomRead:
    """Add a room to a floor; refused when the floor has a room of that name (any case)."""
    floor = _get_floor(session, tenant_id, floor_id, lock=True)
    _check_room_name(session, tenant_id, floor.id, data.name)
    room = Room(
        tenant_id=tenant_id,
        floor_id=floor.id,
        name=data.name,
        kind=data.kind.value,
        max_seats=data.max_seats,
        car_parking=data.car_parking or 0,
        scooter_parking=data.scooter_parking or 0,
        area_m2=data.area_m2,
        monthly_fee=data.monthly_fee,
        service_fee_per_m2=data.service_fee_per_m2,
        deposit_months=2 if data.deposit_months is None else data.deposit_months,
        features=[f.value for f in data.features or []],
        notes=data.notes,
        outline=data.outline,
        outline_source=data.outline_source if data.outline is not None else None,
        created_by=actor,
    )
    _flush_unique(session, room, f"This floor already has a room named {data.name}.")
    audit.record(
        tenant_id=tenant_id,
        actor=actor,
        action="create",
        entity="office_room",
        entity_id=room.id,
        changes={"floor_id": str(floor.id), "kind": room.kind, "outline": room.outline is not None},
    )
    session.commit()
    return get_room(session, tenant_id, room.id)


_PLAIN_FIELDS = (
    "max_seats",
    "car_parking",
    "scooter_parking",
    "area_m2",
    "monthly_fee",
    "service_fee_per_m2",
    "deposit_months",
    "notes",
    "status",
)


def update_room(
    session: Session, tenant_id: uuid.UUID, room_id: uuid.UUID, data: RoomUpdate, actor: str
) -> RoomRead:
    """Change a room. Only the fields sent change; a field sent as null is cleared where it
    may be empty (service charge, notes, outline). A new outline clears "to check"."""
    room = _get_room(session, tenant_id, room_id, lock=True)
    sent = data.model_fields_set
    changes: dict[str, object] = {}

    def new(field: str):
        value = getattr(data, field) if field in sent else None
        return getattr(room, field) if value is None else value

    # DC-77: current and future leases must still fit the room after the change.
    leases.check_room_change(
        session,
        tenant_id,
        room,
        kind=data.kind.value if data.kind is not None else room.kind,
        max_seats=new("max_seats"),
        car_parking=new("car_parking"),
        scooter_parking=new("scooter_parking"),
        status=new("status"),
    )

    def change(field: str, value: object) -> None:
        if getattr(room, field) != value:
            setattr(room, field, value)
            changes[field] = value

    if data.name is not None and data.name != room.name:
        _check_room_name(session, tenant_id, room.floor_id, data.name, except_id=room.id)
        change("name", data.name)
    if data.kind is not None:
        change("kind", data.kind.value)
    for field in _PLAIN_FIELDS:
        if field in sent:
            value = getattr(data, field)
            if value is None and field not in ("service_fee_per_m2", "notes"):
                raise BusinessRuleError(f"{field.replace('_', ' ').capitalize()} cannot be empty.")
            change(field, value)
    if "features" in sent:
        change("features", [f.value for f in data.features or []])
    if "outline" in sent:
        change("outline", data.outline)
        change("outline_source", (data.outline_source or "staff") if data.outline else None)
        change("outline_to_check", False)
    if room.kind == RoomKind.cowork and room.service_fee_per_m2 is not None:
        raise BusinessRuleError("A cowork seat fee includes the service charge; clear it first.")
    if changes:
        _flush_unique(session, room, f"This floor already has a room named {data.name}.")
        audit.record(
            tenant_id=tenant_id,
            actor=actor,
            action="update",
            entity="office_room",
            entity_id=room.id,
            # Field names only reach the log; notes may hold anything.
            changes={k: True for k in changes},
        )
    session.commit()
    return get_room(session, tenant_id, room.id)


def delete_room(session: Session, tenant_id: uuid.UUID, room_id: uuid.UUID, actor: str) -> None:
    """Delete a room added by mistake. A room that has ever been leased (DC-77) is kept for
    its leases' history: make it inactive instead."""
    room = _get_room(session, tenant_id, room_id, lock=True)
    if leases.room_has_leases(session, tenant_id, room.id):
        raise BusinessRuleError(
            "This room has leases, so it is kept for their history. Make it inactive instead."
        )
    session.delete(room)
    audit.record(
        tenant_id=tenant_id, actor=actor, action="delete", entity="office_room", entity_id=room.id
    )
    session.commit()


# Helpers


def _get_floor(
    session: Session, tenant_id: uuid.UUID, floor_id: uuid.UUID, *, lock: bool = False
) -> Floor:
    query = select(Floor).where(Floor.tenant_id == tenant_id, Floor.id == floor_id)
    floor = session.scalar(query.with_for_update() if lock else query)
    if floor is None:
        raise NotFoundError("Floor not found.")
    return floor


def _get_room(
    session: Session, tenant_id: uuid.UUID, room_id: uuid.UUID, *, lock: bool = False
) -> Room:
    query = select(Room).where(Room.tenant_id == tenant_id, Room.id == room_id)
    room = session.scalar(query.with_for_update() if lock else query)
    if room is None:
        raise NotFoundError("Room not found.")
    return room


def _get_plan_row(session: Session, tenant_id: uuid.UUID, floor_id: uuid.UUID) -> FloorPlan | None:
    return session.scalar(
        select(FloorPlan).where(FloorPlan.tenant_id == tenant_id, FloorPlan.floor_id == floor_id)
    )


def _count(session: Session, query) -> int:
    return session.scalar(select(func.count()).select_from(query.subquery())) or 0


def _check_floor_name(
    session: Session, tenant_id: uuid.UUID, name: str, *, except_id: uuid.UUID | None = None
) -> None:
    query = select(Floor.name).where(
        Floor.tenant_id == tenant_id, func.lower(Floor.name) == name.lower()
    )
    if except_id is not None:
        query = query.where(Floor.id != except_id)
    existing = session.scalar(query)
    if existing is not None:
        raise ConflictError(f"There is already a floor named {existing}.")


def _check_room_name(
    session: Session,
    tenant_id: uuid.UUID,
    floor_id: uuid.UUID,
    name: str,
    *,
    except_id: uuid.UUID | None = None,
) -> None:
    query = select(Room.name).where(
        Room.tenant_id == tenant_id,
        Room.floor_id == floor_id,
        func.lower(Room.name) == name.lower(),
    )
    if except_id is not None:
        query = query.where(Room.id != except_id)
    existing = session.scalar(query)
    if existing is not None:
        raise ConflictError(f"This floor already has a room named {existing}.")


def _flush_unique(session: Session, row: object, message: str) -> None:
    """Flush; a unique name taken by someone else at the same moment becomes a 409."""
    try:
        with session.begin_nested():
            session.add(row)
            session.flush()
    except IntegrityError:
        raise ConflictError(message) from None


def _floor_reads(session: Session, tenant_id: uuid.UUID, floors) -> list[FloorRead]:
    ids = [f.id for f in floors]
    if not ids:
        return []
    room_counts = dict(
        session.execute(
            select(Room.floor_id, func.count())
            .where(Room.tenant_id == tenant_id, Room.floor_id.in_(ids))
            .group_by(Room.floor_id)
        ).all()
    )
    to_check = dict(
        session.execute(
            select(Room.floor_id, func.count())
            .where(
                Room.tenant_id == tenant_id,
                Room.floor_id.in_(ids),
                Room.status == "active",
                Room.outline_to_check.is_(True),
            )
            .group_by(Room.floor_id)
        ).all()
    )
    # The plan's details only: the image bytes are served by `get_plan`.
    plans = {
        row.floor_id: PlanInfo(
            content_type=row.content_type,
            size_bytes=row.size_bytes,
            width=row.width,
            height=row.height,
            uploaded_at=row.uploaded_at,
        )
        for row in session.execute(
            select(
                FloorPlan.floor_id,
                FloorPlan.content_type,
                FloorPlan.size_bytes,
                FloorPlan.width,
                FloorPlan.height,
                FloorPlan.uploaded_at,
            ).where(FloorPlan.tenant_id == tenant_id, FloorPlan.floor_id.in_(ids))
        ).all()
    }
    return [
        FloorRead(
            id=f.id,
            name=f.name,
            sort_order=f.sort_order,
            status=f.status,
            room_count=room_counts.get(f.id, 0),
            rooms_to_check=to_check.get(f.id, 0),
            plan=plans.get(f.id),
        )
        for f in floors
    ]


def _room_read(room: Room, occupancy: RoomOccupancy | None = None) -> RoomRead:
    area = Decimal(room.area_m2)
    return RoomRead(
        id=room.id,
        floor_id=room.floor_id,
        name=room.name,
        kind=RoomKind(room.kind),
        max_seats=room.max_seats,
        car_parking=room.car_parking,
        scooter_parking=room.scooter_parking,
        area_m2=area,
        monthly_fee=room.monthly_fee,
        service_fee_per_m2=room.service_fee_per_m2,
        monthly_service_fee=monthly_service_fee(room.service_fee_per_m2, area),
        deposit_months=room.deposit_months,
        features=[RoomFeature(f) for f in room.features or [] if f in RoomFeature],
        notes=room.notes,
        outline=room.outline,
        outline_source=room.outline_source,
        outline_to_check=room.outline_to_check,
        status=room.status,
        occupancy=occupancy,
    )
