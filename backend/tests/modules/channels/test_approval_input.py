"""US-07: an approval names an existing vehicle or the new one to add, never both."""

import uuid

import pytest
from pydantic import ValidationError

from deeco.modules.channels.schemas import ApproveInput

BASE = {
    "space_id": str(uuid.uuid4()),
    "start_date": "2026-12-15",
    "card_code": "0009",
    "reply_body": "Dear customer, your space is confirmed.",
    "idempotency_key": "approve-key-1",
}
NEW = {"plate": "51B1-129.97", "vehicle_type": "car", "brand_model": None}


def test_an_existing_vehicle_or_a_new_one_is_accepted() -> None:
    assert ApproveInput.model_validate(BASE | {"vehicle_id": str(uuid.uuid4())}).new_vehicle is None
    made = ApproveInput.model_validate(BASE | {"new_vehicle": NEW})
    assert made.vehicle_id is None and made.new_vehicle is not None


@pytest.mark.parametrize(
    "vehicle",
    [{}, {"vehicle_id": str(uuid.uuid4()), "new_vehicle": NEW}],
)
def test_neither_or_both_is_refused(vehicle: dict) -> None:
    with pytest.raises(ValidationError, match="either vehicle_id or new_vehicle"):
        ApproveInput.model_validate(BASE | vehicle)


def test_the_new_vehicle_needs_car_or_scooter() -> None:
    with pytest.raises(ValidationError):
        ApproveInput.model_validate(BASE | {"new_vehicle": NEW | {"vehicle_type": "bus"}})
