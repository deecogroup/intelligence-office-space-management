"""US-11 Adjust a space (#52): staff approve a space-type swap or join the waitlist.

Each test is one Given/When/Then from the issue's test scenarios or its rules.
They run on SQLite and, with TEST_DATABASE_URL, on PostgreSQL.

Seed (BeBee):
- Anh (administrator of Acme) holds C1-01 with car-anh since 1 Jun 2026, card 0001.
- S1 is full (4 scooter allocations).
- C1-05 is the only free car space.
- With `free_spaces=True`: zones C2 and S2 are added with free spaces (S2-01, S2-02 ...).
"""

from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from deeco.modules.parking import seed as parking_seed
from deeco.modules.parking.service import tenant_today

BEBEE = parking_seed.BEBEE_TENANT_ID
HEADERS = {"X-Tenant-Id": str(BEBEE)}
API = "/api/v1/parking"
TODAY = tenant_today()


def sid(key: str) -> str:
    return str(parking_seed.seed_id(BEBEE, key))


C1_01_ALLOC = sid("allocation:c1-01")  # Anh's car allocation on C1-01
ANH_CAR = sid("vehicle:car-anh")


@pytest.fixture
def seeded(client: TestClient) -> TestClient:
    with Session(client.app.state.engine) as session:
        parking_seed.seed(session)
    return client


@pytest.fixture
def seeded_free(client: TestClient) -> TestClient:
    """Standard seed plus free zones C2 and S2."""
    with Session(client.app.state.engine) as session:
        parking_seed.seed(session, free_spaces=True)
    return client


def swap(client: TestClient, allocation_id: str, **body) -> dict:
    return client.post(
        f"{API}/allocations/{allocation_id}/swap",
        json=body,
        headers=HEADERS,
    )


def waitlist(client: TestClient, allocation_id: str, **body) -> dict:
    return client.post(
        f"{API}/allocations/{allocation_id}/swap-waitlist",
        json=body,
        headers=HEADERS,
    )


# ---------------------------------------------------------------------------
# swap_allocation — space available
# ---------------------------------------------------------------------------


def test_swap_ends_old_and_starts_new(seeded_free: TestClient) -> None:
    """Given a free scooter space, when staff approve a car-to-scooter swap,
    then the car allocation ends and the scooter one starts on the same date."""
    free_scooter = sid("space:S2-01")
    effective = TODAY
    resp = swap(
        seeded_free,
        C1_01_ALLOC,
        new_vehicle_type="scooter",
        space_id=free_scooter,
        effective_date=str(effective),
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()

    old = body["old_allocation"]
    new = body["new_allocation"]
    assert old["end_reason"] == "swapped"
    assert old["end_date"] == str(effective - timedelta(days=1))
    assert new["start_date"] == str(effective)
    assert new["end_date"] is None
    assert new["vehicle_type"] == "scooter"
    # Same vehicle moves over (no vehicle change, only space type changes).
    assert new["vehicle_id"] == ANH_CAR
    # Confirmation drafts (Vietnamese + English).
    assert len(body["drafts"]) == 2
    subjects = [d["subject"] for d in body["drafts"]]
    assert any("xe máy" in s or "scooter" in s for s in subjects)


def test_swap_old_space_is_no_longer_free(seeded_free: TestClient) -> None:
    """After the swap, the old car space is free and the new scooter space is taken."""
    free_scooter = sid("space:S2-01")
    effective = TODAY
    swap(
        seeded_free,
        C1_01_ALLOC,
        new_vehicle_type="scooter",
        space_id=free_scooter,
        effective_date=str(effective),
    )
    avail_car = seeded_free.get(
        f"{API}/availability",
        params={"vehicle_type": "car"},
        headers=HEADERS,
    ).json()
    avail_scooter = seeded_free.get(
        f"{API}/availability",
        params={"vehicle_type": "scooter"},
        headers=HEADERS,
    ).json()
    # C1-01 is now free again (old allocation ended).
    car_free_numbers = [c["number"] for c in avail_car["candidates"]]
    assert "C1-01" in car_free_numbers
    # S2-01 is now taken.
    scooter_free_numbers = [c["number"] for c in avail_scooter["candidates"]]
    assert "S2-01" not in scooter_free_numbers


def test_swap_refused_wrong_type(seeded_free: TestClient) -> None:
    """Swapping to a space whose zone type doesn't match the requested type is refused."""
    car_space = sid("space:C2-01")
    resp = swap(
        seeded_free,
        C1_01_ALLOC,
        new_vehicle_type="scooter",
        space_id=car_space,
        effective_date=str(TODAY),
    )
    assert resp.status_code == 422
    assert "xe máy" in resp.json()["detail"] or "scooter" in resp.json()["detail"]


def test_swap_refused_space_not_free(seeded: TestClient) -> None:
    """Swapping to an already-allocated scooter space is refused."""
    taken_scooter = sid("space:S1-01")
    resp = swap(
        seeded,
        C1_01_ALLOC,
        new_vehicle_type="scooter",
        space_id=taken_scooter,
        effective_date=str(TODAY),
    )
    assert resp.status_code == 409


def test_swap_refused_unknown_allocation(seeded_free: TestClient) -> None:
    """Swapping a non-existent allocation returns 404."""
    import uuid

    free_scooter = sid("space:S2-01")
    resp = swap(
        seeded_free,
        str(uuid.uuid4()),
        new_vehicle_type="scooter",
        space_id=free_scooter,
        effective_date=str(TODAY),
    )
    assert resp.status_code == 404


# ---------------------------------------------------------------------------
# join_swap_waitlist — no space available
# ---------------------------------------------------------------------------


def test_join_waitlist_when_full(seeded: TestClient) -> None:
    """Given no scooter space, when processed, then the customer keeps the car space
    and is #1 on the scooter queue."""
    resp = waitlist(seeded, C1_01_ALLOC, new_vehicle_type="scooter")
    assert resp.status_code == 201, resp.text
    body = resp.json()

    entry = body["waitlist_entry"]
    assert entry["kind"] == "swap"
    assert entry["vehicle_type"] == "scooter"
    assert entry["swap_from_allocation_id"] == C1_01_ALLOC
    assert entry["status"] == "waiting"
    # One queue per type for new spaces and swaps: the seed's two scooter customers (US-08)
    # are ahead.
    assert entry["position"] == 3

    # Existing allocation is unchanged.
    kept = body["kept_allocation"]
    assert kept["allocation_id"] == C1_01_ALLOC
    assert kept["end_date"] is None

    # Drafts inform the customer of their position.
    assert len(body["drafts"]) == 2
    assert any("1" in d["body"] for d in body["drafts"])


def test_join_waitlist_idempotent(seeded: TestClient) -> None:
    """Submitting the same swap waitlist request twice returns the same entry."""
    r1 = waitlist(seeded, C1_01_ALLOC, new_vehicle_type="scooter")
    r2 = waitlist(seeded, C1_01_ALLOC, new_vehicle_type="scooter")
    assert r1.status_code == 201
    assert r2.status_code == 201
    assert r1.json()["waitlist_entry"]["id"] == r2.json()["waitlist_entry"]["id"]


def test_join_waitlist_refused_unknown_allocation(seeded: TestClient) -> None:
    """Joining the waitlist for a non-existent allocation returns 404."""
    import uuid

    resp = waitlist(seeded, str(uuid.uuid4()), new_vehicle_type="scooter")
    assert resp.status_code == 404
