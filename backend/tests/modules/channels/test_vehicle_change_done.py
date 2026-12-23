"""DC-88: a Change vehicle request records the vehicle change it led to.

Parking saves the request's id on the vehicle history row `change_vehicle` writes, and the
proposal lists those changes (`done_changes`) in place of the staff app's guess from the
vehicle history. A change made in the admin portal, or from another request, is not shown.
"""

import uuid

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from deeco.core.tenancy import set_tenant
from deeco.modules.parking.models import AllocationVehicle

from .test_vehicle_change import (
    BEBEE,
    HEADERS,
    add_vehicle,
    propose,
    request_for,
    seeded,  # noqa: F401 (fixture)
    sid,
)


def change(client: TestClient, new: str, request_id: str | None = None, **fields):
    body = {"new_vehicle_id": new, "effective_date": fields.pop("effective_date", None), **fields}
    if body["effective_date"] is None:
        body["effective_date"] = propose(client, request_for(client)).json()["effective_date"]
    if request_id is not None:
        body["source_request_id"] = request_id
    response = client.post(
        f"/api/v1/parking/allocations/{sid('allocation:s1-01')}/vehicle-change",
        json=body,
        headers=HEADERS,
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_an_approved_change_shows_on_its_request(seeded: TestClient) -> None:  # noqa: F811
    new = add_vehicle(seeded)
    request_id = request_for(seeded)
    before = propose(seeded, request_id).json()
    assert before["done_changes"] == []

    change(seeded, new, request_id, effective_date=before["effective_date"], card_action="replace")

    done = propose(seeded, request_id).json()["done_changes"]
    assert len(done) == 1
    (row,) = done
    assert row["allocation_id"] == sid("allocation:s1-01")
    assert (row["old_vehicle"]["plate"], row["new_vehicle"]["plate"]) == (
        "59-B1 234.56",
        "59-K1 777.88",
    )
    assert row["card_action"] == "replace"
    assert row["effective_date"] == before["effective_date"]
    assert row["space_number"] and row["zone_name"]
    assert row["changed_by"] and row["changed_at"]
    # Stored on the history row, not only in the audit log.
    with Session(seeded.app.state.engine) as session:
        set_tenant(session, BEBEE)
        saved = session.scalars(
            select(AllocationVehicle).where(AllocationVehicle.vehicle_id == uuid.UUID(new))
        ).one()
        assert (str(saved.source_request_id), saved.card_action) == (request_id, "replace")


def test_a_double_submit_shows_one_change(seeded: TestClient) -> None:  # noqa: F811
    new = add_vehicle(seeded)
    request_id = request_for(seeded)
    date = propose(seeded, request_id).json()["effective_date"]
    change(seeded, new, request_id, effective_date=date)
    assert change(seeded, new, request_id, effective_date=date)["already_saved"] is True
    done = propose(seeded, request_id).json()["done_changes"]
    assert [d["card_action"] for d in done] == ["keep"]


def test_a_change_from_the_admin_portal_is_not_shown_on_the_request(
    seeded: TestClient,  # noqa: F811
) -> None:
    """The new plate is on the space and saved after the request came in, but staff made
    the change without the request: the request does not claim it."""
    new = add_vehicle(seeded)
    request_id = request_for(seeded)
    date = propose(seeded, request_id).json()["effective_date"]
    change(seeded, new, effective_date=date)
    assert propose(seeded, request_id).json()["done_changes"] == []


def test_a_change_from_another_request_is_not_shown(seeded: TestClient) -> None:  # noqa: F811
    new = add_vehicle(seeded)
    first, second = request_for(seeded), request_for(seeded)
    date = propose(seeded, first).json()["effective_date"]
    change(seeded, new, first, effective_date=date)
    assert len(propose(seeded, first).json()["done_changes"]) == 1
    assert propose(seeded, second).json()["done_changes"] == []
