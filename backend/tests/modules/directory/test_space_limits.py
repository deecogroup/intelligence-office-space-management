"""Company space limits: one per vehicle type, set by staff, read (and locked) by Parking."""

import threading
import uuid

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from deeco.core.exceptions import NotFoundError
from deeco.core.tenancy import set_tenant
from deeco.modules.directory import service
from deeco.modules.directory.models import Company
from deeco.modules.directory.schemas import CompanyCreate, CompanyUpdate
from deeco.modules.parking import seed as parking_seed

BEBEE = parking_seed.BEBEE_TENANT_ID
OTHER = parking_seed.OTHER_TENANT_ID
HEADERS = {"X-Tenant-Id": str(BEBEE)}
API = "/api/v1/directory/companies"


def sid(key: str, tenant_id: uuid.UUID = BEBEE) -> uuid.UUID:
    return parking_seed.seed_id(tenant_id, key)


ACME, LOTUS, ORCHID = sid("company:acme"), sid("company:lotus"), sid("company:orchid")


@pytest.fixture
def db(session: Session) -> Session:
    parking_seed.seed(session)
    set_tenant(session, BEBEE)
    return session


@pytest.fixture
def seeded(client: TestClient) -> TestClient:
    with Session(client.app.state.engine) as session:
        parking_seed.seed(session)
    return client


# Reading the limit


@pytest.mark.parametrize(
    ("company", "vehicle_type", "limit"),
    [
        (ACME, "car", 3),
        (ACME, "scooter", 3),
        (LOTUS, "car", 2),
        (LOTUS, "scooter", 2),
        (ORCHID, "car", None),
        (ORCHID, "scooter", None),
    ],
)
def test_limit_is_per_vehicle_type(db: Session, company, vehicle_type, limit) -> None:
    assert service.get_space_limit(db, BEBEE, company, vehicle_type) == limit
    assert service.get_space_limit(db, BEBEE, company, vehicle_type, lock=True) == limit


def test_unknown_company_is_not_found(db: Session) -> None:
    with pytest.raises(NotFoundError):
        service.get_space_limit(db, BEBEE, uuid.uuid4(), "car")


def test_another_tenants_company_is_not_found(db: Session) -> None:
    with pytest.raises(NotFoundError):
        service.get_space_limit(db, BEBEE, sid("company:acme", OTHER), "car")


def test_unknown_vehicle_type_is_a_programming_error(db: Session) -> None:
    with pytest.raises(ValueError):
        service.get_space_limit(db, BEBEE, ACME, "truck")


def test_deactivated_company_still_has_its_limit(db: Session) -> None:
    company = service.create_company(
        db, BEBEE, CompanyCreate(name="Công ty Cũ", car_space_limit=1), "staff"
    )
    service.deactivate_company(db, BEBEE, company.id, "Left the building", "staff")
    assert service.get_space_limit(db, BEBEE, company.id, "car") == 1


# Setting the limit


def test_limits_are_set_on_create_and_changed_or_cleared_on_update(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    entries: list[dict] = []
    monkeypatch.setattr(service, "audit", lambda _s, action, **kw: entries.append(kw))
    created = service.create_company(
        db, BEBEE, CompanyCreate(name="Công ty Mới", car_space_limit=0), "staff"
    )
    assert (created.car_space_limit, created.scooter_space_limit) == (0, None)

    updated = service.update_company(
        db, BEBEE, created.id, CompanyUpdate(car_space_limit=None, scooter_space_limit=4), "staff"
    )
    assert (updated.car_space_limit, updated.scooter_space_limit) == (None, 4)
    assert entries[-1]["before"] == {"car_space_limit": 0, "scooter_space_limit": None}
    assert entries[-1]["after"] == {"car_space_limit": None, "scooter_space_limit": 4}


def test_leaving_the_limits_out_of_an_update_keeps_them(db: Session) -> None:
    updated = service.update_company(db, BEBEE, ACME, CompanyUpdate(unit="Tầng 6"), "staff")
    assert (updated.car_space_limit, updated.scooter_space_limit) == (3, 3)


@pytest.mark.parametrize("value", [-1, 10_001, 1.5, "2", True])
def test_invalid_limits_are_refused(value) -> None:
    with pytest.raises(ValidationError):
        CompanyUpdate(car_space_limit=value)


def test_blank_limit_means_no_limit() -> None:
    assert CompanyUpdate(car_space_limit="").car_space_limit is None


def test_database_refuses_a_negative_limit(db: Session) -> None:
    company = db.get(Company, ACME)
    company.scooter_space_limit = -1
    with pytest.raises(IntegrityError):
        db.flush()
    db.rollback()


# Locking for Parking


def test_a_locked_limit_makes_a_second_allocation_wait(pg_engine: Engine) -> None:
    """Two allocations for one company are counted one after the other."""
    with Session(pg_engine) as setup:
        parking_seed.seed(setup)

    def read_with_lock(done: threading.Event) -> None:
        with Session(pg_engine) as second:
            set_tenant(second, BEBEE)
            service.get_space_limit(second, BEBEE, ACME, "car", lock=True)
            done.set()
            second.rollback()

    with Session(pg_engine) as first:
        set_tenant(first, BEBEE)
        assert service.get_space_limit(first, BEBEE, ACME, "car", lock=True) == 3
        done = threading.Event()
        waiting = threading.Thread(target=read_with_lock, args=(done,))
        waiting.start()
        try:
            assert not done.wait(1), "the second reader did not wait for the lock"
        finally:
            first.commit()
        assert done.wait(20)
        waiting.join(20)


def test_without_lock_nothing_waits(pg_engine: Engine) -> None:
    with Session(pg_engine) as setup:
        parking_seed.seed(setup)
    with Session(pg_engine) as first, Session(pg_engine) as second:
        set_tenant(first, BEBEE)
        set_tenant(second, BEBEE)
        service.get_space_limit(first, BEBEE, ACME, "car", lock=True)
        assert service.get_space_limit(second, BEBEE, ACME, "car") == 3


# API


def test_api_lists_sets_and_clears_limits(seeded: TestClient) -> None:
    listed = {c["name"]: c for c in seeded.get(API, headers=HEADERS).json()}
    acme = listed["Công ty TNHH Acme"]
    assert (acme["car_space_limit"], acme["scooter_space_limit"]) == (3, 3)

    changed = seeded.patch(
        f"{API}/{ACME}", json={"car_space_limit": 5, "scooter_space_limit": None}, headers=HEADERS
    )
    assert changed.status_code == 200
    assert (changed.json()["car_space_limit"], changed.json()["scooter_space_limit"]) == (5, None)

    refused = seeded.patch(f"{API}/{ACME}", json={"car_space_limit": -1}, headers=HEADERS)
    assert refused.status_code == 422
