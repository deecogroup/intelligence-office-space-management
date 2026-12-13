import uuid
from datetime import date

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from deeco.core.tenancy import set_tenant
from deeco.modules.directory.models import Company, Member, Vehicle
from deeco.modules.parking import seed as parking_seed
from deeco.modules.parking.models import Allocation, Card, Space, Zone
from deeco.modules.parking.schemas import VehicleType
from deeco.modules.parking.service import check_availability

TENANT = uuid.uuid4()
OTHER_TENANT = uuid.uuid4()


def make_zone(session: Session, name: str = "C1", vehicle_type: str = "car", **kw) -> Zone:
    zone = Zone(tenant_id=kw.pop("tenant_id", TENANT), name=name, vehicle_type=vehicle_type, **kw)
    session.add(zone)
    session.flush()
    return zone


def make_space(session: Session, zone: Zone, number: str = "01", **kw) -> Space:
    space = Space(
        tenant_id=kw.pop("tenant_id", zone.tenant_id), zone_id=zone.id, number=number, **kw
    )
    session.add(space)
    session.flush()
    return space


def make_vehicle(session: Session, tenant=TENANT, vehicle_type: str = "car") -> Vehicle:
    """A Directory vehicle with its own member and company."""
    n = uuid.uuid4().hex[:8]
    company = Company(tenant_id=tenant, name=f"Company {n}")
    session.add(company)
    session.flush()
    member = Member(
        tenant_id=tenant, company_id=company.id, full_name=f"Member {n}", email=f"{n}@x.example"
    )
    session.add(member)
    session.flush()
    vehicle = Vehicle(
        tenant_id=tenant,
        member_id=member.id,
        plate=f"51A{int(n, 16) % 100000:05d}",
        plate_raw=n,
        plate_verified=True,
        vehicle_type=vehicle_type,
    )
    session.add(vehicle)
    session.flush()
    return vehicle


def make_allocation(
    session: Session, space: Space, start: date, end: date | None = None, **kw
) -> Allocation:
    vehicle = kw.pop("vehicle", None) or make_vehicle(session, space.tenant_id)
    member = session.get(Member, vehicle.member_id)
    allocation = Allocation(
        tenant_id=space.tenant_id,
        space_id=space.id,
        member_id=member.id,
        vehicle_id=vehicle.id,
        company_id=kw.pop("company_id", member.company_id),
        start_date=start,
        end_date=end,
        **kw,
    )
    session.add(allocation)
    session.flush()
    return allocation


def make_card(session: Session, code: str, allocation: Allocation | None = None, **kw) -> Card:
    card = Card(
        tenant_id=kw.pop("tenant_id", TENANT),
        code=code,
        status=kw.pop("status", "active" if allocation else "in_stock"),
        allocation_id=allocation.id if allocation else None,
        vehicle_id=kw.pop("vehicle_id", allocation.vehicle_id if allocation else None),
        **kw,
    )
    session.add(card)
    session.flush()
    return card


def free_numbers(session: Session, vehicle_type: str, start: date, tenant=TENANT) -> list[str]:
    result = check_availability(session, tenant, VehicleType(vehicle_type), start)
    assert result.free_count == len(result.candidates)
    return [c.number for c in result.candidates]


def refused(session: Session, action) -> None:
    savepoint = session.begin_nested()
    with pytest.raises(IntegrityError):
        action()
        session.flush()
    savepoint.rollback()


# Availability


def test_bounded_allocation_blocks_only_its_days(session: Session) -> None:
    space = make_space(session, make_zone(session))
    make_allocation(session, space, date(2026, 12, 1), date(2026, 12, 10))
    assert free_numbers(session, "car", date(2026, 12, 5)) == []
    assert free_numbers(session, "car", date(2026, 12, 10)) == []
    assert free_numbers(session, "car", date(2026, 12, 11)) == ["01"]


def test_later_allocation_blocks_an_open_ended_start(session: Session) -> None:
    space = make_space(session, make_zone(session))
    make_allocation(session, space, date(2026, 12, 20))
    assert free_numbers(session, "car", date(2026, 12, 1)) == []


def test_availability_ignores_voided_disabled_inactive_and_other_types(session: Session) -> None:
    cars = make_zone(session, "C1")
    voided = make_space(session, cars, "01")
    make_allocation(
        session,
        voided,
        date(2026, 12, 1),
        voided_at=func.now(),
        voided_reason="Wrong space",
    )
    make_space(session, cars, "02", status="disabled", disabled_reason="Repair")
    make_space(session, make_zone(session, "C2", status="inactive"), "01")
    make_space(session, make_zone(session, "S1", "scooter"), "01")
    make_space(session, make_zone(session, "C1", tenant_id=OTHER_TENANT), "09")

    result = check_availability(session, TENANT, VehicleType.CAR, date(2026, 12, 1))
    assert result.free_count == 1
    assert [(c.zone_name, c.number) for c in result.candidates] == [("C1", "01")]
    assert free_numbers(session, "scooter", date(2026, 12, 1)) == ["01"]


def test_availability_returns_at_most_ten_candidates(session: Session) -> None:
    zone = make_zone(session)
    for n in range(1, 13):
        make_space(session, zone, str(n))
    result = check_availability(session, TENANT, VehicleType.CAR, date(2026, 12, 1))
    assert result.free_count == 12
    assert [c.number for c in result.candidates] == [str(n) for n in range(1, 11)]


# Allocation constraints


def test_space_cannot_be_double_booked_but_voided_and_adjacent_are_allowed(
    session: Session,
) -> None:
    space = make_space(session, make_zone(session))
    make_allocation(session, space, date(2026, 12, 1), date(2026, 12, 10))
    refused(session, lambda: make_allocation(session, space, date(2026, 12, 10)))
    refused(session, lambda: make_allocation(session, space, date(2026, 11, 1)))
    make_allocation(session, space, date(2026, 12, 5), voided_at=func.now(), voided_reason="x")
    make_allocation(session, space, date(2026, 12, 11))


def test_vehicle_cannot_hold_two_spaces_at_once(session: Session) -> None:
    zone = make_zone(session)
    first, second = make_space(session, zone, "01"), make_space(session, zone, "02")
    vehicle = make_vehicle(session)
    make_allocation(session, first, date(2026, 12, 1), vehicle=vehicle)
    refused(session, lambda: make_allocation(session, second, date(2027, 1, 1), vehicle=vehicle))


def test_allocation_rules(session: Session) -> None:
    space = make_space(session, make_zone(session))
    refused(session, lambda: make_allocation(session, space, date(2026, 12, 2), date(2026, 12, 1)))
    refused(
        session, lambda: make_allocation(session, space, date(2026, 12, 1), voided_at=func.now())
    )
    refused(session, lambda: make_allocation(session, space, date(2026, 12, 1), company_id=None))


# Zones and spaces


def test_names_and_numbers_are_unique_case_insensitively(session: Session) -> None:
    zone = make_zone(session, "Basement")
    refused(session, lambda: make_zone(session, "basement"))
    make_zone(session, "basement", tenant_id=OTHER_TENANT)
    make_space(session, zone, "A1")
    refused(session, lambda: make_space(session, zone, "a1"))
    make_space(session, make_zone(session, "Roof"), "A1")
    refused(session, lambda: make_space(session, zone, " A2"))
    refused(session, lambda: make_space(session, zone, "A3", status="disabled"))
    refused(session, lambda: make_zone(session, "Bikes", "bicycle"))


def test_rows_cannot_point_at_another_tenants_rows(session: Session) -> None:
    zone = make_zone(session)
    refused(session, lambda: make_space(session, zone, "01", tenant_id=OTHER_TENANT))
    # Allocations and cards must use the same tenant's Directory rows.
    space = make_space(session, zone, "02")
    foreign_vehicle = make_vehicle(session, OTHER_TENANT)
    refused(
        session, lambda: make_allocation(session, space, date(2026, 12, 1), vehicle=foreign_vehicle)
    )
    refused(
        session,
        lambda: make_allocation(session, space, date(2026, 12, 1), company_id=uuid.uuid4()),
    )
    allocation = make_allocation(session, space, date(2026, 12, 1))
    refused(session, lambda: make_card(session, "0001", allocation, vehicle_id=uuid.uuid4()))


def test_directory_rows_in_use_cannot_be_deleted(session: Session) -> None:
    allocation = make_allocation(
        session, make_space(session, make_zone(session)), date(2026, 12, 1)
    )
    vehicle = session.get(Vehicle, allocation.vehicle_id)
    refused(session, lambda: session.delete(vehicle))


# Cards


def test_card_rules(session: Session) -> None:
    space = make_space(session, make_zone(session))
    allocation = make_allocation(session, space, date(2026, 12, 1))
    make_card(session, "0001", allocation)
    make_card(session, "0002")
    make_card(session, "0002", tenant_id=OTHER_TENANT)
    refused(session, lambda: make_card(session, "0002"))
    refused(session, lambda: make_card(session, "abc1"))
    refused(session, lambda: make_card(session, "0003", allocation, status="in_stock"))
    refused(session, lambda: make_card(session, "0004", status="lost"))
    # One active card per allocation, one active card per vehicle. Since 0017 (DC-51
    # decision 1) a locked card may sit next to the active one: a vehicle change with a new
    # card locks the old card on the same allocation.
    make_card(session, "0005", allocation, status="locked")
    refused(
        session,
        lambda: make_card(
            session, "0006", allocation, status="active", vehicle_id=make_vehicle(session).id
        ),
    )
    other = make_allocation(
        session, make_space(session, space_zone(session, space), "02"), date(2026, 12, 1)
    )
    refused(
        session,
        lambda: make_card(session, "0007", other, vehicle_id=allocation.vehicle_id),
    )
    make_card(session, "0008", allocation, status="lost")
    make_card(session, "0009", status="retired")


def space_zone(session: Session, space: Space) -> Zone:
    return session.get(Zone, space.zone_id)


# Tenancy and row-level security


def test_insert_without_tenant_fails(session: Session) -> None:
    refused(session, lambda: session.add(Zone(name="C1", vehicle_type="car")))


def test_another_tenant_sees_no_rows(pg_engine: Engine) -> None:
    with Session(pg_engine) as session:
        schema = session.scalar(text("SELECT current_schema()"))
        parking_seed.seed(session)
        session.execute(
            text(
                "DO $$ BEGIN IF NOT EXISTS"
                " (SELECT FROM pg_roles WHERE rolname = 'parking_app_test')"
                " THEN CREATE ROLE parking_app_test NOLOGIN; END IF; END $$"
            )
        )
        session.execute(text(f'GRANT USAGE ON SCHEMA "{schema}" TO parking_app_test'))
        session.execute(
            text(f'GRANT SELECT, INSERT ON ALL TABLES IN SCHEMA "{schema}" TO parking_app_test')
        )
        session.commit()

    bebee, other = parking_seed.BEBEE_TENANT_ID, parking_seed.OTHER_TENANT_ID
    with Session(pg_engine) as session:
        session.execute(text("SET LOCAL ROLE parking_app_test"))
        set_tenant(session, other)
        tenants = set(session.scalars(select(Space.tenant_id)))
        assert tenants == {other}
        # Even asking for BeBee by id returns nothing under tenant B's session.
        assert (
            check_availability(session, bebee, VehicleType.CAR, date(2026, 11, 21)).free_count == 0
        )
        savepoint = session.begin_nested()
        with pytest.raises(Exception, match="row-level security"):
            session.add(Zone(tenant_id=bebee, name="Sneaky", vehicle_type="car"))
            session.flush()
        savepoint.rollback()
        session.rollback()

    with Session(pg_engine) as session:
        session.execute(text("SET LOCAL ROLE parking_app_test"))
        assert session.scalars(select(Space)).all() == []  # no tenant set: nothing visible


# Seed data


def test_seed_loads_twice_without_duplicates(session: Session) -> None:
    parking_seed.seed(session)
    parking_seed.seed(session)
    counts = (
        (Company, 6),
        (Member, 22),
        (Vehicle, 20),
        (Zone, 4),
        (Space, 18),
        (Allocation, 18),
        (Card, 24),
    )
    for model, expected in counts:
        assert session.scalar(select(func.count()).select_from(model)) == expected

    bebee = parking_seed.BEBEE_TENANT_ID
    statuses = dict(
        session.execute(
            select(Card.status, func.count()).where(Card.tenant_id == bebee).group_by(Card.status)
        ).all()
    )
    assert statuses == {"active": 6, "locked": 1, "lost": 1, "in_stock": 4}

    assert free_numbers(session, "car", date(2026, 11, 21), bebee) == ["C1-005"]
    assert free_numbers(session, "scooter", date(2026, 11, 21), bebee) == []
    assert free_numbers(session, "car", date(2027, 7, 1), bebee) == ["C1-002", "C1-005"]

    # Consistency: an active card always carries its allocation's current vehicle.
    mismatched = session.scalars(
        select(Card.code)
        .join(Allocation, Allocation.id == Card.allocation_id)
        .where(Card.status == "active", Card.vehicle_id != Allocation.vehicle_id)
    ).all()
    assert mismatched == []

    card = session.scalar(select(Card).where(Card.tenant_id == bebee, Card.code == "0006"))
    assert (card.issued_on, card.warranty_ends_on) == (date(2026, 9, 15), date(2027, 3, 15))


def test_free_space_zones_load_twice_and_are_all_free(session: Session) -> None:
    parking_seed.seed(session, free_spaces=True)
    parking_seed.seed(session, free_spaces=True)
    bebee = parking_seed.BEBEE_TENANT_ID
    # Per tenant: C1, S1 plus C2 (10 car spaces) and S2 (15 scooter spaces).
    assert session.scalar(select(func.count()).select_from(Zone)) == 8
    assert session.scalar(select(func.count()).select_from(Space)) == 18 + 2 * 25

    cars = check_availability(session, bebee, VehicleType.CAR, date(2026, 11, 21), limit=50)
    assert cars.free_count == 11  # C1-005 and C2-001 .. C2-010
    assert [c.number for c in cars.candidates] == ["C1-005"] + [f"C2-{n:03d}" for n in range(1, 11)]
    scooters = check_availability(session, bebee, VehicleType.SCOOTER, date(2026, 11, 21))
    assert scooters.free_count == 15
    assert scooters.candidates[0].number == "S2-001"
