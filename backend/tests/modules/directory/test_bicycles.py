"""A bicycle has no plate: Directory gives it a reference and saves it as a scooter."""

import uuid

import pytest
from pydantic import ValidationError

from deeco.core.exceptions import BusinessRuleError
from deeco.modules.directory import service
from deeco.modules.directory.schemas import VehicleCreate

MEMBER = uuid.uuid4()


def test_the_reference_passes_as_a_plate_and_is_told_apart() -> None:
    reference = service.bicycle_reference()
    assert service.is_bicycle_reference(reference.lower())
    assert service.check_plate_format(service.normalize_plate(reference))
    assert service.bicycle_reference("a") == service.bicycle_reference("a")
    assert not service.is_bicycle_reference("59-X1 234.56")


@pytest.mark.parametrize(
    "fields",
    [
        {"vehicle_type": "scooter"},
        {"vehicle_type": "scooter", "plate": "  "},
        {"vehicle_type": "car", "bicycle": True},
        {"vehicle_type": "scooter", "bicycle": True, "plate": "59-X1 234.56"},
    ],
)
def test_a_plate_or_a_bicycle(fields) -> None:
    with pytest.raises(ValidationError):
        VehicleCreate(member_id=MEMBER, **fields)
    assert VehicleCreate(member_id=MEMBER, vehicle_type="scooter", bicycle=True).plate is None


def test_a_bicycle_is_never_a_car() -> None:
    with pytest.raises(BusinessRuleError):
        service._check_bicycle_type("BIKE3F9A2C", "car")
    service._check_bicycle_type("BIKE3F9A2C", "scooter")
