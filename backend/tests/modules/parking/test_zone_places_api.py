"""DC-70 and DC-98: zones managed by their number of places, with numbers made by code
(`<zone>-<nnn>`), and registrations that take the first free space of a zone or of the
vehicle's type.

They run on SQLite and, with TEST_DATABASE_URL, on PostgreSQL.

Seed (BeBee): C1 (cars) has C1-001 and C1-002 held, C1-003 booked from 1 Jan 2027, C1-004
disabled ("Pillar repair") and C1-005 free. S1 (scooters) has S1-001 to S1-004, all held;
two scooter customers are waiting.
"""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update
from sqlalchemy.orm import Session

from deeco.core.exceptions import ConflictError
from deeco.core.tenancy import set_tenant
from deeco.modules.parking import seed as parking_seed
from deeco.modules.parking import service
from deeco.modules.parking.models import SpaceHold
from deeco.modules.parking.service import tenant_today

BEBEE = parking_seed.BEBEE_TENANT_ID
HEADERS = {"X-Tenant-Id": str(BEBEE)}
OTHER = {"X-Tenant-Id": str(parking_seed.OTHER_TENANT_ID)}
API = "/api/v1/parking"
TODAY = tenant_today()


def sid(key: str) -> str:
    return str(parking_seed.seed_id(BEBEE, key))


C1 = sid("zone:C1")
S1 = sid("zone:S1")


@pytest.fixture
def seeded(client: TestClient) -> TestClient:
    with Session(client.app.state.engine) as session:
        parking_seed.seed(session)
    return client


def post(client: TestClient, path: str, body: dict, headers=HEADERS):
    return client.post(f"{API}/{path}", json=body, headers=headers)


def spaces_in(client: TestClient, zone_id: str, headers=HEADERS) -> list[dict]:
    rows = client.get(f"{API}/spaces", headers=headers).json()
    return [s for s in rows if s["zone_id"] == zone_id]


def zone(client: TestClient, zone_id: str) -> dict:
    return next(z for z in client.get(f"{API}/zones", headers=HEADERS).json() if z["id"] == zone_id)


def new_zone(
    client: TestClient, places: int = 50, name: str = "S2", vehicle_type: str = "scooter"
) -> dict:
    body = {"name": name, "vehicle_type": vehicle_type, "capacity": places}
    response = post(client, "zones", body)
    assert response.status_code == 201, response.text
    return response.json()


def set_places(client: TestClient, zone_id: str, places: int):
    return client.patch(f"{API}/zones/{zone_id}", json={"capacity": places}, headers=HEADERS)


def register(client: TestClient, **fields):
    body = {
        "vehicle_id": sid("vehicle:car-em"),
        "start_date": str(TODAY),
        "confirm_short_notice": True,
        "issue_card": False,
    } | fields
    return post(client, "allocations", body)


def new_scooter(client: TestClient) -> str:
    """A scooter for Em (Acme) with no space yet; every seed scooter already parks."""
    response = client.post(
        "/api/v1/directory/vehicles",
        json={
            "member_id": sid("member:em"),
            "plate": "59-X1 999.99",
            "vehicle_type": "scooter",
        },
        headers=HEADERS,
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


# Places


def test_a_zone_is_made_with_its_places(seeded: TestClient) -> None:
    made = new_zone(seeded)
    assert (made["space_count"], made["places"]) == (50, 50)
    numbers = [s["number"] for s in spaces_in(seeded, made["id"])]
    assert numbers[:2] == ["S2-001", "S2-002"] and numbers[-1] == "S2-050"
    # The two waiting scooter customers are offered the first places.
    assert made["offered_count"] == 2
    assert [s["number"] for s in spaces_in(seeded, made["id"]) if s["hold"]] == [
        "S2-001",
        "S2-002",
    ]


def test_growing_and_shrinking_a_zone(seeded: TestClient) -> None:
    made = new_zone(seeded, places=5)
    # S2-001 and S2-002 are offered to the waitlist; a registration takes S2-003.
    register(seeded, vehicle_id=new_scooter(seeded), zone_id=made["id"])
    grown = set_places(seeded, made["id"], 8)
    assert grown.status_code == 200, grown.text
    assert (grown.json()["space_count"], grown.json()["places"]) == (8, 8)
    # Shrinking takes free places from the top: S2-008 to S2-004 are free and never used.
    shrunk = set_places(seeded, made["id"], 3)
    assert shrunk.status_code == 200, shrunk.text
    assert [s["number"] for s in spaces_in(seeded, made["id"])] == ["S2-001", "S2-002", "S2-003"]
    # Held and in-use places stay: the zone cannot go below 3, and nothing changes.
    refused = set_places(seeded, made["id"], 1)
    assert refused.status_code == 422
    assert "sức chứa tối thiểu là 3" in refused.json()["detail"]
    assert zone(seeded, made["id"])["places"] == 3


def test_a_number_is_never_given_twice(seeded: TestClient) -> None:
    made = new_zone(seeded, places=3, name="C2", vehicle_type="car")
    assert set_places(seeded, made["id"], 1).status_code == 200
    assert set_places(seeded, made["id"], 3).status_code == 200
    # C2-002 and C2-003 were deleted (no history); the zone counts on from its highest number.
    assert [s["number"] for s in spaces_in(seeded, made["id"])] == ["C2-001", "C2-004", "C2-005"]


def test_a_place_with_history_is_blocked_not_deleted_and_comes_back(seeded: TestClient) -> None:
    made = new_zone(seeded, places=4)
    row = register(seeded, vehicle_id=new_scooter(seeded), zone_id=made["id"]).json()
    assert row["space_number"] == "S2-003"
    # Voided: S2-003 is free again but keeps its history.
    voided = seeded.post(
        f"{API}/allocations/{row['allocation_id']}/void", json={"reason": "Nhầm"}, headers=HEADERS
    )
    assert voided.status_code == 204
    # S2-001 and S2-002 are held for the waitlist; S2-004 (never used) is deleted, S2-003 is
    # blocked.
    shrunk = set_places(seeded, made["id"], 2)
    assert shrunk.status_code == 200, shrunk.text
    states = {
        s["number"]: (s["status"], s["disabled_reason"]) for s in spaces_in(seeded, made["id"])
    }
    assert states == {
        "S2-001": ("active", None),
        "S2-002": ("active", None),
        "S2-003": ("disabled", "Giảm sức chứa khu"),
    }
    assert shrunk.json()["places"] == 2
    # Growing puts S2-003 back first, then adds S2-005 (S2-004 is never given again).
    grown = set_places(seeded, made["id"], 4)
    assert grown.status_code == 200, grown.text
    states = {s["number"]: s["status"] for s in spaces_in(seeded, made["id"])}
    assert states == {
        "S2-001": "active",
        "S2-002": "active",
        "S2-003": "active",
        "S2-005": "active",
    }


def test_growing_puts_back_a_space_blocked_before_dc98(seeded: TestClient) -> None:
    # C1-004 was blocked by staff ("Pillar repair"); no screen can unblock it any more.
    assert zone(seeded, C1)["places"] == 4
    grown = set_places(seeded, C1, 5)
    assert grown.status_code == 200, grown.text
    assert (grown.json()["space_count"], grown.json()["places"]) == (5, 5)
    c1_004 = next(s for s in spaces_in(seeded, C1) if s["number"] == "C1-004")
    assert (c1_004["status"], c1_004["disabled_reason"]) == ("active", None)
    # Then new numbers follow the zone's highest.
    assert set_places(seeded, C1, 6).status_code == 200
    assert spaces_in(seeded, C1)[-1]["number"] == "C1-006"


def test_places_stay_within_the_tenant(seeded: TestClient) -> None:
    other = seeded.patch(f"{API}/zones/{C1}", json={"capacity": 9}, headers=OTHER)
    assert other.status_code == 404
    assert set_places(seeded, C1, 501).status_code == 422
    assert set_places(seeded, C1, -1).status_code == 422
    assert zone(seeded, C1)["places"] == 4


# Code picks the space


def test_without_a_zone_the_first_free_space_of_the_type_is_taken(seeded: TestClient) -> None:
    # C1-005 is the only free car space: C1-004 is disabled, C1-003 is booked from January.
    response = register(seeded)
    assert response.status_code == 201, response.text
    assert response.json()["space_number"] == "C1-005"
    # No car space is left.
    again = register(seeded, vehicle_id=sid("vehicle:car-chi"))
    assert again.status_code == 409
    assert "Không còn chỗ trống cho ô tô" in again.json()["detail"]


def test_a_zone_narrows_the_pick_and_must_fit_the_vehicle(seeded: TestClient) -> None:
    c2 = new_zone(seeded, places=2, name="C2", vehicle_type="car")
    assert register(seeded, zone_id=c2["id"]).json()["space_number"] == "C2-001"
    full = register(seeded, vehicle_id=sid("vehicle:car-chi"), zone_id=C1)
    assert full.json()["space_number"] == "C1-005"
    none_left = register(seeded, vehicle_id=sid("vehicle:car-dung"), zone_id=C1)
    assert none_left.status_code == 409
    assert "trong khu C1" in none_left.json()["detail"]
    scooter_zone = register(seeded, vehicle_id=sid("vehicle:car-dung"), zone_id=S1)
    assert scooter_zone.status_code == 422
    assert "dành cho xe máy" in scooter_zone.json()["detail"]
    both = register(seeded, zone_id=C1, space_id=sid("space:C1-05"))
    assert both.status_code == 422
    unknown = register(seeded, vehicle_id=sid("vehicle:car-dung"), zone_id=sid("zone:none"))
    assert unknown.status_code == 404


def test_spaces_held_for_the_waitlist_are_not_picked(seeded: TestClient) -> None:
    # Two scooter customers wait: the new S1-005 and S1-006 are held for them.
    assert set_places(seeded, S1, 7).status_code == 200
    response = register(seeded, vehicle_id=new_scooter(seeded))
    assert response.status_code == 201, response.text
    assert response.json()["space_number"] == "S1-007"


def test_a_space_held_for_someone_else_is_not_free_for_an_entry_or_request(
    seeded: TestClient,
) -> None:
    """C1-005, the only free car space, is held for another customer's request: a request
    with its own waitlist entry neither counts it nor gets it; the request it is held for
    does. The same the other way round: a space held for a waitlist entry is not free
    for a request."""
    other_request, own_request, own_entry = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    c1_05 = parking_seed.seed_id(BEBEE, "space:C1-05")
    acme = parking_seed.seed_id(BEBEE, "company:acme")
    binh = parking_seed.seed_id(BEBEE, "waitlist:binh-scooter")
    expires = datetime.now(UTC) + timedelta(days=1)
    engine = seeded.app.state.engine

    def c1_free(session: Session, **for_) -> int:
        counts = service.free_space_counts(session, BEBEE, "car", TODAY, **for_)
        return next(z.free_count for z in counts if z.zone_id == uuid.UUID(C1))

    with Session(engine) as session:
        set_tenant(session, BEBEE)
        session.add(
            SpaceHold(
                tenant_id=BEBEE,
                space_id=c1_05,
                request_id=other_request,
                company_id=acme,
                held_from=TODAY,
                expires_at=expires,
                status="offered",
                created_by="staff",
            )
        )
        session.flush()
        assert c1_free(session, for_entry_id=own_entry) == 0
        assert c1_free(session, for_entry_id=own_entry, for_request_id=own_request) == 0
        with pytest.raises(ConflictError):
            service.first_free_space(
                session, BEBEE, "car", TODAY, zone_id=uuid.UUID(C1), for_entry_id=own_entry
            )
        assert c1_free(session, for_request_id=other_request) == 1
        # Held for a waitlist entry instead: not free for a request, free for that entry.
        session.execute(
            update(SpaceHold)
            .where(SpaceHold.tenant_id == BEBEE, SpaceHold.space_id == c1_05)
            .values(status="expired")
        )
        session.add(
            SpaceHold(
                tenant_id=BEBEE,
                space_id=c1_05,
                waitlist_entry_id=binh,
                held_from=TODAY,
                expires_at=expires,
                status="offered",
                created_by="staff",
            )
        )
        session.flush()
        assert c1_free(session, for_request_id=own_request) == 0
        assert c1_free(session, for_entry_id=binh) == 1
        session.rollback()


def test_the_zone_picker_counts_free_spaces_per_zone(seeded: TestClient) -> None:
    c2 = new_zone(seeded, places=3, name="C2", vehicle_type="car")

    def free(**params) -> list[tuple[str, int]]:
        response = seeded.get(f"{API}/zones/free", params=params, headers=HEADERS)
        assert response.status_code == 200, response.text
        return [(z["zone_name"], z["free_count"]) for z in response.json()]

    assert free(vehicle_type="car") == [("C1", 1), ("C2", 3)]
    register(seeded, zone_id=c2["id"])
    assert free(vehicle_type="car") == [("C1", 1), ("C2", 2)]
    # From a day after C1-003's booking starts, it is still taken; S1 is full.
    assert free(vehicle_type="car", start_date="2027-02-01") == [("C1", 1), ("C2", 2)]
    assert free(vehicle_type="scooter") == [("S1", 0)]
    other = seeded.get(f"{API}/zones/free", params={"vehicle_type": "car"}, headers=OTHER)
    assert c2["id"] not in {z["zone_id"] for z in other.json()}
    bad = seeded.get(f"{API}/zones/free", params={"vehicle_type": "truck"}, headers=HEADERS)
    assert bad.status_code == 422


def test_edit_moves_a_registration_by_zone(seeded: TestClient) -> None:
    made = new_zone(seeded, places=5)
    row = register(seeded, vehicle_id=new_scooter(seeded), zone_id=made["id"]).json()
    other = new_zone(seeded, places=2, name="S3")
    moved = seeded.patch(
        f"{API}/allocations/{row['allocation_id']}", json={"zone_id": other["id"]}, headers=HEADERS
    )
    assert moved.status_code == 200, moved.text
    assert (moved.json()["zone_name"], moved.json()["space_number"]) == ("S3", "S3-001")
    # Its own zone is no move.
    same = seeded.patch(
        f"{API}/allocations/{row['allocation_id']}", json={"zone_id": other["id"]}, headers=HEADERS
    )
    assert same.json()["space_number"] == "S3-001"
    # Staff never pick a space.
    by_space = seeded.patch(
        f"{API}/allocations/{row['allocation_id']}",
        json={"space_id": row["space_id"]},
        headers=HEADERS,
    )
    assert by_space.status_code == 422


def test_a_free_zone_with_history_is_hidden_and_keeps_it(seeded: TestClient) -> None:
    made = new_zone(seeded, places=1, name="R2", vehicle_type="car")
    row = register(seeded, zone_id=made["id"]).json()
    space_id = row["space_id"]
    # In use: refused.
    refused = seeded.delete(f"{API}/zones/{made['id']}", headers=HEADERS)
    assert refused.status_code == 422
    assert "R2-001" in refused.json()["detail"]
    # Voided: free, but the registration stays as history.
    voided = seeded.post(
        f"{API}/allocations/{row['allocation_id']}/void", json={"reason": "Nhầm"}, headers=HEADERS
    )
    assert voided.status_code == 204
    deleted = seeded.delete(f"{API}/zones/{made['id']}", headers=HEADERS)
    assert deleted.status_code == 204, deleted.text
    # Hidden from zones, spaces and lookups; the space itself still exists, blocked, with
    # its number.
    zones = seeded.get(f"{API}/zones", headers=HEADERS).json()
    assert made["id"] not in {z["id"] for z in zones}
    assert space_id not in {s["id"] for s in seeded.get(f"{API}/spaces", headers=HEADERS).json()}
    kept = seeded.get(f"{API}/spaces/{space_id}", headers=HEADERS).json()
    assert (kept["status"], kept["number"]) == ("disabled", "R2-001")
    assert kept["zone_name"] == f"R2 (deleted {TODAY:%d/%m/%Y})"
    assert seeded.delete(f"{API}/zones/{made['id']}", headers=HEADERS).status_code == 404
    assert register(seeded, zone_id=made["id"]).status_code == 404
    assert set_places(seeded, made["id"], 3).status_code == 404
    # The name is free again; a second delete the same day gets its own name.
    again = new_zone(seeded, places=1, name="R2", vehicle_type="car")
    row2 = register(seeded, zone_id=again["id"]).json()
    seeded.post(
        f"{API}/allocations/{row2['allocation_id']}/void", json={"reason": "Nhầm"}, headers=HEADERS
    )
    assert seeded.delete(f"{API}/zones/{again['id']}", headers=HEADERS).status_code == 204
    kept2 = seeded.get(f"{API}/spaces/{row2['space_id']}", headers=HEADERS).json()
    assert kept2["zone_name"] == f"R2 (deleted {TODAY:%d/%m/%Y}) #2"
