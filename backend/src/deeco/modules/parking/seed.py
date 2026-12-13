"""Fictional, repeatable Parking seed data for BeBee and a second tenant.

Run from `backend/` after migrations: `uv run --locked python -m deeco.modules.parking.seed`.
Ids are derived with uuid5, so a second run updates the same rows instead of adding more.

Per tenant (space numbers as code makes them since DC-98, `<zone>-<nnn>`):
- Zone C1 (cars), 5 spaces: C1-001 open-ended, C1-002 ending in the future, C1-003 with an
  ended allocation (card locked) and a future-start allocation, C1-004 disabled ("Pillar
  repair", which growing the zone puts back), C1-005 free (it only has a voided
  allocation).
- Zone S1 (scooters), 4 spaces, all allocated. S1-002 lost its first card and has a new
  one; S1-003 changed vehicle on 1 Nov 2026 and kept its card (the old scooter until
  31 Oct).
- Vehicle history (US-10): one row per allocation, two for S1-03.
- 12 cards: 6 active, 1 locked, 1 lost, 4 in stock, each with its history (added, issued,
  locked or reported lost).
- Scooter waitlist (US-08), since S1 is full: Bình (Acme) first with a plate, Mai (Orchid)
  second without one yet.

The command line also loads free spaces to work with (`seed(..., free_spaces=True)`):
zone C2 with 10 car spaces and zone S2 with 15 scooter spaces, none allocated. Tests call
`seed(session)` without them, so "C1-005 is the only free car space" and "S1 is full" hold.

The ids keep the keys of the numbers before DC-98 (`space:C1-04`), so a database seeded
before migration 0044 merges into its renumbered rows instead of clashing on the number.

The Directory seed (companies, members, vehicles) is loaded first, since allocations and
cards point at its rows.
"""

import uuid
from datetime import UTC, date, datetime, timedelta

from sqlalchemy.orm import Session

from deeco.core.config import Settings
from deeco.core.database import build_engine
from deeco.core.tenancy import set_tenant
from deeco.modules.directory import seed as directory_seed
from deeco.modules.directory.service import normalize_plate
from deeco.modules.parking.models import (
    Allocation,
    AllocationVehicle,
    Card,
    CardEvent,
    Space,
    WaitlistEntry,
    Zone,
)
from deeco.modules.parking.schemas import space_number
from deeco.modules.parking.service import CARD_WARRANTY_MONTHS, _add_months
from deeco.shared.seed import BEBEE_TENANT_ID, OTHER_TENANT_ID, TENANTS, seed_id

__all__ = ["BEBEE_TENANT_ID", "OTHER_TENANT_ID", "TENANTS", "seed", "seed_id"]


# Zones of free spaces for local use: name -> (vehicle type, number of spaces).
FREE_ZONES = {"C2": ("car", 10), "S2": ("scooter", 15)}

# space (its id key; `_number` gives the number), allocation key, member, vehicle, company,
# start, end, end reason, voided reason
ALLOCATIONS = [
    ("C1-01", "c1-01", "anh", "car-anh", "acme", date(2026, 6, 1), None, None, None),
    ("C1-02", "c1-02", "binh", "car-binh", "acme", date(2026, 7, 1), date(2027, 6, 30), None, None),
    (
        "C1-03",
        "c1-03-ended",
        "chi",
        "car-chi",
        "lotus",
        date(2026, 3, 1),
        date(2026, 10, 31),
        "cancelled",
        None,
    ),
    ("C1-03", "c1-03-future", "dung", "car-dung", "lotus", date(2027, 1, 1), None, None, None),
    (
        "C1-05",
        "c1-05-voided",
        "em",
        "car-em",
        "acme",
        date(2026, 11, 1),
        None,
        None,
        "Approved for the wrong space",
    ),
    ("S1-01", "s1-01", "giang", "scooter-giang", "acme", date(2026, 5, 1), None, None, None),
    ("S1-02", "s1-02", "hoa", "scooter-hoa", "lotus", date(2026, 3, 1), None, None, None),
    ("S1-03", "s1-03", "khanh", "scooter-khanh-new", "lotus", date(2026, 10, 1), None, None, None),
    ("S1-04", "s1-04", "linh", "scooter-linh", "acme", date(2026, 9, 1), None, None, None),
]

# code, status, allocation key (None in stock), issued on
CARDS = [
    ("0001", "active", "c1-01", date(2026, 6, 1)),
    ("0002", "active", "c1-02", date(2026, 7, 1)),
    ("0003", "locked", "c1-03-ended", date(2026, 3, 1)),
    ("0004", "active", "s1-01", date(2026, 5, 1)),
    ("0005", "lost", "s1-02", date(2026, 3, 1)),
    ("0006", "active", "s1-02", date(2026, 9, 15)),
    ("0007", "active", "s1-03", date(2026, 10, 1)),  # kept after the vehicle change
    ("0008", "active", "s1-04", date(2026, 9, 1)),
    ("0009", "in_stock", None, None),
    ("0010", "in_stock", None, None),
    ("0011", "in_stock", None, None),
    ("0012", "in_stock", None, None),
]

# Earlier vehicles of an allocation (US-10): allocation key -> (vehicle, from, to). The
# allocation's own vehicle follows from the day after the last one.
EARLIER_VEHICLES = {"s1-03": [("scooter-khanh-old", date(2026, 10, 1), date(2026, 10, 31))]}

# Last change of the seed cards that are no longer active: action, reason, when.
CARD_ENDINGS = {
    "locked": ("lock", "Registration ended", datetime(2026, 11, 1, 1, tzinfo=UTC)),
    "lost": ("mark_lost", "Reported lost by the owner", datetime(2026, 9, 15, 8, tzinfo=UTC)),
}


# Scooter waitlist: key, member, company, plate (None: not given yet), queued at.
WAITLIST = [
    ("binh-scooter", "binh", "acme", "{s}-F1 999.99", datetime(2026, 11, 10, 2, tzinfo=UTC)),
    ("mai-scooter", "mai", "orchid", None, datetime(2026, 11, 18, 3, tzinfo=UTC)),
]


def seed_tenant(session: Session, tenant_id: uuid.UUID) -> None:
    set_tenant(session, tenant_id)

    def sid(key: str) -> uuid.UUID:
        return seed_id(tenant_id, key)

    zones = {"C1": ("car", 5), "S1": ("scooter", 4)}
    for name, (vehicle_type, count) in zones.items():
        session.merge(
            Zone(
                id=sid(f"zone:{name}"),
                tenant_id=tenant_id,
                name=name,
                vehicle_type=vehicle_type,
                next_space_number=count + 1,
            )
        )
    keys = [f"{name}-0{n}" for name, (_, count) in zones.items() for n in range(1, count + 1)]
    for key in keys:
        disabled = key == "C1-04"
        session.merge(
            Space(
                id=sid(f"space:{key}"),
                tenant_id=tenant_id,
                zone_id=sid(f"zone:{key[:2]}"),
                number=_number(key),
                status="disabled" if disabled else "active",
                disabled_reason="Pillar repair" if disabled else None,
            )
        )
    session.flush()

    vehicle_of: dict[str, uuid.UUID] = {}
    for space, key, member, vehicle, company, start, end, reason, voided in ALLOCATIONS:
        vehicle_of[key] = sid(f"vehicle:{vehicle}")
        ended = end is not None and end < date(2026, 11, 21)
        session.merge(
            Allocation(
                id=sid(f"allocation:{key}"),
                tenant_id=tenant_id,
                space_id=sid(f"space:{space}"),
                member_id=sid(f"member:{member}"),
                vehicle_id=vehicle_of[key],
                company_id=sid(f"company:{company}"),
                start_date=start,
                end_date=end,
                end_reason=reason,
                approved_by="system",
                approved_at=datetime(start.year, start.month, 1, tzinfo=UTC),
                ended_processed_at=datetime(2026, 11, 1, tzinfo=UTC) if ended else None,
                voided_at=datetime(2026, 11, 2, tzinfo=UTC) if voided else None,
                voided_reason=voided,
            )
        )
    session.flush()

    for _space, key, _member, _vehicle, _company, start, end, _reason, voided in ALLOCATIONS:
        periods = [(sid(f"vehicle:{v}"), s, e) for v, s, e in EARLIER_VEHICLES.get(key, [])]
        current_from = periods[-1][2] + timedelta(days=1) if periods else start
        periods.append((vehicle_of[key], current_from, end))
        for n, (vehicle_id, valid_from, valid_to) in enumerate(periods):
            session.merge(
                AllocationVehicle(
                    id=sid(f"allocation-vehicle:{key}:{n}"),
                    tenant_id=tenant_id,
                    allocation_id=sid(f"allocation:{key}"),
                    vehicle_id=vehicle_id,
                    valid_from=valid_from,
                    valid_to=valid_to,
                    changed_by="system",
                    voided_at=datetime(2026, 11, 2, tzinfo=UTC) if voided else None,
                )
            )
    session.flush()

    for code, status, allocation_key, issued_on in CARDS:
        session.merge(
            Card(
                id=sid(f"card:{code}"),
                tenant_id=tenant_id,
                code=code,
                status=status,
                allocation_id=sid(f"allocation:{allocation_key}") if allocation_key else None,
                vehicle_id=vehicle_of[allocation_key] if allocation_key else None,
                issued_on=issued_on,
                warranty_ends_on=_add_months(issued_on, CARD_WARRANTY_MONTHS)
                if issued_on
                else None,
            )
        )
    session.flush()

    for code, status, allocation_key, issued_on in CARDS:
        allocation_id = sid(f"allocation:{allocation_key}") if allocation_key else None
        vehicle_id = vehicle_of[allocation_key] if allocation_key else None
        events = [("add", None, "in_stock", None, None, None, datetime(2026, 1, 5, tzinfo=UTC))]
        earlier = EARLIER_VEHICLES.get(allocation_key or "", [])
        if issued_on:
            at = datetime(issued_on.year, issued_on.month, issued_on.day, 9, tzinfo=UTC)
            first_vehicle = sid(f"vehicle:{earlier[0][0]}") if earlier else vehicle_id
            events.append(("issue", "in_stock", "active", None, allocation_id, first_vehicle, at))
        if earlier and status == "active":
            # Kept through the vehicle change: moved to the new vehicle on the change day.
            changed = earlier[-1][2] + timedelta(days=1)
            at = datetime(changed.year, changed.month, changed.day, 9, tzinfo=UTC)
            reason = "Vehicle changed (seed)"
            events.append(
                ("move_vehicle", "active", "active", reason, allocation_id, vehicle_id, at)
            )
        if status in CARD_ENDINGS:
            action, reason, at = CARD_ENDINGS[status]
            events.append((action, "active", status, reason, allocation_id, vehicle_id, at))
        for n, (action, from_status, to_status, reason, alloc, vehicle, at) in enumerate(events):
            session.merge(
                CardEvent(
                    id=sid(f"card-event:{code}:{n}"),
                    tenant_id=tenant_id,
                    card_id=sid(f"card:{code}"),
                    action=action,
                    from_status=from_status,
                    to_status=to_status,
                    reason=reason,
                    allocation_id=alloc,
                    vehicle_id=vehicle,
                    occurred_at=at,
                )
            )
    session.flush()

    scooter_province = directory_seed.PROVINCES.get(tenant_id, directory_seed.OTHER_PROVINCES)[1]
    for key, member, company, plate, queued_at in WAITLIST:
        session.merge(
            WaitlistEntry(
                id=sid(f"waitlist:{key}"),
                tenant_id=tenant_id,
                member_id=sid(f"member:{member}"),
                company_id=sid(f"company:{company}"),
                vehicle_type="scooter",
                plate=normalize_plate(plate.format(s=scooter_province)) if plate else None,
                queued_at=queued_at,
            )
        )
    session.flush()


def _number(key: str) -> str:
    """The DC-98 number of a seed space from its id key: "C1-04" -> "C1-004"."""
    zone, n = key.rsplit("-", 1)
    return space_number(zone, int(n))


def seed_free_spaces(session: Session, tenant_id: uuid.UUID) -> None:
    """Zones C2 and S2 with free, numbered spaces (C2-001, S2-001, ...)."""
    set_tenant(session, tenant_id)
    for name, (vehicle_type, count) in FREE_ZONES.items():
        zone_id = seed_id(tenant_id, f"zone:{name}")
        session.merge(
            Zone(
                id=zone_id,
                tenant_id=tenant_id,
                name=name,
                vehicle_type=vehicle_type,
                next_space_number=count + 1,
            )
        )
        session.flush()
        for n in range(1, count + 1):
            session.merge(
                Space(
                    id=seed_id(tenant_id, f"space:{name}-{n:02d}"),
                    tenant_id=tenant_id,
                    zone_id=zone_id,
                    number=space_number(name, n),
                )
            )
    session.flush()


def seed(session: Session, *, free_spaces: bool = False) -> None:
    """Load the Directory and Parking seed data for every tenant in one transaction;
    `free_spaces` adds zones C2 and S2 of free spaces."""
    for tenant_id in TENANTS:
        directory_seed.seed_tenant(session, tenant_id)
        seed_tenant(session, tenant_id)
        if free_spaces:
            seed_free_spaces(session, tenant_id)
    session.commit()


def main() -> None:
    engine = build_engine(Settings().database_url)
    try:
        with Session(engine) as session:
            seed(session, free_spaces=True)
    finally:
        engine.dispose()
    print("Directory and Parking seed data loaded (with free zones C2 and S2).")


if __name__ == "__main__":
    main()
