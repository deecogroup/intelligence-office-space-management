from datetime import UTC, datetime

import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from deeco.modules.directory import service
from deeco.modules.directory.models import Company, Member, Vehicle
from deeco.modules.parking import seed as parking_seed

BEBEE = parking_seed.BEBEE_TENANT_ID
OTHER = parking_seed.OTHER_TENANT_ID


@pytest.mark.parametrize(
    ("raw", "plate", "valid"),
    [
        ("51A-123.45", "51A12345", True),
        (" 51a 12345 ", "51A12345", True),
        ("59-B1 234.56", "59B123456", True),
        ("30LD-012.34", "30LD01234", True),
        ("ABC-123", "ABC123", False),
        ("51A-12", "51A12", False),
        # Examples from #23.
        ("51F-123.45", "51F12345", True),
        ("59-X1 123.45", "59X112345", True),
        ("51f_12345", "51F12345", True),
        ("51F\N{EN DASH}123.45", "51F12345", True),
        ("51F\N{NO-BREAK SPACE}123.45\n", "51F12345", True),
        # Edges of the format.
        ("51A-1234", "51A1234", True),
        ("51AB-123.45", "51AB12345", True),
        ("51AB-123456", "51AB123456", False),
        ("51A-1234567", "51A1234567", False),
        ("5A-123.45", "5A12345", False),
        ("51A１２３４５", "51A１２３４５", False),
        # Other characters are kept, so they cannot turn one plate into another.
        ("29-MĐ1 123.45", "29MĐ112345", False),
        ("29-mđ1 123.45", "29MĐ112345", False),
        ("51A/123.45", "51A/12345", False),
    ],
)
def test_plate_normalising_and_format(raw: str, plate: str, valid: bool) -> None:
    assert service.normalize_plate(raw) == plate
    assert service.check_plate_format(plate) is valid


def test_format_check_needs_the_whole_value() -> None:
    assert not service.check_plate_format("51A12345\n")


@pytest.fixture
def seeded(session: Session) -> Session:
    parking_seed.seed(session)
    return session


def test_find_member_by_email_ignores_case_and_other_tenants(seeded: Session) -> None:
    member = service.find_member_by_email(seeded, BEBEE, "  ANH@acme.example ")
    assert member is not None
    assert (member.full_name, member.role) == ("Nguyễn Văn Anh", "administrator")
    company = service.get_company(seeded, BEBEE, member.company_id)
    assert company is not None and company.name == "Công ty TNHH Acme"
    other = service.find_member_by_email(seeded, OTHER, "anh@acme.example")
    assert other is not None and other.id != member.id
    assert service.find_member_by_email(seeded, BEBEE, "nobody@acme.example") is None


def test_find_vehicle_by_plate_however_it_is_written(seeded: Session) -> None:
    vehicle = service.find_vehicle_by_plate(seeded, BEBEE, "51a 123 45")
    assert vehicle is not None
    assert (vehicle.plate_raw, vehicle.brand_model, vehicle.vehicle_type) == (
        "51A-123.45",
        "Toyota Vios",
        "car",
    )
    assert vehicle.plate_verified
    # Khanh's replaced scooter is deactivated, so it is not found by plate.
    assert service.find_vehicle_by_plate(seeded, BEBEE, "59-D3 111.22") is None
    assert service.find_vehicle_by_plate(seeded, BEBEE, "59-D3 456.78") is not None


def test_bulk_lookups_include_deactivated_rows_and_skip_unknown_ids(seeded: Session) -> None:
    old = parking_seed.seed_id(BEBEE, "vehicle:scooter-khanh-old")
    unknown = parking_seed.seed_id(BEBEE, "vehicle:none")
    vehicles = service.get_vehicles(seeded, BEBEE, [old, unknown])
    assert list(vehicles) == [old]
    assert vehicles[old].deactivated_at is not None
    # Another tenant's id is not returned.
    assert service.get_vehicles(seeded, OTHER, [old]) == {}


def refused(session: Session, row) -> None:
    savepoint = session.begin_nested()
    with pytest.raises(IntegrityError):
        session.add(row)
        session.flush()
    savepoint.rollback()


def test_directory_constraints(seeded: Session) -> None:
    acme = parking_seed.seed_id(BEBEE, "company:acme")
    anh = parking_seed.seed_id(BEBEE, "member:anh")
    refused(seeded, Company(tenant_id=BEBEE, name="công ty tnhh acme"))
    refused(
        seeded, Member(tenant_id=BEBEE, company_id=acme, full_name="X", email="anh@acme.example")
    )
    refused(seeded, Member(tenant_id=BEBEE, company_id=acme, full_name="X", email="Up@x.example"))
    duplicate_plate = dict(
        tenant_id=BEBEE,
        member_id=anh,
        plate="51A12345",
        plate_raw="51A12345",
        plate_verified=True,
        vehicle_type="car",
    )
    refused(seeded, Vehicle(**duplicate_plate))
    refused(seeded, Vehicle(**{**duplicate_plate, "plate": "51B00001", "vehicle_type": "truck"}))
    # The deactivated scooter's plate may be registered again.
    seeded.add(Vehicle(**{**duplicate_plate, "plate": "59D311122", "vehicle_type": "scooter"}))
    seeded.flush()
    # Deactivating needs a reason.
    refused(seeded, Company(tenant_id=BEBEE, name="Gone", deactivated_at=datetime.now(UTC)))
