"""Correct a registration (Admin > Registration, Edit): `PATCH /parking/allocations/{id}` with
the vehicle (owner and company follow it), the zone (code takes its first free space, DC-98)
or the card code, checked as approval checks them.

Seed facts used below (see the Directory and Parking seeds): C1-005 is the only free car
space; C1-001 is Anh's, C1-002 Binh's (Acme); C1-004 is disabled; S1-001 is a scooter space.
Em (Acme) and Chi (Lotus) have cars with no live registration. Cards 0009-0012 are in
stock; 0001 is Anh's. Acme may hold 3 cars and holds 2.
"""

from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from deeco.core.tenancy import set_tenant
from deeco.modules.directory import service as directory
from deeco.modules.directory.schemas import CompanyUpdate
from deeco.modules.parking import seed as parking_seed
from deeco.modules.parking.service import tenant_today

BEBEE = parking_seed.BEBEE_TENANT_ID
HEADERS = {"X-Tenant-Id": str(BEBEE)}
TODAY = tenant_today()
API = "/api/v1/parking"


def sid(key: str) -> str:
    return str(parking_seed.seed_id(BEBEE, key))


@pytest.fixture
def seeded(client: TestClient) -> TestClient:
    with Session(client.app.state.engine) as session:
        parking_seed.seed(session)
    return client


def allocate(client: TestClient, **overrides) -> dict:
    body = {
        "vehicle_id": sid("vehicle:car-em"),
        "space_id": sid("space:C1-05"),
        "start_date": str(TODAY),
        "confirm_short_notice": True,
    } | overrides
    response = client.post(f"{API}/allocations", json=body, headers=HEADERS)
    assert response.status_code == 201, response.text
    return response.json()


def patch(client: TestClient, allocation_id: str, body: dict):
    return client.patch(f"{API}/allocations/{allocation_id}", json=body, headers=HEADERS)


def card(client: TestClient, code: str) -> dict:
    rows = client.get(f"{API}/cards", params={"search": code}, headers=HEADERS).json()
    return next(c for c in rows if c["code"] == code)


def stock(client: TestClient) -> int:
    return client.get(f"{API}/cards/stock", headers=HEADERS).json()["in_stock"]


def binh_allocation(client: TestClient) -> str:
    return sid("allocation:c1-02")


def car_zone(client: TestClient, name: str = "C2", places: int = 1) -> str:
    body = {"name": name, "vehicle_type": "car", "capacity": places}
    response = client.post(f"{API}/zones", json=body, headers=HEADERS)
    assert response.status_code == 201, response.text
    return response.json()["id"]


def test_a_registration_moves_to_another_zone_of_the_same_type(seeded: TestClient) -> None:
    allocation_id = binh_allocation(seeded)
    response = patch(seeded, allocation_id, {"zone_id": car_zone(seeded)})
    assert response.status_code == 200, response.text
    row = response.json()
    assert (row["space_number"], row["member_name"], row["card_code"]) == (
        "C2-001",
        "Trần Thị Bình",
        "0002",
    )
    # C1-002 is free now: another car can take it.
    allocate(seeded, space_id=sid("space:C1-02"))


@pytest.mark.parametrize(
    ("zone", "status", "message"),
    [
        ("full", 409, "Không còn chỗ trống cho ô tô trong khu C3"),
        ("zone:S1", 422, "dành cho xe máy"),
        ("zone:none", 404, "khu vực"),
    ],
)
def test_moving_to_a_zone_that_does_not_fit_is_refused(
    seeded: TestClient, zone: str, status: int, message: str
) -> None:
    if zone == "full":
        zone_id = car_zone(seeded, "C3")
        allocate(seeded, space_id=None, zone_id=zone_id)
    else:
        zone_id = sid(zone)
    response = patch(seeded, binh_allocation(seeded), {"zone_id": zone_id})
    assert response.status_code == status, response.text
    assert message in response.json()["detail"]
    # Staff never pick a space.
    by_space = patch(seeded, binh_allocation(seeded), {"space_id": sid("space:C1-05")})
    assert by_space.status_code == 422


def test_correcting_the_vehicle_moves_owner_company_and_card(seeded: TestClient) -> None:
    row = allocate(seeded)
    assert (row["company_name"], row["card_code"]) == ("Công ty TNHH Acme", "0009")
    response = patch(seeded, row["allocation_id"], {"vehicle_id": sid("vehicle:car-chi")})
    assert response.status_code == 200, response.text
    fixed = response.json()
    assert (fixed["member_name"], fixed["company_name"], fixed["plate"]) == (
        "Lê Minh Chi",
        "Công ty CP Lotus",
        "51F-246.80",
    )
    # The card follows the registration to the corrected vehicle.
    assert (fixed["card_code"], fixed["card_status"]) == ("0009", "active")
    assert card(seeded, "0009")["vehicle_id"] == sid("vehicle:car-chi")
    # Em's car is free again.
    em = allocate(seeded, space_id=sid("space:C1-02"), start_date=str(TODAY + timedelta(days=400)))
    assert em["plate"] == "51A-999.01"


@pytest.mark.parametrize(
    ("vehicle", "status", "message"),
    [
        ("car-anh", 409, "Xe này đã có chỗ"),
        ("scooter-giang", 422, "dành cho ô tô"),
        ("scooter-khanh-old", 422, "ngưng dùng"),
    ],
)
def test_a_vehicle_that_does_not_fit_is_refused(
    seeded: TestClient, vehicle: str, status: int, message: str
) -> None:
    row = allocate(seeded)
    response = patch(seeded, row["allocation_id"], {"vehicle_id": sid(f"vehicle:{vehicle}")})
    assert response.status_code == status
    assert message in response.json()["detail"]
    # Nothing changed.
    again = seeded.get(f"{API}/vehicles", params={"on_date": str(TODAY)}, headers=HEADERS).json()
    assert any(
        v["allocation_id"] == row["allocation_id"] and v["plate"] == "51A-999.01" for v in again
    )


def test_moving_to_another_company_respects_its_lease_limit(seeded: TestClient) -> None:
    row = allocate(seeded, vehicle_id=sid("vehicle:car-chi"))  # Lotus
    with Session(seeded.app.state.engine) as session:
        set_tenant(session, BEBEE)
        # Acme holds 2 cars; with a limit of 2 it cannot take a third.
        directory.update_company(
            session,
            BEBEE,
            parking_seed.seed_id(BEBEE, "company:acme"),
            CompanyUpdate(car_space_limit=2),
            "staff",
        )
    response = patch(seeded, row["allocation_id"], {"vehicle_id": sid("vehicle:car-em")})
    assert response.status_code == 422
    assert "theo hợp đồng" in response.json()["detail"]


def test_correcting_the_card_code_returns_the_wrong_card_to_stock(seeded: TestClient) -> None:
    row = allocate(seeded)
    assert (row["card_code"], stock(seeded)) == ("0009", 3)
    response = patch(seeded, row["allocation_id"], {"card_code": " 0010 "})
    assert response.status_code == 200, response.text
    assert (response.json()["card_code"], response.json()["card_status"]) == ("0010", "active")
    assert card(seeded, "0009")["status"] == "in_stock"
    assert stock(seeded) == 3
    # A code the building gave that BeBee did not have yet is added and issued.
    assert patch(seeded, row["allocation_id"], {"card_code": "B-77"}).json()["card_code"] == "B-77"
    # The same code again changes nothing; an empty code takes the card back.
    assert patch(seeded, row["allocation_id"], {"card_code": "b-77"}).status_code == 200
    cleared = patch(seeded, row["allocation_id"], {"card_code": ""})
    assert cleared.json()["card_code"] is None
    assert card(seeded, "B-77")["status"] == "in_stock"


def test_a_card_issued_to_another_vehicle_is_refused(seeded: TestClient) -> None:
    row = allocate(seeded)
    response = patch(seeded, row["allocation_id"], {"card_code": "0001"})
    assert response.status_code == 409
    assert "không còn trong kho" in response.json()["detail"]
    # The registration keeps its card.
    assert card(seeded, "0009")["status"] == "active"


def test_several_fields_change_together(seeded: TestClient) -> None:
    row = allocate(seeded, issue_card=False)
    end = str(TODAY + timedelta(days=60))
    response = patch(
        seeded,
        row["allocation_id"],
        {"vehicle_id": sid("vehicle:car-chi"), "end_date": end, "card_code": "0011"},
    )
    assert response.status_code == 200, response.text
    fixed = response.json()
    assert (fixed["plate"], fixed["end_date"], fixed["card_code"]) == ("51F-246.80", end, "0011")
    assert card(seeded, "0011")["vehicle_id"] == sid("vehicle:car-chi")


def test_another_tenant_cannot_correct_it(seeded: TestClient) -> None:
    row = allocate(seeded)
    other = {"X-Tenant-Id": str(parking_seed.seed_id(BEBEE, "no-such-tenant"))}
    response = seeded.patch(
        f"{API}/allocations/{row['allocation_id']}", json={"card_code": "0010"}, headers=other
    )
    assert response.status_code in (401, 403, 404)
