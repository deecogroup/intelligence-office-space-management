"""DC-77: room leases, capacity checks and company space limits.

"Today" is pinned to Thu 10 Dec 2026. They run on SQLite and, with TEST_DATABASE_URL, on
PostgreSQL.
"""

from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from deeco.core.tenancy import set_tenant
from deeco.modules.offices import leases, rules

from .test_floors_and_rooms_api import API, HEADERS, TENANT, add_floor, add_room

TODAY = date(2026, 12, 10)
DIRECTORY = "/api/v1/directory"


@pytest.fixture(autouse=True)
def pinned_today(monkeypatch) -> None:
    monkeypatch.setattr(leases, "today", lambda: TODAY)


def company(client: TestClient, name: str) -> dict:
    response = client.post(f"{DIRECTORY}/companies", json={"name": name}, headers=HEADERS)
    assert response.status_code == 201, response.text
    return response.json()


def get_company(client: TestClient, company_id: str) -> dict:
    return client.get(f"{DIRECTORY}/companies/{company_id}", headers=HEADERS).json()


@pytest.fixture
def floor(client: TestClient) -> dict:
    return add_floor(client)


@pytest.fixture
def office(client: TestClient, floor: dict) -> dict:
    """A private office: 25 m², 15,000,000 a month, 85,000 per m² service, 1 car, 4 scooters."""
    return add_room(
        client,
        floor["id"],
        name="3.02",
        car_parking=1,
        scooter_parking=4,
        service_fee_per_m2=85_000,
    )


@pytest.fixture
def cowork(client: TestClient, floor: dict) -> dict:
    """A cowork room: 20 seats at 2,500,000 a seat, 2 car and 6 scooter spaces."""
    return add_room(
        client,
        floor["id"],
        name="3.05",
        kind="cowork",
        max_seats=20,
        area_m2="96.00",
        monthly_fee=2_500_000,
        car_parking=2,
        scooter_parking=6,
    )


def lease(client: TestClient, room_id: str, company_id: str, start: str, **extra):
    body = {"company_id": company_id, "start_date": start, **extra}
    return client.post(f"{API}/rooms/{room_id}/leases", json=body, headers=HEADERS)


def ok(response) -> dict:
    assert response.status_code in (200, 201), response.text
    return response.json()


# Private offices


def test_a_private_office_lease_copies_the_fees_and_sets_the_space_limits(
    client: TestClient, office: dict
) -> None:
    acme = company(client, "Acme")
    made = ok(lease(client, office["id"], acme["id"], "2026-12-01", notes=" Corner "))
    assert {k: made[k] for k in ("kind", "seats", "car_parking", "scooter_parking")} == {
        "kind": "private_office",
        "seats": None,
        "car_parking": 1,
        "scooter_parking": 4,
    }
    # 15,000,000 rent, 85,000 × 25 m² service, deposit 2 × (rent + service).
    assert (made["monthly_fee"], made["seat_fee"], made["service_fee"]) == (
        15_000_000,
        None,
        2_125_000,
    )
    assert made["deposit"] == 34_250_000
    assert (made["status"], made["company_name"], made["room_name"]) == ("running", "Acme", "3.02")
    assert made["floor_name"] == "Floor 3" and made["notes"] == "Corner"
    limits = get_company(client, acme["id"])
    assert (limits["car_space_limit"], limits["scooter_space_limit"]) == (1, 4)
    assert limits["space_limit_from_leases"] is True
    # Staff can no longer type the limits; other fields still change.
    typed = client.patch(
        f"{DIRECTORY}/companies/{acme['id']}", json={"car_space_limit": 5}, headers=HEADERS
    )
    assert typed.status_code == 422
    assert "room leases" in typed.json()["detail"]
    assert (
        ok(
            client.patch(
                f"{DIRECTORY}/companies/{acme['id']}", json={"phone": "0901"}, headers=HEADERS
            )
        )["phone"]
        == "0901"
    )


def test_a_private_office_has_one_company_at_a_time(client: TestClient, office: dict) -> None:
    acme, lotus = company(client, "Acme"), company(client, "Lotus")
    ok(lease(client, office["id"], acme["id"], "2026-12-01", end_date="2027-02-28"))
    clash = lease(client, office["id"], lotus["id"], "2027-02-28")
    assert clash.status_code == 409
    assert (
        clash.json()["detail"] == "3.02 is already leased to Acme from 1 Dec 2026 to 28 Feb 2027."
    )
    # From the day after the last day it is free.
    assert ok(lease(client, office["id"], lotus["id"], "2027-03-01"))["status"] == "upcoming"
    # Lotus's lease has not started, so Lotus's limits are not set yet.
    assert get_company(client, lotus["id"])["space_limit_from_leases"] is False


def test_a_private_office_lease_takes_no_seats_and_at_most_the_rooms_parking(
    client: TestClient, office: dict
) -> None:
    acme = company(client, "Acme")
    assert lease(client, office["id"], acme["id"], "2026-12-01", seats=3).status_code == 422
    too_many = lease(client, office["id"], acme["id"], "2026-12-01", car_parking=2)
    assert too_many.status_code == 422
    assert too_many.json()["detail"] == "The room allows 1 car and 4 scooter spaces."
    fewer = ok(lease(client, office["id"], acme["id"], "2026-12-01", car_parking=0, deposit=0))
    assert (fewer["car_parking"], fewer["scooter_parking"], fewer["deposit"]) == (0, 4, 0)


# Cowork


def test_cowork_seats_and_parking_never_go_past_the_room(client: TestClient, cowork: dict) -> None:
    acme, lotus, nova = company(client, "Acme"), company(client, "Lotus"), company(client, "Nova")
    assert lease(client, cowork["id"], acme["id"], "2026-12-01").status_code == 422  # no seats
    a = ok(
        lease(
            client,
            cowork["id"],
            acme["id"],
            "2026-12-01",
            seats=12,
            car_parking=1,
            end_date="2027-01-31",
        )
    )
    assert (a["monthly_fee"], a["seat_fee"], a["service_fee"]) == (30_000_000, 2_500_000, None)
    assert a["deposit"] == 60_000_000
    # 12 + 9 > 20 while Acme's lease runs.
    full = lease(client, cowork["id"], lotus["id"], "2027-01-15", seats=9)
    assert full.status_code == 409
    assert (
        full.json()["detail"]
        == "On 15 Jan 2027 3.05 would have 21 of 20 seats leased. 8 are free then."
    )
    assert ok(lease(client, cowork["id"], lotus["id"], "2027-01-15", seats=7, car_parking=1))
    # Parking: 1 + 1 + 1 > 2 car spaces while all three run.
    parked = lease(client, cowork["id"], nova["id"], "2027-01-20", seats=1, car_parking=1)
    assert parked.status_code == 409
    assert "3 of 2 car" in parked.json()["detail"]
    # After Acme's last day its seats are free again.
    assert ok(lease(client, cowork["id"], nova["id"], "2027-02-01", seats=12, car_parking=1))


def test_the_rooms_list_shows_who_uses_it_today(
    client: TestClient, floor: dict, office: dict, cowork: dict
) -> None:
    acme, lotus = company(client, "Acme"), company(client, "Lotus")
    ok(lease(client, office["id"], acme["id"], "2026-12-01"))
    ok(lease(client, cowork["id"], acme["id"], "2026-11-01", seats=5, car_parking=1))
    ok(lease(client, cowork["id"], lotus["id"], "2026-12-01", seats=3))
    # Starts later, so not counted today.
    ok(lease(client, cowork["id"], lotus["id"], "2027-01-01", seats=4))
    rooms = {
        r["name"]: r
        for r in client.get(f"{API}/floors/{floor['id']}/rooms", headers=HEADERS).json()
    }
    assert rooms["3.02"]["occupancy"] == {
        "companies": ["Acme"],
        "seats_used": 6,
        "car_parking_used": 1,
        "scooter_parking_used": 4,
    }
    assert rooms["3.05"]["occupancy"] == {
        "companies": ["Acme", "Lotus"],
        "seats_used": 8,
        "car_parking_used": 1,
        "scooter_parking_used": 0,
    }
    # Acme leases a private office (1 car, 4 scooters) and cowork seats (1 car).
    limits = get_company(client, acme["id"])
    assert (limits["car_space_limit"], limits["scooter_space_limit"]) == (2, 4)


def test_the_quote_shows_fees_deposit_and_what_is_free(client: TestClient, cowork: dict) -> None:
    acme = company(client, "Acme")
    ok(lease(client, cowork["id"], acme["id"], "2027-01-01", seats=15, car_parking=2))
    quote = ok(client.get(f"{API}/rooms/{cowork['id']}/lease-quote?seats=4", headers=HEADERS))
    assert quote == {
        "kind": "cowork",
        "seats": 4,
        "seat_fee": 2_500_000,
        "monthly_fee": 10_000_000,
        "service_fee": None,
        "deposit_months": 2,
        "deposit": 20_000_000,
        # The lowest free on any day ahead: 15 seats and 2 cars are taken from 1 Jan.
        "free_seats": 5,
        "free_car_parking": 0,
        "free_scooter_parking": 6,
    }


# Ending, voiding, deposit


def test_the_last_day_is_set_and_a_longer_lease_is_checked_again(
    client: TestClient, office: dict
) -> None:
    acme, lotus = company(client, "Acme"), company(client, "Lotus")
    a = ok(lease(client, office["id"], acme["id"], "2026-12-01", end_date="2027-01-31"))
    ok(lease(client, office["id"], lotus["id"], "2027-03-01"))
    path = f"{API}/leases/{a['id']}"
    assert client.patch(path, json={"end_date": "2026-11-30"}, headers=HEADERS).status_code == 422
    assert (
        ok(client.patch(path, json={"end_date": "2027-02-28"}, headers=HEADERS))["end_date"]
        == "2027-02-28"
    )
    longer = client.patch(path, json={"end_date": "2027-03-15"}, headers=HEADERS)
    assert longer.status_code == 409
    assert client.patch(path, json={"end_date": None}, headers=HEADERS).status_code == 409


def test_only_a_lease_that_has_not_started_is_voided(client: TestClient, office: dict) -> None:
    acme, lotus = company(client, "Acme"), company(client, "Lotus")
    started = ok(lease(client, office["id"], acme["id"], "2026-12-01", end_date="2026-12-31"))
    later = ok(lease(client, office["id"], lotus["id"], "2027-01-01"))
    refused = client.post(
        f"{API}/leases/{started['id']}/void", json={"reason": "Typo"}, headers=HEADERS
    )
    assert refused.status_code == 422
    assert (
        client.post(
            f"{API}/leases/{later['id']}/void", json={"reason": "  "}, headers=HEADERS
        ).status_code
        == 422
    )
    voided = ok(
        client.post(
            f"{API}/leases/{later['id']}/void", json={"reason": "Wrong company"}, headers=HEADERS
        )
    )
    assert (voided["status"], voided["voided_reason"]) == ("voided", "Wrong company")
    again = client.post(f"{API}/leases/{later['id']}/void", json={"reason": "x"}, headers=HEADERS)
    assert again.status_code == 409
    # A voided lease no longer holds the room, and only its notes change.
    assert ok(lease(client, office["id"], acme["id"], "2027-01-01"))
    assert (
        client.patch(
            f"{API}/leases/{later['id']}", json={"deposit": 1}, headers=HEADERS
        ).status_code
        == 422
    )
    assert (
        ok(client.patch(f"{API}/leases/{later['id']}", json={"notes": "Ignore"}, headers=HEADERS))[
            "notes"
        ]
        == "Ignore"
    )


def test_the_deposit_is_received_before_it_is_returned(client: TestClient, office: dict) -> None:
    acme = company(client, "Acme")
    a = ok(lease(client, office["id"], acme["id"], "2026-12-01"))
    path = f"{API}/leases/{a['id']}"
    assert (
        client.patch(path, json={"deposit_returned_on": "2027-01-05"}, headers=HEADERS).status_code
        == 422
    )
    ok(
        client.patch(
            path, json={"deposit_received_on": "2026-12-01", "deposit": 30_000_000}, headers=HEADERS
        )
    )
    early = client.patch(path, json={"deposit_returned_on": "2026-11-30"}, headers=HEADERS)
    assert early.status_code == 422
    done = ok(client.patch(path, json={"deposit_returned_on": "2027-01-05"}, headers=HEADERS))
    assert (done["deposit"], done["deposit_received_on"], done["deposit_returned_on"]) == (
        30_000_000,
        "2026-12-01",
        "2027-01-05",
    )


# Rooms and companies


def test_a_room_with_leases_keeps_what_its_leases_need(
    client: TestClient, office: dict, cowork: dict
) -> None:
    acme = company(client, "Acme")
    ok(lease(client, cowork["id"], acme["id"], "2027-01-01", seats=12, car_parking=2))
    room = f"{API}/rooms/{cowork['id']}"
    assert client.patch(room, json={"max_seats": 11}, headers=HEADERS).status_code == 422
    assert ok(client.patch(room, json={"max_seats": 12}, headers=HEADERS))["max_seats"] == 12
    assert client.patch(room, json={"car_parking": 1}, headers=HEADERS).status_code == 422
    assert client.patch(room, json={"kind": "private_office"}, headers=HEADERS).status_code == 422
    assert client.patch(room, json={"status": "inactive"}, headers=HEADERS).status_code == 422
    # The fee can change: the lease keeps the fee it was made with.
    ok(client.patch(room, json={"monthly_fee": 3_000_000}, headers=HEADERS))
    [kept] = client.get(f"{room}/leases", headers=HEADERS).json()
    assert kept["seat_fee"] == 2_500_000
    deleted = client.delete(room, headers=HEADERS)
    assert deleted.status_code == 422
    assert "inactive instead" in deleted.json()["detail"]


def test_an_inactive_room_or_company_is_not_leased(client: TestClient, office: dict) -> None:
    acme = company(client, "Acme")
    ok(client.patch(f"{API}/rooms/{office['id']}", json={"status": "inactive"}, headers=HEADERS))
    assert lease(client, office["id"], acme["id"], "2026-12-01").status_code == 422
    ok(client.patch(f"{API}/rooms/{office['id']}", json={"status": "active"}, headers=HEADERS))
    ok(
        client.post(
            f"{DIRECTORY}/companies/{acme['id']}/deactivate",
            json={"reason": "Left"},
            headers=HEADERS,
        )
    )
    gone = lease(client, office["id"], acme["id"], "2026-12-01")
    assert (gone.status_code, gone.json()["detail"]) == (422, "The company is deactivated.")
    unknown = lease(client, office["id"], "00000000-0000-4000-8000-000000000099", "2026-12-01")
    assert unknown.status_code == 404


def test_a_companys_leases_are_listed(client: TestClient, office: dict, cowork: dict) -> None:
    acme = company(client, "Acme")
    ok(lease(client, office["id"], acme["id"], "2026-12-01"))
    ok(lease(client, cowork["id"], acme["id"], "2027-02-01", seats=2))
    listed = client.get(f"{API}/leases", params={"company_id": acme["id"]}, headers=HEADERS).json()
    assert [(x["room_name"], x["status"]) for x in listed] == [
        ("3.05", "upcoming"),
        ("3.02", "running"),
    ]


def test_the_daily_pass_follows_leases_as_they_start_and_end(
    client: TestClient, office: dict, monkeypatch
) -> None:
    acme = company(client, "Acme")
    ok(lease(client, office["id"], acme["id"], "2026-12-20", end_date="2027-01-31"))
    assert get_company(client, acme["id"])["space_limit_from_leases"] is False

    def run(on: date) -> int:
        with Session(client.app.state.engine) as session:
            set_tenant(session, TENANT)
            return leases.refresh_all_space_limits(session, TENANT, on)

    assert run(date(2026, 12, 20)) == 1
    started = get_company(client, acme["id"])
    assert (
        started["car_space_limit"],
        started["scooter_space_limit"],
        started["space_limit_from_leases"],
    ) == (1, 4, True)
    assert run(date(2026, 12, 21)) == 0  # nothing changed, nothing written
    assert run(date(2027, 2, 1)) == 1
    ended = get_company(client, acme["id"])
    # Released: staff can type the limits again; they keep the last values.
    assert (
        ended["car_space_limit"],
        ended["scooter_space_limit"],
        ended["space_limit_from_leases"],
    ) == (1, 4, False)
    assert (
        ok(
            client.patch(
                f"{DIRECTORY}/companies/{acme['id']}", json={"car_space_limit": 3}, headers=HEADERS
            )
        )["car_space_limit"]
        == 3
    )


@pytest.mark.parametrize(
    ("kind", "fee", "per_m2", "area", "seats", "expected"),
    [
        ("private_office", 15_000_000, 85_000, "25", None, (15_000_000, None, 2_125_000)),
        ("private_office", 15_000_000, None, "25", None, (15_000_000, None, None)),
        ("cowork", 2_500_000, None, "96", 4, (10_000_000, 2_500_000, None)),
    ],
)
def test_lease_fees(kind, fee, per_m2, area, seats, expected) -> None:
    from decimal import Decimal

    assert rules.lease_fees(kind, fee, per_m2, Decimal(area), seats) == expected


def test_proposed_deposit() -> None:
    assert rules.proposed_deposit(2, 15_000_000, 2_125_000) == 34_250_000
    assert rules.proposed_deposit(0, 15_000_000, None) == 0
