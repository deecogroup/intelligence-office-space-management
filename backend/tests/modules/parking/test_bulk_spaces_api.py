"""DC-70: manage many spaces at once — add a range, pick a free space automatically, block,
unblock and delete several spaces, and capacity-only zones.

They run on SQLite and, with TEST_DATABASE_URL, on PostgreSQL.

Seed (BeBee): C1 (cars) has C1-01 and C1-02 held, C1-03 booked from 1 Jan 2027, C1-04
disabled and C1-05 free. S1 (scooters) has S1-01 to S1-04, all held; two scooter customers
are waiting.
"""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from deeco.modules.parking import seed as parking_seed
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


# Add a range


def test_a_range_adds_every_space_and_skips_the_ones_the_zone_has(seeded: TestClient) -> None:
    response = post(seeded, "spaces/range", {"zone_id": S1, "first": "s1-01", "last": "S1-10"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["duplicates"] == ["S1-01", "S1-02", "S1-03", "S1-04"]
    assert body["added"] == [f"S1-{n:02d}" for n in range(5, 11)]
    numbers = sorted(s["number"] for s in spaces_in(seeded, S1))
    assert numbers == [f"S1-{n:02d}" for n in range(1, 11)]
    # The two waiting scooter customers are offered the first new spaces.
    held = [s["number"] for s in spaces_in(seeded, S1) if s["hold"]]
    assert held == ["S1-05", "S1-06"]


def test_a_range_keeps_the_first_numbers_width(seeded: TestClient) -> None:
    body = post(seeded, "spaces/range", {"zone_id": C1, "first": "C1-099", "last": "C1-101"}).json()
    assert body["added"] == ["C1-099", "C1-100", "C1-101"]


@pytest.mark.parametrize(
    ("first", "last", "message"),
    [
        ("S1-10", "S1-05", "nhỏ hơn hoặc bằng"),
        ("S1-05", "S2-10", "cùng phần chữ"),
        ("S1-A", "S1-B", "kết thúc bằng chữ số"),
        ("S1-0001", "S1-0501", "tối đa 500"),
        ("S1 05", "S1 10", "không hợp lệ"),
    ],
)
def test_a_wrong_range_is_refused(seeded: TestClient, first: str, last: str, message: str) -> None:
    response = post(seeded, "spaces/range", {"zone_id": S1, "first": first, "last": last})
    assert response.status_code == 422
    assert message in response.json()["detail"]
    assert len(spaces_in(seeded, S1)) == 4


def test_a_range_needs_a_zone_of_the_tenant(seeded: TestClient) -> None:
    body = {"zone_id": S1, "first": "S1-05", "last": "S1-06"}
    assert post(seeded, "spaces/range", body, headers=OTHER).status_code == 404
    unknown = body | {"zone_id": sid("zone:none")}
    assert post(seeded, "spaces/range", unknown).status_code == 404


# Pick a free space automatically


def register(client: TestClient, **fields):
    body = {
        "vehicle_id": sid("vehicle:car-em"),
        "start_date": str(TODAY),
        "confirm_short_notice": True,
        "issue_card": False,
    } | fields
    return post(client, "allocations", body)


def test_without_a_space_the_first_free_one_of_the_type_is_taken(seeded: TestClient) -> None:
    # C1-05 is the only free car space: C1-04 is disabled, C1-03 is booked from January.
    response = register(seeded)
    assert response.status_code == 201, response.text
    assert response.json()["space_number"] == "C1-05"
    # No car space is left.
    again = register(seeded, vehicle_id=sid("vehicle:car-chi"))
    assert again.status_code == 409
    assert "Không còn chỗ trống cho ô tô" in again.json()["detail"]


def test_a_zone_narrows_the_pick_and_must_fit_the_vehicle(seeded: TestClient) -> None:
    post(seeded, "spaces/range", {"zone_id": C1, "first": "C1-06", "last": "C1-08"})
    # C1-05 sorts first; C1-06 and on are free too.
    assert register(seeded, zone_id=C1).json()["space_number"] == "C1-05"
    scooter_zone = register(seeded, vehicle_id=sid("vehicle:car-chi"), zone_id=S1)
    assert scooter_zone.status_code == 422
    assert "dành cho xe máy" in scooter_zone.json()["detail"]
    both = register(seeded, zone_id=C1, space_id=sid("space:C1-06"))
    assert both.status_code == 422
    unknown = register(seeded, vehicle_id=sid("vehicle:car-chi"), zone_id=sid("zone:none"))
    assert unknown.status_code == 404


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


def test_spaces_held_for_the_waitlist_are_not_picked(seeded: TestClient) -> None:
    # Two scooter customers wait: the new S1-05 and S1-06 are held for them; S1-07 is free.
    post(seeded, "spaces/range", {"zone_id": S1, "first": "S1-05", "last": "S1-07"})
    response = register(seeded, vehicle_id=new_scooter(seeded))
    assert response.status_code == 201, response.text
    assert response.json()["space_number"] == "S1-07"


# Block, unblock and delete several spaces


def ids(*numbers: str) -> list[str]:
    return [sid(f"space:{n}") for n in numbers]


def test_blocking_several_spaces_blocks_the_free_ones_and_explains_the_rest(
    seeded: TestClient,
) -> None:
    response = post(
        seeded,
        "spaces/bulk-disable",
        {"space_ids": ids("C1-05", "C1-01", "C1-04"), "reason": "Sơn lại vạch"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["done"] == ["C1-05"]
    refused = {r["number"]: r["reason"] for r in body["refused"]}
    assert "đang có đăng ký" in refused["C1-01"]
    assert "đã tạm ngưng" in refused["C1-04"]
    states = {s["number"]: s for s in spaces_in(seeded, C1)}
    assert (states["C1-05"]["status"], states["C1-05"]["disabled_reason"]) == (
        "disabled",
        "Sơn lại vạch",
    )
    assert states["C1-01"]["status"] == "active"
    assert (
        post(seeded, "spaces/bulk-disable", {"space_ids": ids("C1-05"), "reason": " "}).status_code
        == 422
    )


def test_unblocking_several_spaces(seeded: TestClient) -> None:
    body = post(seeded, "spaces/bulk-enable", {"space_ids": ids("C1-04", "C1-05")}).json()
    assert body["done"] == ["C1-04"]
    assert "đang được sử dụng" in body["refused"][0]["reason"]
    assert {s["number"]: s["status"] for s in spaces_in(seeded, C1)}["C1-04"] == "active"


def test_only_spaces_without_history_can_be_deleted(seeded: TestClient) -> None:
    post(seeded, "spaces/range", {"zone_id": C1, "first": "C1-06", "last": "C1-07"})
    by_number = {s["number"]: s["id"] for s in spaces_in(seeded, C1)}
    chosen = [by_number[n] for n in ("C1-06", "C1-07", "C1-01", "C1-05")]
    body = post(seeded, "spaces/bulk-delete", {"space_ids": chosen}).json()
    assert body["done"] == ["C1-06", "C1-07"]
    refused = {r["number"]: r["reason"] for r in body["refused"]}
    # C1-01 is held; C1-05's only registration was voided, which still counts as history.
    assert set(refused) == {"C1-01", "C1-05"}
    assert all("không xoá được" in reason for reason in refused.values())
    numbers = sorted(s["number"] for s in spaces_in(seeded, C1))
    assert numbers == ["C1-01", "C1-02", "C1-03", "C1-04", "C1-05"]


def test_bulk_actions_stay_within_the_tenant(seeded: TestClient) -> None:
    for path, extra in (
        ("spaces/bulk-disable", {"reason": "x"}),
        ("spaces/bulk-enable", {}),
        ("spaces/bulk-delete", {}),
    ):
        response = post(seeded, path, {"space_ids": ids("C1-05")} | extra, headers=OTHER)
        assert response.status_code == 404
    assert post(seeded, "spaces/bulk-delete", {"space_ids": []}).status_code == 422


# Capacity-only zones


def zone(client: TestClient, zone_id: str) -> dict:
    return next(z for z in client.get(f"{API}/zones", headers=HEADERS).json() if z["id"] == zone_id)


def capacity_zone(client: TestClient, capacity: int = 50, name: str = "S2") -> dict:
    response = post(
        client,
        "zones",
        {"name": name, "vehicle_type": "scooter", "capacity_only": True, "capacity": capacity},
    )
    assert response.status_code == 201, response.text
    return response.json()


def set_capacity(client: TestClient, zone_id: str, capacity: int):
    return client.patch(f"{API}/zones/{zone_id}", json={"capacity": capacity}, headers=HEADERS)


def test_a_capacity_zone_is_made_with_its_places(seeded: TestClient) -> None:
    made = capacity_zone(seeded)
    assert (made["capacity_only"], made["space_count"]) == (True, 50)
    numbers = sorted(s["number"] for s in spaces_in(seeded, made["id"]))
    assert numbers[:2] == ["001", "002"] and numbers[-1] == "050"
    # The two waiting scooter customers are offered the first places.
    assert made["offered_count"] == 2
    assert (
        post(
            seeded, "zones", {"name": "S3", "vehicle_type": "scooter", "capacity_only": True}
        ).status_code
        == 422
    )
    assert (
        post(seeded, "zones", {"name": "S3", "vehicle_type": "scooter", "capacity": 5}).status_code
        == 422
    )


def test_registrations_take_any_free_place_of_a_capacity_zone(seeded: TestClient) -> None:
    made = capacity_zone(seeded, capacity=5)
    response = register(seeded, vehicle_id=new_scooter(seeded), zone_id=made["id"])
    assert response.status_code == 201, response.text
    # 001 and 002 are held for the two waiting customers.
    assert response.json()["space_number"] == "003"


def test_growing_and_shrinking_a_capacity_zone(seeded: TestClient) -> None:
    made = capacity_zone(seeded, capacity=5)
    # 001 and 002 are offered to the waitlist; take 003 with a registration.
    register(seeded, vehicle_id=new_scooter(seeded), zone_id=made["id"])
    grown = set_capacity(seeded, made["id"], 8)
    assert grown.status_code == 200, grown.text
    assert (grown.json()["space_count"], grown.json()["disabled_count"]) == (8, 0)
    # Shrinking takes free places from the top: 008 to 004 are free and never used.
    shrunk = set_capacity(seeded, made["id"], 3)
    assert shrunk.status_code == 200, shrunk.text
    assert sorted(s["number"] for s in spaces_in(seeded, made["id"])) == ["001", "002", "003"]
    # Held and in-use places stay: the zone cannot go below 3.
    refused = set_capacity(seeded, made["id"], 1)
    assert refused.status_code == 422
    assert "sức chứa tối thiểu là 3" in refused.json()["detail"]
    assert zone(seeded, made["id"])["space_count"] == 3


def test_a_place_with_history_is_blocked_not_deleted_and_comes_back(seeded: TestClient) -> None:
    made = capacity_zone(seeded, capacity=4)
    row = register(seeded, vehicle_id=new_scooter(seeded), zone_id=made["id"]).json()
    assert row["space_number"] == "003"
    # Voided: 003 is free again but keeps its history.
    voided = seeded.post(
        f"{API}/allocations/{row['allocation_id']}/void", json={"reason": "Nhầm"}, headers=HEADERS
    )
    assert voided.status_code == 204
    # 001 and 002 are held for the waitlist; 004 (never used) is deleted, 003 is blocked.
    shrunk = set_capacity(seeded, made["id"], 2)
    assert shrunk.status_code == 200, shrunk.text
    states = {
        s["number"]: (s["status"], s["disabled_reason"]) for s in spaces_in(seeded, made["id"])
    }
    assert states == {
        "001": ("active", None),
        "002": ("active", None),
        "003": ("disabled", "Giảm sức chứa khu"),
    }
    assert (shrunk.json()["space_count"] - shrunk.json()["disabled_count"]) == 2
    # Growing puts 003 back first, then adds 004.
    grown = set_capacity(seeded, made["id"], 4)
    assert grown.status_code == 200, grown.text
    states = {s["number"]: s["status"] for s in spaces_in(seeded, made["id"])}
    assert states == {"001": "active", "002": "active", "003": "active", "004": "active"}


def test_capacity_belongs_to_capacity_zones_and_edit_can_move_into_one(seeded: TestClient) -> None:
    # A numbered zone has no capacity to set.
    refused = set_capacity(seeded, C1, 10)
    assert refused.status_code == 422
    assert "Chỉ khu quản lý theo sức chứa" in refused.json()["detail"]
    # Edit moves a registration to any free place of a capacity zone.
    made = capacity_zone(seeded, capacity=5)
    row = register(seeded, vehicle_id=new_scooter(seeded), zone_id=made["id"]).json()
    other = capacity_zone(seeded, capacity=2, name="S3")
    moved = seeded.patch(
        f"{API}/allocations/{row['allocation_id']}", json={"zone_id": other["id"]}, headers=HEADERS
    )
    assert moved.status_code == 200, moved.text
    assert (moved.json()["zone_name"], moved.json()["space_number"]) == ("S3", "001")
    both = seeded.patch(
        f"{API}/allocations/{row['allocation_id']}",
        json={"zone_id": made["id"], "space_id": row["space_id"]},
        headers=HEADERS,
    )
    assert both.status_code == 422


def test_a_free_zone_with_history_is_hidden_and_keeps_it(seeded: TestClient) -> None:
    made = post(seeded, "zones", {"name": "R2", "vehicle_type": "car"}).json()
    space = post(seeded, "spaces", {"zone_id": made["id"], "number": "R2-01"}).json()
    row = register(seeded, space_id=space["id"]).json()
    # In use: refused.
    refused = seeded.delete(f"{API}/zones/{made['id']}", headers=HEADERS)
    assert refused.status_code == 422
    assert "R2-01" in refused.json()["detail"]
    # Voided: free, but the registration stays as history.
    voided = seeded.post(
        f"{API}/allocations/{row['allocation_id']}/void", json={"reason": "Nhầm"}, headers=HEADERS
    )
    assert voided.status_code == 204
    deleted = seeded.delete(f"{API}/zones/{made['id']}", headers=HEADERS)
    assert deleted.status_code == 204, deleted.text
    # Hidden from zones, spaces and lookups; the space itself still exists, blocked.
    zones = seeded.get(f"{API}/zones", headers=HEADERS).json()
    assert made["id"] not in {z["id"] for z in zones}
    assert space["id"] not in {s["id"] for s in seeded.get(f"{API}/spaces", headers=HEADERS).json()}
    kept = seeded.get(f"{API}/spaces/{space['id']}", headers=HEADERS).json()
    assert kept["status"] == "disabled"
    assert kept["zone_name"] == f"R2 (deleted {TODAY:%d/%m/%Y})"
    assert seeded.delete(f"{API}/zones/{made['id']}", headers=HEADERS).status_code == 404
    assert register(seeded, zone_id=made["id"]).status_code == 404
    # The name is free again; a second delete the same day gets its own name.
    again = post(seeded, "zones", {"name": "R2", "vehicle_type": "car"}).json()
    space2 = post(seeded, "spaces", {"zone_id": again["id"], "number": "R2-01"}).json()
    row2 = register(seeded, space_id=space2["id"]).json()
    seeded.post(
        f"{API}/allocations/{row2['allocation_id']}/void", json={"reason": "Nhầm"}, headers=HEADERS
    )
    assert seeded.delete(f"{API}/zones/{again['id']}", headers=HEADERS).status_code == 204
    kept2 = seeded.get(f"{API}/spaces/{space2['id']}", headers=HEADERS).json()
    assert kept2["zone_name"] == f"R2 (deleted {TODAY:%d/%m/%Y}) #2"
