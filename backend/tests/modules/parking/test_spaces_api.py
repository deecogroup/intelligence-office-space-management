"""US-21 (#62) zones, spaces and usage: counts, holders, add, disable and enable, usage by day.

They run on SQLite and, with TEST_DATABASE_URL, on PostgreSQL.

Seed (BeBee), on 28 Nov 2026:
- C1 (cars): C1-01 Anh (Acme, card 0001) and C1-02 Bình (Acme, card 0002) held; C1-03
  booked by Dũng (Lotus) from 1 Jan 2027 (Chi's earlier registration ended 31 Oct);
  C1-04 disabled ("Pillar repair"); C1-05 free (its only registration was voided).
- S1 (scooters): S1-01 to S1-04 all held. Two scooter customers are waiting.
"""

import logging
from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from deeco.core.tenancy import set_tenant
from deeco.modules.parking import seed as parking_seed
from deeco.modules.parking.models import Allocation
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
    assert list(spaces) == ["C1-01", "C1-02", "C1-03", "C1-04", "C1-05"]
    holder = spaces["C1-01"]["holder"]
    assert holder["member_name"] == "Nguyễn Văn Anh"
    assert holder["company_name"] == "Công ty TNHH Acme"
    assert holder["plate"]
    assert (holder["card_code"], holder["card_status"]) == ("0001", "active")
    assert spaces["C1-03"]["holder"] is None
    assert spaces["C1-03"]["booked_from"] == "2027-01-01"
    assert (spaces["C1-04"]["status"], spaces["C1-04"]["disabled_reason"]) == (
        "disabled",
        "Pillar repair",
    )
    assert spaces["C1-05"]["holder"] is None
    assert spaces["C1-05"]["booked_from"] is None


def test_the_holder_follows_the_day(seeded: TestClient) -> None:
    later = {s["number"]: s for s in get(seeded, "spaces", zone_id=C1, on_date="2027-01-15")}
    assert later["C1-03"]["holder"]["company_name"] == "Công ty CP Lotus"
    assert later["C1-03"]["booked_from"] is None


def test_a_booked_space_shows_the_card_issued_before_its_first_day(seeded: TestClient) -> None:
    # Approval issues the card at once, though the registration starts on 1 Jan 2027.
    with Session(seeded.app.state.engine) as session:
        set_tenant(session, BEBEE)
        future = session.get(Allocation, parking_seed.seed_id(BEBEE, "allocation:c1-03-future"))
        card = take_card_from_stock(session, BEBEE, future, "staff")
        session.commit()
        code = card.code
    spaces = {s["number"]: s for s in get(seeded, "spaces", zone_id=C1, on_date=DAY)}
    space = spaces["C1-03"]
    assert (space["holder"], space["booked_from"]) == (None, "2027-01-01")
    booked = space["booked"]
    assert (booked["company_name"], booked["start_date"]) == ("Công ty CP Lotus", "2027-01-01")
    assert (booked["card_code"], booked["card_status"]) == (code, "active")
    # A held or free space has no booked registration.
    assert spaces["C1-01"]["booked"] is None
    assert spaces["C1-05"]["booked"] is None


def test_search_matches_number_company_member_and_plate(seeded: TestClient) -> None:
    def numbers(search: str) -> list[str]:
        return [s["number"] for s in get(seeded, "spaces", search=search, on_date=DAY)]

    assert numbers("c1-05") == ["C1-05"]
    assert numbers("lotus") == ["S1-02", "S1-03"]
    assert numbers("Nguyễn Văn Anh") == ["C1-01"]
    plate = get(seeded, f"spaces/{C1_01}")["holder"]["plate"]
    assert numbers(plate.lower().replace("-", " ")) == ["C1-01"]


def test_company_filter_keeps_the_spaces_that_company_holds_on_the_day(
    seeded: TestClient,
) -> None:
    lotus = next(
        s["holder"]["company_id"]
        for s in get(seeded, "spaces", on_date=DAY)
        if s["holder"] and s["holder"]["company_name"] == "Công ty CP Lotus"
    )
    held = get(seeded, "spaces", company_id=lotus, on_date=DAY)
    assert [s["number"] for s in held] == ["S1-02", "S1-03"]
    # Its booking from January shows on a January day only.
    later = get(seeded, "spaces", company_id=lotus, on_date="2027-01-15")
    assert "C1-03" in [s["number"] for s in later]


def test_adding_a_zone_lists_it_empty(seeded: TestClient, caplog) -> None:
    with caplog.at_level(logging.INFO, logger="deeco.audit"):
        response = post(seeded, "zones", {"name": "  Basement   B2 ", "vehicle_type": "scooter"})
    assert response.status_code == 201, response.text
    zone = response.json()
    assert (zone["name"], zone["vehicle_type"], zone["status"], zone["space_count"]) == (
        "Basement B2",
        "scooter",
        "active",
        0,
    )
    assert counts(zones_by_name(seeded)["Basement B2"]) == (0, 0, 0, 0, 0)
    audit = [r.getMessage() for r in caplog.records if r.name == "deeco.audit"]
    assert any("action=create entity=zone" in m for m in audit)
    # Spaces can be added to it straight away and take its vehicle type.
    space = post(seeded, "spaces", {"zone_id": zone["id"], "number": "B2-01"})
    assert space.status_code == 201, space.text
    assert space.json()["vehicle_type"] == "scooter"


def test_a_duplicate_zone_name_is_refused(seeded: TestClient) -> None:
    response = post(seeded, "zones", {"name": "c1", "vehicle_type": "car"})
    assert response.status_code == 409
    assert response.json()["detail"] == "Đã có khu C1."
    # The name is unique per tenant: another tenant may add the same one.
    body = {"name": "Roof R1", "vehicle_type": "car"}
    ours = post(seeded, "zones", body)
    theirs = seeded.post(f"{API}/zones", json=body, headers=OTHER)
    assert (ours.status_code, theirs.status_code) == (201, 201), theirs.text
    # Each tenant sees only its own zone.
    assert [z["id"] for z in get(seeded, "zones") if z["name"] == "Roof R1"] == [ours.json()["id"]]
    other_ids = [z["id"] for z in get(seeded, "zones", headers=OTHER) if z["name"] == "Roof R1"]
    assert other_ids == [theirs.json()["id"]]


def test_adding_a_zone_needs_a_name_and_a_known_vehicle_type(seeded: TestClient) -> None:
    assert post(seeded, "zones", {"name": "  ", "vehicle_type": "car"}).status_code == 422
    assert post(seeded, "zones", {"name": "X" * 51, "vehicle_type": "car"}).status_code == 422
    assert post(seeded, "zones", {"name": "T1", "vehicle_type": "truck"}).status_code == 422
    assert post(seeded, "zones", {"name": "T1"}).status_code == 422


def new_zone(client: TestClient, name: str = "Roof R1", vehicle_type: str = "car") -> dict:
    response = post(client, "zones", {"name": name, "vehicle_type": vehicle_type})
    assert response.status_code == 201, response.text
    return response.json()


def patch(client: TestClient, path: str, body: dict, headers=HEADERS):
    return client.patch(f"{API}/{path}", json=body, headers=headers)


def test_an_empty_zone_can_be_renamed_and_change_type(seeded: TestClient, caplog) -> None:
    zone = new_zone(seeded)
    with caplog.at_level(logging.INFO, logger="deeco.audit"):
        response = patch(
            seeded, f"zones/{zone['id']}", {"name": " Roof  R2 ", "vehicle_type": "scooter"}
        )
    assert response.status_code == 200, response.text
    assert (response.json()["name"], response.json()["vehicle_type"]) == ("Roof R2", "scooter")
    assert zones_by_name(seeded)["Roof R2"]["vehicle_type"] == "scooter"
    audit = [r.getMessage() for r in caplog.records if r.name == "deeco.audit"]
    assert any("action=update entity=zone" in m for m in audit)
    # Same name in other capitals is a rename of itself, not a clash.
    assert patch(seeded, f"zones/{zone['id']}", {"name": "ROOF R2"}).status_code == 200


def test_a_zone_with_spaces_keeps_its_type_but_can_be_renamed(seeded: TestClient) -> None:
    response = patch(seeded, f"zones/{C1}", {"vehicle_type": "scooter"})
    assert response.status_code == 422
    assert "không đổi được loại xe" in response.json()["detail"]
    renamed = patch(seeded, f"zones/{C1}", {"name": "C1 North"})
    assert renamed.status_code == 200, renamed.text
    assert (renamed.json()["name"], renamed.json()["space_count"]) == ("C1 North", 5)
    space = get(seeded, f"spaces/{C1_01}")
    assert space["zone_name"] == "C1 North"


def test_renaming_to_a_taken_name_or_an_unknown_zone_is_refused(seeded: TestClient) -> None:
    zone = new_zone(seeded)
    response = patch(seeded, f"zones/{zone['id']}", {"name": "s1"})
    assert response.status_code == 409
    assert response.json()["detail"] == "Đã có khu S1."
    assert patch(seeded, f"zones/{zone['id']}", {"name": "  "}).status_code == 422
    assert patch(seeded, f"zones/{EM_CAR}", {"name": "X"}).status_code == 404
    # Another tenant's zone is not found.
    assert patch(seeded, f"zones/{zone['id']}", {"name": "X"}, headers=OTHER).status_code == 404


def test_an_empty_zone_can_be_deleted(seeded: TestClient, caplog) -> None:
    zone = new_zone(seeded)
    assert seeded.delete(f"{API}/zones/{zone['id']}", headers=OTHER).status_code == 404
    with caplog.at_level(logging.INFO, logger="deeco.audit"):
        response = seeded.delete(f"{API}/zones/{zone['id']}", headers=HEADERS)
    assert response.status_code == 204, response.text
    assert "Roof R1" not in zones_by_name(seeded)
    audit = [r.getMessage() for r in caplog.records if r.name == "deeco.audit"]
    assert any("action=delete entity=zone" in m for m in audit)
    assert seeded.delete(f"{API}/zones/{zone['id']}", headers=HEADERS).status_code == 404
    # The name is free again.
    new_zone(seeded)


def test_a_zone_whose_spaces_are_all_free_is_deleted_with_them(seeded: TestClient) -> None:
    zone = new_zone(seeded)
    for number in ("R1-01", "R1-02"):
        assert post(seeded, "spaces", {"zone_id": zone["id"], "number": number}).status_code == 201
    response = seeded.delete(f"{API}/zones/{zone['id']}", headers=HEADERS)
    assert response.status_code == 204, response.text
    assert "Roof R1" not in zones_by_name(seeded)
    numbers = {s["number"] for s in seeded.get(f"{API}/spaces", headers=HEADERS).json()}
    assert not {"R1-01", "R1-02"} & numbers


def test_a_zone_with_a_space_in_use_cannot_be_deleted(seeded: TestClient) -> None:
    # C1 has registrations running today and one starting later.
    response = seeded.delete(f"{API}/zones/{C1}", headers=HEADERS)
    assert response.status_code == 422
    assert "còn chỗ đang dùng nên chưa xoá được" in response.json()["detail"]
    assert "C1" in zones_by_name(seeded)


def test_adding_a_space_makes_it_free(seeded: TestClient, caplog) -> None:
    before = car_free(seeded)
    with caplog.at_level(logging.INFO, logger="deeco.audit"):
        response = post(seeded, "spaces", {"zone_id": C1, "number": " C1-06 "})
    assert response.status_code == 201, response.text
    space = response.json()
    assert (space["number"], space["zone_name"], space["vehicle_type"], space["status"]) == (
        "C1-06",
        "C1",
        "car",
        "active",
    )
    assert car_free(seeded) == before + 1
    assert counts(zones_by_name(seeded)["C1"]) == (6, 2, 2, 1, 1)
    audit = [r.getMessage() for r in caplog.records if r.name == "deeco.audit"]
    assert any("action=create entity=space" in m for m in audit)


def test_a_duplicate_number_in_the_zone_is_refused(seeded: TestClient) -> None:
    response = post(seeded, "spaces", {"zone_id": C1, "number": "c1-05"})
    assert response.status_code == 409
    assert response.json()["detail"] == "Khu C1 đã có chỗ C1-05."
    # The same number in another zone is a different space.
    assert post(seeded, "spaces", {"zone_id": S1, "number": "C1-05"}).status_code == 201


@pytest.mark.parametrize("number", ["ádasdad", "abc", "C1 06", "C1/06", "C1-0123456789012345678"])
def test_a_number_that_is_not_a_space_number_is_refused(seeded: TestClient, number: str) -> None:
    response = post(seeded, "spaces", {"zone_id": C1, "number": number})
    assert response.status_code == 422, response.text
    assert "Số chỗ chỉ gồm chữ không dấu" in response.text
    assert len(get(seeded, "spaces", zone_id=C1)) == 5


def test_the_number_is_saved_in_capitals(seeded: TestClient) -> None:
    response = post(seeded, "spaces", {"zone_id": C1, "number": " c1-07 "})
    assert response.status_code == 201, response.text
    assert response.json()["number"] == "C1-07"
    assert post(seeded, "spaces", {"zone_id": S1, "number": "B2.14"}).status_code == 201


def test_adding_needs_a_number_and_a_known_zone(seeded: TestClient) -> None:
    assert post(seeded, "spaces", {"zone_id": C1, "number": "   "}).status_code == 422
    assert post(seeded, "spaces", {"zone_id": EM_CAR, "number": "X-1"}).status_code == 404


def test_a_disabled_space_is_not_counted_as_free(seeded: TestClient, caplog) -> None:
    before = car_free(seeded)
    with caplog.at_level(logging.INFO, logger="deeco.audit"):
        response = post(seeded, f"spaces/{C1_05}/disable", {"reason": " Ramp works "})
    assert response.status_code == 200, response.text
    assert (response.json()["status"], response.json()["disabled_reason"]) == (
        "disabled",
        "Ramp works",
    )
    assert car_free(seeded) == before - 1
    audit = [r.getMessage() for r in caplog.records if r.name == "deeco.audit"]
    assert any("action=disable entity=space" in m and "reason" in m for m in audit)


def test_disabling_an_occupied_space_is_refused_with_the_reason(seeded: TestClient) -> None:
    response = post(seeded, f"spaces/{C1_01}/disable", {"reason": "Ramp works"})
    assert response.status_code == 422
    detail = response.json()["detail"]
    assert detail.startswith("Chỗ C1-01 đang có đăng ký của Công ty TNHH Acme")
    assert "01/06/2026" in detail
    assert get(seeded, f"spaces/{C1_01}")["status"] == "active"


def test_a_registration_starting_later_also_blocks_disabling(seeded: TestClient) -> None:
    response = post(seeded, f"spaces/{C1_03}/disable", {"reason": "Ramp works"})
    assert response.status_code == 422
    assert "Công ty CP Lotus" in response.json()["detail"]
    assert "01/01/2027" in response.json()["detail"]


def test_disabling_needs_a_reason_and_an_active_space(seeded: TestClient) -> None:
    assert post(seeded, f"spaces/{C1_05}/disable", {"reason": "  "}).status_code == 422
    already = post(seeded, f"spaces/{C1_04}/disable", {"reason": "Again"})
    assert already.status_code == 422
    assert already.json()["detail"] == "Chỗ C1-04 đã tạm ngưng sử dụng."


def test_enabling_puts_the_space_back_and_clears_the_reason(seeded: TestClient) -> None:
    before = car_free(seeded)
    response = post(seeded, f"spaces/{C1_04}/enable")
    assert response.status_code == 200, response.text
    assert (response.json()["status"], response.json()["disabled_reason"]) == ("active", None)
    assert car_free(seeded) == before + 1
    assert post(seeded, f"spaces/{C1_04}/enable").status_code == 422


def test_a_disabled_space_cannot_be_allocated_or_extended_onto(seeded: TestClient) -> None:
    # A registration that ended last month, then the space is disabled.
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
    assert post(seeded, f"spaces/{C1_05}/disable", {"reason": "Ramp works"}).status_code == 200
    longer = seeded.patch(
        f"{API}/allocations/{past.json()['allocation_id']}",
        json={"end_date": "2026-12-31"},
        headers=HEADERS,
    )
    assert longer.status_code == 422
    assert longer.json()["detail"] == "Chỗ C1-05 đang tạm ngưng sử dụng."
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
    # Capacity is active spaces in active zones: C1-04 is disabled.
    assert (by_type["car"]["in_use"], by_type["car"]["capacity"]) == (2, 4)
    assert (by_type["scooter"]["in_use"], by_type["scooter"]["capacity"]) == (4, 4)
    assert (by_type["car"]["waiting"], by_type["scooter"]["waiting"]) == (0, 2)
    spaces = sorted(v["space_number"] for v in usage["vehicles"])
    assert spaces == ["C1-01", "C1-02", "S1-01", "S1-02", "S1-03", "S1-04"]
    s1_01 = next(v for v in usage["vehicles"] if v["space_number"] == "S1-01")
    assert s1_01["card_code"] == "0004"


def test_usage_on_another_day_follows_the_registrations(seeded: TestClient) -> None:
    october = get(seeded, "usage", on_date="2026-10-15")
    assert "C1-03" in {v["space_number"] for v in october["vehicles"]}  # Chi, ended 31 Oct
    january = get(seeded, "usage", on_date=str(date(2027, 1, 15)))
    holder = next(v for v in january["vehicles"] if v["space_number"] == "C1-03")
    assert holder["start_date"] == "2027-01-01"


def test_another_tenants_spaces_are_not_visible(seeded: TestClient) -> None:
    assert seeded.get(f"{API}/spaces/{C1_01}", headers=OTHER).status_code == 404
    other = seeded.post(f"{API}/spaces/{C1_05}/disable", json={"reason": "x"}, headers=OTHER)
    assert other.status_code == 404
    assert get(seeded, f"spaces/{C1_05}")["status"] == "active"
