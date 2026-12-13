"""US-10 change vehicle (#51): the database side, on PostgreSQL only.

The vehicle history table's exclusion constraints, row-level security, the migration that
fills the history of existing allocations, and the billing scenario (one allocation bills
one month).
"""

import os
import uuid
from datetime import date

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from deeco.core.tenancy import set_tenant
from deeco.modules.directory import service as directory
from deeco.modules.directory.schemas import VehicleCreate
from deeco.modules.parking import seed as parking_seed
from deeco.modules.parking.models import AllocationVehicle
from deeco.modules.parking.schemas import AllocationCreate, VehicleChange
from deeco.modules.parking.service import change_vehicle, create_allocation, list_vehicles

BEBEE = parking_seed.BEBEE_TENANT_ID


def sid(key: str) -> uuid.UUID:
    return parking_seed.seed_id(BEBEE, key)


def new_scooter(session: Session, plate: str = "59-K1 777.88") -> uuid.UUID:
    vehicle = directory.create_vehicle(
        session,
        BEBEE,
        VehicleCreate(
            member_id=sid("member:giang"), plate=plate, vehicle_type="scooter", brand_model="Lead"
        ),
        "staff",
    )
    return vehicle.id


def seeded(session: Session) -> Session:
    parking_seed.seed(session, free_spaces=True)
    set_tenant(session, BEBEE)
    return session


# Scenario 2: a scooter allocation from 1 Nov and a vehicle change on 10 Nov bills one full
# month for November (US-20), because it stays one allocation.


def test_a_change_in_the_month_keeps_one_allocation_billed_a_full_month(session: Session) -> None:
    seeded(session)
    first, second = new_scooter(session), new_scooter(session, "59-K1 999.00")
    created = create_allocation(
        session,
        BEBEE,
        AllocationCreate(
            vehicle_id=first,
            space_id=sid("space:S2-01"),
            start_date=date(2026, 11, 1),
            confirm_short_notice=True,
        ),
        "staff",
    )
    changed = change_vehicle(
        session,
        BEBEE,
        created.allocation_id,
        VehicleChange(
            new_vehicle_id=second, effective_date=date(2026, 11, 10), confirm_past_date=True
        ),
        "staff",
    )
    assert changed.allocation.allocation_id == created.allocation_id
    assert [(h.vehicle_id, h.valid_from, h.valid_to) for h in changed.history] == [
        (first, date(2026, 11, 1), date(2026, 11, 9)),
        (second, date(2026, 11, 10), None),
    ]
    november = [
        row
        for row in list_vehicles(
            session,
            BEBEE,
            on_date=date(2026, 11, 1),
            to_date=date(2026, 11, 30),
            limit=500,
            with_period_plates=True,
        )
        if row.space_number == "S2-001"
    ]
    # One allocation in November, billed from its start: a full month, not 1.5 months.
    assert len(november) == 1
    assert (november[0].allocation_id, november[0].first_month) == (created.allocation_id, "full")
    assert november[0].vehicle_id == second
    # The change inside the month is shown as old -> new, so the notice line can name both.
    assert november[0].period_plates == ["59-K1 777.88", "59-K1 999.00"]


# The exclusion constraints refuse what the code checks, should two approvals race.


def history_row(allocation_id, vehicle_id, start, end=None) -> AllocationVehicle:
    return AllocationVehicle(
        tenant_id=BEBEE,
        allocation_id=allocation_id,
        vehicle_id=vehicle_id,
        valid_from=start,
        valid_to=end,
        changed_by="staff",
    )


def test_one_plate_cannot_be_on_two_spaces_on_one_day(session: Session) -> None:
    seeded(session)
    # Giang's scooter is on S1-001 from 1 May 2026; S1-004 is Linh's allocation.
    savepoint = session.begin_nested()
    with pytest.raises(IntegrityError, match="ex_parking_allocation_vehicles_vehicle_id_dates"):
        session.add(
            history_row(sid("allocation:s1-04"), sid("vehicle:scooter-giang"), date(2026, 12, 1))
        )
        session.flush()
    savepoint.rollback()


def test_one_allocation_cannot_have_two_vehicles_on_one_day(session: Session) -> None:
    seeded(session)
    vehicle = new_scooter(session)
    set_tenant(session, BEBEE)
    savepoint = session.begin_nested()
    with pytest.raises(IntegrityError, match="ex_parking_allocation_vehicles_allocation_id_dates"):
        session.add(history_row(sid("allocation:s1-01"), vehicle, date(2026, 12, 1)))
        session.flush()
    savepoint.rollback()


def test_voided_history_rows_are_ignored(session: Session) -> None:
    seeded(session)
    # C1-005's voided allocation (Em's car, open-ended from 1 Nov) has a voided history row.
    voided = session.scalars(
        select(AllocationVehicle).where(
            AllocationVehicle.allocation_id == sid("allocation:c1-05-voided")
        )
    ).all()
    assert [(v.valid_to, v.voided_at is not None) for v in voided] == [(None, True)]
    # The same car can hold the space again: the voided row blocks nothing.
    created = create_allocation(
        session,
        BEBEE,
        AllocationCreate(
            vehicle_id=sid("vehicle:car-em"),
            space_id=sid("space:C1-05"),
            start_date=date(2030, 1, 1),
            issue_card=False,
        ),
        "staff",
    )
    assert created.space_number == "C1-005"


def test_another_tenant_sees_no_history_rows(pg_engine: Engine) -> None:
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

    other = parking_seed.OTHER_TENANT_ID
    with Session(pg_engine) as session:
        session.execute(text("SET LOCAL ROLE parking_app_test"))
        set_tenant(session, other)
        tenants = set(session.scalars(select(AllocationVehicle.tenant_id)))
        assert tenants == {other}
        savepoint = session.begin_nested()
        with pytest.raises(Exception, match="row-level security"):
            session.add(
                history_row(sid("allocation:s1-01"), sid("vehicle:scooter-giang"), date(2031, 1, 1))
            )
            session.flush()
        savepoint.rollback()
        session.rollback()


# Migration 0017 fills the history of the allocations that already exist.


@pytest.fixture
def schema_at_0016() -> tuple[Config, Engine]:
    test_url = os.getenv("TEST_DATABASE_URL")
    if not test_url:
        pytest.skip("Parking tests need PostgreSQL: set TEST_DATABASE_URL")
    url = make_url(test_url)
    schema = "test_" + uuid.uuid4().hex
    admin = create_engine(url)
    with admin.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    url = url.update_query_dict({"options": f"-csearch_path={schema}"})
    database_url = url.render_as_string(hide_password=False)
    config = Config("alembic.ini")
    config.attributes["database_url"] = database_url
    engine = create_engine(database_url)
    try:
        command.upgrade(config, "0016")
        yield config, engine
    finally:
        engine.dispose()
        with admin.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


def test_migration_writes_the_first_history_row_of_existing_allocations(schema_at_0016) -> None:
    config, engine = schema_at_0016
    tenant = uuid.uuid4()
    ids = {k: uuid.uuid4() for k in ("company", "member", "vehicle", "zone", "space", "a1", "a2")}
    with engine.begin() as connection:
        connection.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": str(tenant)})
        insert = [
            ("directory_companies", "id, tenant_id, name", ":company, :t, 'Co'"),
            (
                "directory_members",
                "id, tenant_id, company_id, full_name, email",
                ":member, :t, :company, 'M', 'm@x.example'",
            ),
            (
                "directory_vehicles",
                "id, tenant_id, member_id, plate, plate_raw, plate_verified, vehicle_type",
                ":vehicle, :t, :member, '59K177788', '59-K1 777.88', true, 'scooter'",
            ),
            ("parking_zones", "id, tenant_id, name, vehicle_type", ":zone, :t, 'S1', 'scooter'"),
            ("parking_spaces", "id, tenant_id, zone_id, number", ":space, :t, :zone, '01'"),
            (
                "parking_allocations",
                "id, tenant_id, space_id, member_id, vehicle_id, company_id, start_date,"
                " end_date, approved_by",
                ":a1, :t, :space, :member, :vehicle, :company, '2026-01-01', '2026-03-31',"
                " 'staff-7'",
            ),
            (
                "parking_allocations",
                "id, tenant_id, space_id, member_id, vehicle_id, company_id, start_date,"
                " voided_at, voided_reason",
                ":a2, :t, :space, :member, :vehicle, :company, '2026-02-01', now(), 'Wrong'",
            ),
        ]
        params = {"t": tenant, **ids}
        for table, columns, values in insert:
            connection.execute(text(f"INSERT INTO {table} ({columns}) VALUES ({values})"), params)

    command.upgrade(config, "head")
    with engine.begin() as connection:
        connection.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": str(tenant)})
        rows = connection.execute(
            text(
                "SELECT allocation_id, vehicle_id, valid_from, valid_to, changed_by,"
                " voided_at IS NOT NULL FROM parking_allocation_vehicles ORDER BY valid_from"
            )
        ).all()
        forced = connection.scalar(
            text("SELECT relforcerowsecurity FROM pg_class WHERE relname = 'parking_allocations'")
        )
    assert rows == [
        (ids["a1"], ids["vehicle"], date(2026, 1, 1), date(2026, 3, 31), "staff-7", False),
        (ids["a2"], ids["vehicle"], date(2026, 2, 1), None, "system", True),
    ]
    # Row-level security on allocations is forced again after the backfill.
    assert forced is True
