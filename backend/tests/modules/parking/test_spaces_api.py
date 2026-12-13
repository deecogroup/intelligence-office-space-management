"""US-21 (#62) and DC-98 zones, spaces and usage: counts, holders, zones managed by their
places with numbers made by code, the read-only spaces, usage by day.

They run on SQLite and, with TEST_DATABASE_URL, on PostgreSQL.

Seed (BeBee), on 28 Nov 2026:
- C1 (cars): C1-001 Anh (Acme, card 0001) and C1-002 Bình (Acme, card 0002) held; C1-003
  booked by Dũng (Lotus) from 1 Jan 2027 (Chi's earlier registration ended 31 Oct);
  C1-004 disabled ("Pillar repair"); C1-005 free (its only registration was voided).
- S1 (scooters): S1-001 to S1-004 all held. Two scooter customers are waiting.
"""

import logging
from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from deeco.core.tenancy import set_tenant
from deeco.modules.parking import seed as parking_seed
from deeco.modules.parking.models import Allocation, Space
from deeco.modules.parking.service import take_card_from_stock

BEBEE = parking_seed.BEBEE_TENANT_ID
HEADERS = {"X-Tenant-Id": str(BEBEE)}
OTHER = {"X-Tenant-Id": str(parking_seed.OTHER_TENANT_ID)}
API = "/api/v1/parking"
DAY = "2026-11-28"


def sid(key: str) -> str:
    return str(parking_seed.seed_id(BEBEE, key))


C1 = sid("zone:C1")
S1 = sid("zone:S1")
C1_01 = sid("space:C1-01")
C1_03 = sid("space:C1-03")
C1_04 = sid("space:C1-04")
C1_05 = sid("space:C1-05")
EM_CAR = sid("vehicle:car-em")


@pytest.fixture
def seeded(client: TestClient) -> TestClient:
    with Session(client.app.state.engine) as session:
        parking_seed.seed(session)
    return client


def get(client: TestClient, path: str, headers=HEADERS, **params):
    response = client.get(f"{API}/{path}", params=params, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def post(client: TestClient, path: str, body: dict | None = None):
    return client.post(f"{API}/{path}", json=body or {}, headers=HEADERS)


def zones_by_name(client: TestClient) -> dict[str, dict]:
    return {z["name"]: z for z in get(client, "zones", on_date=DAY)}


def counts(zone: dict) -> tuple[int, int, int, int, int]:
    keys = ("space_count", "held_count", "free_count", "booked_count", "disabled_count")
    return tuple(zone[k] for k in keys)


def car_free(client: TestClient) -> int:
    return get(client, "availability", vehicle_type="car")["free_count"]


def test_zones_count_held_free_booked_and_disabled_spaces(seeded: TestClient) -> None:
    zones = zones_by_name(seeded)
    assert list(zones) == ["C1", "S1"]
    assert zones["C1"]["vehicle_type"] == "car"
    assert counts(zones["C1"]) == (5, 2, 1, 1, 1)
    assert counts(zones["S1"]) == (4, 4, 0, 0, 0)


def test_a_space_with_a_holder_shows_name_company_plate_and_card(seeded: TestClient) -> None:
    spaces = {s["number"]: s for s in get(seeded, "spaces", zone_id=C1, on_date=DAY)}
    assert list(spaces) == ["C1-001", "C1-002", "C1-003", "C1-004", "C1-005"]
    holder = spaces["C1-001"]["holder"]
    assert holder["member_name"] == "Nguyễn Văn Anh"
    assert holder["company_name"] == "Công ty TNHH Acme"
    assert holder["plate"]
    assert (holder["card_code"], holder["card_status"]) == ("0001", "active")
    assert spaces["C1-003"]["holder"] is None
    assert spaces["C1-003"]["booked_from"] == "2027-01-01"
    assert (spaces["C1-004"]["status"], spaces["C1-004"]["disabled_reason"]) == (
        "disabled",
        "Pillar repair",
    )
    assert spaces["C1-005"]["holder"] is None
    assert spaces["C1-005"]["booked_from"] is None


def test_the_holder_follows_the_day(seeded: TestClient) -> None:
    later = {s["number"]: s for s in get(seeded, "spaces", zone_id=C1, on_date="2027-01-15")}
    assert later["C1-003"]["holder"]["company_name"] == "Công ty CP Lotus"
    assert later["C1-003"]["booked_from"] is None


def test_a_booked_space_shows_the_card_issued_before_its_first_day(seeded: TestClient) -> None:
    # Approval issues the card at once, though the registration starts on 1 Jan 2027.
    with Session(seeded.app.state.engine) as session:
        set_tenant(session, BEBEE)
        future = session.get(Allocation, parking_seed.seed_id(BEBEE, "allocation:c1-03-future"))
        card = take_card_from_stock(session, BEBEE, future, "staff")
        session.commit()
        code = card.code
    spaces = {s["number"]: s for s in get(seeded, "spaces", zone_id=C1, on_date=DAY)}
    space = spaces["C1-003"]
    assert (space["holder"], space["booked_from"]) == (None, "2027-01-01")
    booked = space["booked"]
    assert (booked["company_name"], booked["start_date"]) == ("Công ty CP Lotus", "2027-01-01")
    assert (booked["card_code"], booked["card_status"]) == (code, "active")
    # A held or free space has no booked registration.
    assert spaces["C1-001"]["booked"] is None
    assert spaces["C1-005"]["booked"] is None


def test_search_matches_number_company_member_and_plate(seeded: TestClient) -> None:
    def numbers(search: str) -> list[str]:
        return [s["number"] for s in get(seeded, "spaces", search=search, on_date=DAY)]

    assert numbers("c1-005") == ["C1-005"]
    assert numbers("lotus") == ["S1-002", "S1-003"]
    assert numbers("Nguyễn Văn Anh") == ["C1-001"]
    plate = get(seeded, f"spaces/{C1_01}")["holder"]["plate"]
    assert numbers(plate.lower().replace("-", " ")) == ["C1-001"]


def test_company_filter_keeps_the_spaces_that_company_holds_on_the_day(
    seeded: TestClient,
) -> None:
    lotus = next(
        s["holder"]["company_id"]
        for s in get(seeded, "spaces", on_date=DAY)
        if s["holder"] and s["holder"]["company_name"] == "Công ty CP Lotus"
    )
    held = get(seeded, "spaces", company_id=lotus, on_date=DAY)
    assert [s["number"] for s in held] == ["S1-002", "S1-003"]
    # Its booking from January shows on a January day only.
    later = get(seeded, "spaces", company_id=lotus, on_date="2027-01-15")
    assert "C1-003" in [s["number"] for s in later]


def test_adding_a_zone_makes_its_places(seeded: TestClient, caplog) -> None:
    before = len(get(seeded, "spaces"))
    with caplog.at_level(logging.INFO, logger="deeco.audit"):
        response = post(
            seeded, "zones", {"name": " b2-xm ", "vehicle_type": "scooter", "capacity": 3}
        )
    assert response.status_code == 201, response.text
    zone = response.json()
    assert (zone["name"], zone["vehicle_type"], zone["status"], zone["places"]) == (
        "B2-XM",
        "scooter",
        "active",
        3,
    )
    # The two scooter customers waiting are offered the first two places.
    assert counts(zones_by_name(seeded)["B2-XM"]) == (3, 0, 1, 0, 0)
    assert zones_by_name(seeded)["B2-XM"]["offered_count"] == 2
    spaces = get(seeded, "spaces", zone_id=zone["id"])
    assert [(s["number"], s["vehicle_type"], s["legacy_number"]) for s in spaces] == [
        ("B2-XM-001", "scooter", None),
        ("B2-XM-002", "scooter", None),
        ("B2-XM-003", "scooter", None),
    ]
    assert len(get(seeded, "spaces")) == before + 3
    audit = [r.getMessage() for r in caplog.records if r.name == "deeco.audit"]
    assert any("action=create entity=zone" in m for m in audit)
    assert sum("action=create entity=space" in m for m in audit) == 3


def test_a_duplicate_zone_name_is_refused(seeded: TestClient) -> None:
    response = post(seeded, "zones", {"name": "c1", "vehicle_type": "car", "capacity": 1})
    assert response.status_code == 409
    assert response.json()["detail"] == "Đã có khu C1."
    # The name is unique per tenant: another tenant may add the same one.
    body = {"name": "R1", "vehicle_type": "car", "capacity": 1}
    ours = post(seeded, "zones", body)
    theirs = seeded.post(f"{API}/zones", json=body, headers=OTHER)
    assert (ours.status_code, theirs.status_code) == (201, 201), theirs.text
    # Each tenant sees only its own zone.
    assert [z["id"] for z in get(seeded, "zones") if z["name"] == "R1"] == [ours.json()["id"]]
    other_ids = [z["id"] for z in get(seeded, "zones", headers=OTHER) if z["name"] == "R1"]
    assert other_ids == [theirs.json()["id"]]


@pytest.mark.parametrize(
    "name",
    ["  ", "Basement B2", "B--1", "-B1", "B1-", "Bá1", "B1_2", "1", "12-3", "ABCDEFGHIJKLM"],
)
def test_a_zone_name_must_make_a_space_number_prefix(seeded: TestClient, name: str) -> None:
    response = post(seeded, "zones", {"name": name, "vehicle_type": "car", "capacity": 1})
    assert response.status_code == 422, response.text
    zone = new_zone(seeded)
    assert patch(seeded, f"zones/{zone['id']}", {"name": name}).status_code == 422


def test_adding_a_zone_needs_places_and_a_known_vehicle_type(seeded: TestClient) -> None:
    assert (
        post(seeded, "zones", {"name": "T1", "vehicle_type": "truck", "capacity": 1}).status_code
        == 422
    )
    assert post(seeded, "zones", {"name": "T1", "capacity": 1}).status_code == 422
    assert post(seeded, "zones", {"name": "T1", "vehicle_type": "car"}).status_code == 422
    for capacity in (0, 501):
        body = {"name": "T1", "vehicle_type": "car", "capacity": capacity}
        assert post(seeded, "zones", body).status_code == 422
    # The DC-70 choice is gone: every zone is managed by its places.
    body = {"name": "T1", "vehicle_type": "car", "capacity": 1, "capacity_only": True}
    assert post(seeded, "zones", body).status_code == 422
    # The longest name, 12 characters, is fine.
    assert (
        post(
            seeded, "zones", {"name": "ABCDEFGHIJ-1", "vehicle_type": "car", "capacity": 1}
        ).status_code
        == 201
    )


def new_zone(
    client: TestClient, name: str = "R1", vehicle_type: str = "car", capacity: int = 1
) -> dict:
    body = {"name": name, "vehicle_type": vehicle_type, "capacity": capacity}
    response = post(client, "zones", body)
    assert response.status_code == 201, response.text
    return response.json()


def patch(client: TestClient, path: str, body: dict, headers=HEADERS):
    return client.patch(f"{API}/{path}", json=body, headers=headers)


def test_a_zone_without_spaces_can_change_type(seeded: TestClient, caplog) -> None:
    zone = new_zone(seeded)
    response = patch(seeded, f"zones/{zone['id']}", {"vehicle_type": "scooter"})
    assert response.status_code == 422
    assert "không đổi được loại xe" in response.json()["detail"]
    # Its one place never had a registration: taking it away deletes the space.
    assert patch(seeded, f"zones/{zone['id']}", {"capacity": 0}).json()["space_count"] == 0
    with caplog.at_level(logging.INFO, logger="deeco.audit"):
        response = patch(seeded, f"zones/{zone['id']}", {"name": " r2 ", "vehicle_type": "scooter"})
    assert response.status_code == 200, response.text
    assert (response.json()["name"], response.json()["vehicle_type"]) == ("R2", "scooter")
    audit = [r.getMessage() for r in caplog.records if r.name == "deeco.audit"]
    assert any("action=update entity=zone" in m for m in audit)
    # Same name in other capitals is no change.
    assert patch(seeded, f"zones/{zone['id']}", {"name": "r2"}).status_code == 200


def test_renaming_a_zone_renames_its_spaces(seeded: TestClient, caplog) -> None:
    with caplog.at_level(logging.INFO, logger="deeco.audit"):
        renamed = patch(seeded, f"zones/{C1}", {"name": "c3"})
    assert renamed.status_code == 200, renamed.text
    assert (renamed.json()["name"], renamed.json()["space_count"]) == ("C3", 5)
    numbers = [s["number"] for s in get(seeded, "spaces", zone_id=C1, on_date=DAY)]
    assert numbers == ["C3-001", "C3-002", "C3-003", "C3-004", "C3-005"]
    space = get(seeded, f"spaces/{C1_01}")
    assert (space["zone_name"], space["number"], space["holder"]["card_code"]) == (
        "C3",
        "C3-001",
        "0001",
    )
    audit = [r.getMessage() for r in caplog.records if r.name == "deeco.audit"]
    update = next(m for m in audit if "action=update entity=zone" in m)
    assert "'name'" in update and "'spaces_renumbered'" in update
    # One entry for the zone, none per space.
    assert not any("action=update entity=space" in m for m in audit)
    # A registration made afterwards reads the new number.
    made = post(
        seeded,
        "allocations",
        {"vehicle_id": EM_CAR, "start_date": "2027-03-01", "confirm_short_notice": True},
    )
    assert made.status_code == 201, made.text
    assert made.json()["space_number"] == "C3-005"


def test_a_renamed_zone_keeps_numbering_after_its_highest_number(seeded: TestClient) -> None:
    zone = new_zone(seeded, capacity=3)
    assert patch(seeded, f"zones/{zone['id']}", {"capacity": 1}).status_code == 200
    assert patch(seeded, f"zones/{zone['id']}", {"name": "R7", "capacity": 2}).status_code == 200
    # R1-002 and R1-003 were removed; their numbers are never given again.
    assert [s["number"] for s in get(seeded, "spaces", zone_id=zone["id"])] == [
        "R7-001",
        "R7-004",
    ]


def test_renaming_to_a_taken_name_or_an_unknown_zone_is_refused(seeded: TestClient) -> None:
    zone = new_zone(seeded)
    response = patch(seeded, f"zones/{zone['id']}", {"name": "s1"})
    assert response.status_code == 409
    assert response.json()["detail"] == "Đã có khu S1."
    assert [s["number"] for s in get(seeded, "spaces", zone_id=zone["id"])] == ["R1-001"]
    assert patch(seeded, f"zones/{zone['id']}", {"name": "  "}).status_code == 422
    assert patch(seeded, f"zones/{EM_CAR}", {"name": "X1"}).status_code == 404
    # Another tenant's zone is not found.
    assert patch(seeded, f"zones/{zone['id']}", {"name": "X1"}, headers=OTHER).status_code == 404


def test_a_zone_whose_spaces_are_all_free_is_deleted_with_them(seeded: TestClient, caplog) -> None:
    zone = new_zone(seeded, capacity=2)
    assert seeded.delete(f"{API}/zones/{zone['id']}", headers=OTHER).status_code == 404
    with caplog.at_level(logging.INFO, logger="deeco.audit"):
        response = seeded.delete(f"{API}/zones/{zone['id']}", headers=HEADERS)
    assert response.status_code == 204, response.text
    assert "R1" not in zones_by_name(seeded)
    numbers = {s["number"] for s in seeded.get(f"{API}/spaces", headers=HEADERS).json()}
    assert not {"R1-001", "R1-002"} & numbers
    audit = [r.getMessage() for r in caplog.records if r.name == "deeco.audit"]
    assert any("action=delete entity=zone" in m for m in audit)
    assert seeded.delete(f"{API}/zones/{zone['id']}", headers=HEADERS).status_code == 404
    # The name is free again.
    new_zone(seeded)


def test_a_zone_with_a_space_in_use_cannot_be_deleted(seeded: TestClient) -> None:
    # C1 has registrations running today and one starting later.
    response = seeded.delete(f"{API}/zones/{C1}", headers=HEADERS)
    assert response.status_code == 422
    assert "còn chỗ đang dùng nên chưa xoá được" in response.json()["detail"]
    assert "C1" in zones_by_name(seeded)


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("post", "spaces", {"zone_id": C1, "number": "C1-006"}),
        ("post", "spaces/range", {"zone_id": C1, "first": "C1-006", "last": "C1-009"}),
        ("post", "spaces/bulk-disable", {"space_ids": [C1_05], "reason": "Paint"}),
        ("post", "spaces/bulk-enable", {"space_ids": [C1_04]}),
        ("post", "spaces/bulk-delete", {"space_ids": [C1_05]}),
        ("post", f"spaces/{C1_05}/disable", {"reason": "Paint"}),
        ("post", f"spaces/{C1_04}/enable", {}),
    ],
)
def test_spaces_are_read_only(seeded: TestClient, method: str, path: str, body: dict) -> None:
    """DC-98: code makes, renames and removes spaces; the API no longer adds, blocks,
    unblocks or deletes one."""
    response = seeded.request(method.upper(), f"{API}/{path}", json=body, headers=HEADERS)
    assert response.status_code in (404, 405), response.text
    assert counts(zones_by_name(seeded)["C1"]) == (5, 2, 1, 1, 1)


def test_search_also_matches_the_number_before_dc98(seeded: TestClient) -> None:
    with Session(seeded.app.state.engine) as session:
        set_tenant(session, BEBEE)
        session.get(Space, parking_seed.seed_id(BEBEE, "space:C1-05")).legacy_number = "C1-05"
        session.commit()
    found = get(seeded, "spaces", search="c1-05", on_date=DAY)
    assert [(s["number"], s["legacy_number"]) for s in found] == [("C1-005", "C1-05")]


def test_a_place_taken_away_cannot_be_allocated_or_extended_onto(seeded: TestClient) -> None:
    # A registration that ended last month on C1-005, then the zone gives up a place: the
    # highest free one, C1-005, has history, so it is blocked rather than deleted.
    past = post(
        seeded,
        "allocations",
        {
            "vehicle_id": EM_CAR,
            "space_id": C1_05,
            "start_date": "2026-10-01",
            "end_date": "2026-10-31",
            "confirm_short_notice": True,
        },
    )
    assert past.status_code == 201, past.text
    assert patch(seeded, f"zones/{C1}", {"capacity": 3}).status_code == 200
    space = get(seeded, f"spaces/{C1_05}")
    assert (space["status"], space["disabled_reason"]) == ("disabled", "Giảm sức chứa khu")
    longer = seeded.patch(
        f"{API}/allocations/{past.json()['allocation_id']}",
        json={"end_date": "2026-12-31"},
        headers=HEADERS,
    )
    assert longer.status_code == 422
    assert longer.json()["detail"] == "Chỗ C1-005 đang tạm ngưng sử dụng."
    again = post(
        seeded,
        "allocations",
        {"vehicle_id": EM_CAR, "space_id": C1_05, "start_date": DAY, "confirm_short_notice": True},
    )
    assert again.status_code == 422


def test_usage_shows_who_holds_a_space_on_the_day(seeded: TestClient) -> None:
    usage = get(seeded, "usage", on_date=DAY)
    assert usage["on_date"] == DAY
    by_type = {t["vehicle_type"]: t for t in usage["types"]}
    # Capacity is active spaces in active zones: C1-004 is disabled.
    assert (by_type["car"]["in_use"], by_type["car"]["capacity"]) == (2, 4)
    assert (by_type["scooter"]["in_use"], by_type["scooter"]["capacity"]) == (4, 4)
    assert (by_type["car"]["waiting"], by_type["scooter"]["waiting"]) == (0, 2)
    spaces = sorted(v["space_number"] for v in usage["vehicles"])
    assert spaces == ["C1-001", "C1-002", "S1-001", "S1-002", "S1-003", "S1-004"]
    s1_01 = next(v for v in usage["vehicles"] if v["space_number"] == "S1-001")
    assert s1_01["card_code"] == "0004"


def test_usage_on_another_day_follows_the_registrations(seeded: TestClient) -> None:
    october = get(seeded, "usage", on_date="2026-10-15")
    assert "C1-003" in {v["space_number"] for v in october["vehicles"]}  # Chi, ended 31 Oct
    january = get(seeded, "usage", on_date=str(date(2027, 1, 15)))
    holder = next(v for v in january["vehicles"] if v["space_number"] == "C1-003")
    assert holder["start_date"] == "2027-01-01"


def test_another_tenants_spaces_are_not_visible(seeded: TestClient) -> None:
    assert seeded.get(f"{API}/spaces/{C1_01}", headers=OTHER).status_code == 404
    assert seeded.patch(f"{API}/zones/{C1}", json={"capacity": 9}, headers=OTHER).status_code == 404
    assert zones_by_name(seeded)["C1"]["places"] == 4
