"""The spaces a company holds. Companies have no space limit since 28 Dec 2026."""

import uuid
from datetime import timedelta

import pytest
from sqlalchemy.orm import Session

from deeco.core.exceptions import NotFoundError
from deeco.core.tenancy import set_tenant
from deeco.modules.directory import service as directory
from deeco.modules.directory.models import Company
from deeco.modules.directory.schemas import VehicleCreate
from deeco.modules.parking import seed as parking_seed
from deeco.modules.parking import service
from deeco.modules.parking.schemas import AllocationCreate

BEBEE = parking_seed.BEBEE_TENANT_ID
# After the 1-day card notice, so no confirmation is needed.
START = service.tenant_today() + timedelta(days=1)


def sid(key: str) -> uuid.UUID:
    return parking_seed.seed_id(BEBEE, key)


@pytest.fixture
def db(session: Session) -> Session:
    parking_seed.seed(session, free_spaces=True)
    set_tenant(session, BEBEE)
    return session


def test_a_company_takes_spaces_past_an_old_limit(db: Session) -> None:
    """A limit saved before they were removed stays in the table, and refuses nothing."""
    acme = sid("company:acme")
    db.get(Company, acme).car_space_limit = 2  # Acme holds 2 cars already
    db.commit()
    for n in (1, 2):
        plate = f"51H-10{n}.01"
        data = VehicleCreate(member_id=sid("member:giang"), plate=plate, vehicle_type="car")
        vehicle = directory.create_vehicle(db, BEBEE, data, "staff")
        service.create_allocation(
            db,
            BEBEE,
            AllocationCreate(vehicle_id=vehicle.id, start_date=START, issue_card=False),
            "staff",
        )
    assert service.company_spaces_held(db, BEBEE, acme).car == 4


def test_company_spaces_held_counts_each_type(db: Session) -> None:
    acme = service.company_spaces_held(db, BEBEE, sid("company:acme"))
    assert (acme.start, acme.car, acme.scooter) == (service.tenant_today(), 2, 2)
    # Lotus: Dung's car counts, whether its registration has started or starts later.
    lotus = service.company_spaces_held(db, BEBEE, sid("company:lotus"))
    assert (lotus.car, lotus.scooter) == (1, 2)
    orchid = service.company_spaces_held(db, BEBEE, sid("company:orchid"))
    assert (orchid.car, orchid.scooter) == (0, 0)
    with pytest.raises(NotFoundError):
        service.company_spaces_held(db, BEBEE, uuid.uuid4())
