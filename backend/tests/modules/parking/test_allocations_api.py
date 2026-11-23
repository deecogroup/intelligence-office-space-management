import os
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from deeco.modules.parking import seed as parking_seed
from deeco.modules.parking import service
from deeco.modules.parking.models import Card
from deeco.modules.parking.service import tenant_today

BEBEE = parking_seed.BEBEE_TENANT_ID
HEADERS = {"X-Tenant-Id": str(BEBEE)}
TODAY = tenant_today()


def sid(key: str) -> str:
    return str(parking_seed.seed_id(BEBEE, key))


# Seed facts used below: C1-05 is the only free car space and car-em has no live allocation;
# 4 cards (0009-0012) are in stock; C1-04 is disabled; S1 is full.
EM_CAR = sid("vehicle:car-em")
C1_05 = sid("space:C1-05")


@pytest.fixture
def seeded(client: TestClient) -> TestClient:
    with Session(client.app.state.engine) as session:
        parking_seed.seed(session)
    return client


def post(client: TestClient, path: str, body: dict):
    return client.post(f"/api/v1/parking/{path}", json=body, headers=HEADERS)


def allocate(client: TestClient, **overrides):
    # Most tests start today; the 1-day card notice rule has its own tests below.
    body = {
        "vehicle_id": EM_CAR,
        "space_id": C1_05,
        "start_date": str(TODAY),
        "confirm_short_notice": True,
    } | overrides
    return post(client, "allocations", body)


def stock(client: TestClient) -> int:
    return client.get("/api/v1/parking/cards/stock", headers=HEADERS).json()["in_stock"]


def test_create_allocation_issues_the_next_card(seeded: TestClient) -> None:
    assert stock(seeded) == 4
    response = allocate(seeded)
    assert response.status_code == 201
    row = response.json()
    assert (row["space_number"], row["plate"], row["member_name"]) == (
        "C1-05",
        "51A-999.01",
        "Võ Thị Em",
    )
    assert row["company_name"] == "Công ty TNHH Acme"  # copied from the owner
    assert (row["card_code"], row["card_status"]) == ("0009", "active")
    assert stock(seeded) == 3
    free = seeded.get(
        "/api/v1/parking/availability", params={"vehicle_type": "car"}, headers=HEADERS
    ).json()
    assert free["free_count"] == 0


def test_create_without_card(seeded: TestClient) -> None:
    row = allocate(seeded, issue_card=False).json()
    assert row["card_code"] is None
    assert stock(seeded) == 4


@pytest.mark.parametrize(
    ("overrides", "status", "message"),
    [
        ({"space_id": sid("space:S1-01")}, 422, "dành cho xe máy"),
        ({"space_id": sid("space:C1-04")}, 422, "tạm ngưng"),
        ({"space_id": sid("space:C1-01")}, 409, "không còn trống"),
        # Anh's car already holds C1-01.
        ({"vehicle_id": sid("vehicle:car-anh")}, 409, "Xe này đã có chỗ"),
        (
            {"vehicle_id": sid("vehicle:scooter-khanh-old"), "space_id": sid("space:S1-01")},
            422,
            "ngưng dùng",
        ),
        ({"end_date": str(TODAY - timedelta(days=1))}, 422, "Ngày kết thúc"),
        ({"space_id": sid("space:none")}, 404, "chỗ đậu"),
    ],
)
def test_create_is_refused_with_a_reason(
    seeded: TestClient, overrides: dict, status: int, message: str
) -> None:
    response = allocate(seeded, **overrides)
    assert response.status_code == status
    assert message in str(response.json()["detail"])


def test_space_with_a_later_allocation_is_refused(seeded: TestClient) -> None:
    # C1-03 has an allocation from 1 Jan 2027: an open-ended start before it overlaps.
    response = allocate(seeded, space_id=sid("space:C1-03"))
    assert response.status_code == 409


def test_no_card_in_stock(seeded: TestClient) -> None:
    with Session(seeded.app.state.engine) as session:
        for code in ("0009", "0010", "0011", "0012"):
            session.get(Card, parking_seed.seed_id(BEBEE, f"card:{code}")).status = "retired"
        session.commit()
    response = allocate(seeded)
    assert response.status_code == 422
    assert "Hết thẻ" in response.json()["detail"]
    assert allocate(seeded, issue_card=False).status_code == 201


def test_end_in_the_past_locks_the_card(seeded: TestClient) -> None:
    allocation = allocate(seeded, start_date=str(TODAY - timedelta(days=30))).json()
    response = post(
        seeded,
        f"allocations/{allocation['allocation_id']}/end",
        {"end_date": str(TODAY - timedelta(days=1)), "end_reason": "cancelled"},
    )
    assert response.status_code == 200
    ended = response.json()
    assert (ended["card_status"], ended["end_reason"]) == ("locked", "cancelled")
    # Ending again is refused; the space is free from today.
    again = post(seeded, f"allocations/{allocation['allocation_id']}/end", {"end_date": str(TODAY)})
    assert again.status_code == 422
    free = seeded.get(
        "/api/v1/parking/availability", params={"vehicle_type": "car"}, headers=HEADERS
    ).json()
    assert [c["number"] for c in free["candidates"]] == ["C1-05"]


def test_end_in_the_future_keeps_the_card_active(seeded: TestClient) -> None:
    allocation = allocate(seeded).json()
    ended = post(
        seeded,
        f"allocations/{allocation['allocation_id']}/end",
        {"end_date": str(TODAY + timedelta(days=10))},
    ).json()
    assert (ended["card_status"], ended["end_reason"]) == ("active", "ended_by_staff")


def test_void_returns_the_card_to_stock(seeded: TestClient) -> None:
    allocation = allocate(seeded).json()
    assert stock(seeded) == 3
    path = f"allocations/{allocation['allocation_id']}/void"
    assert post(seeded, path, {"reason": ""}).status_code == 422
    assert post(seeded, path, {"reason": "Duyệt nhầm"}).status_code == 204
    assert stock(seeded) == 4
    assert post(seeded, path, {"reason": "again"}).status_code == 422
    # The space and vehicle are free again.
    assert allocate(seeded).status_code == 201


def test_update_dates(seeded: TestClient) -> None:
    allocation = allocate(seeded, issue_card=False).json()
    path = f"/api/v1/parking/allocations/{allocation['allocation_id']}"
    end = str(TODAY + timedelta(days=40))
    response = seeded.patch(path, json={"end_date": end}, headers=HEADERS)
    assert response.status_code == 200
    assert response.json()["end_date"] == end
    bad = seeded.patch(path, json={"end_date": str(TODAY - timedelta(days=1))}, headers=HEADERS)
    assert bad.status_code == 422
    # Chi's car (its allocation ended 31 Oct) takes C1-05 right after the new end date.
    after = allocate(
        seeded,
        vehicle_id=sid("vehicle:car-chi"),
        start_date=str(TODAY + timedelta(days=41)),
        issue_card=False,
    )
    assert after.status_code == 201
    # Making the first allocation open-ended again would overlap it.
    clash = seeded.patch(path, json={"end_date": None}, headers=HEADERS)
    assert clash.status_code == 409


# US-07 (#48): approval rules


def free_cars(client: TestClient, start=TODAY) -> int:
    query = f"vehicle_type=car&start_date={start}"
    return client.get(f"/api/v1/parking/availability?{query}", headers=HEADERS).json()["free_count"]


def test_start_before_tomorrow_needs_confirmation_and_saves_nothing(seeded: TestClient) -> None:
    response = allocate(seeded, confirm_short_notice=False)
    assert response.status_code == 422
    body = response.json()
    assert body["code"] == "confirmation_required"
    assert f"{TODAY + timedelta(days=1):%d/%m/%Y}" in body["detail"]
    assert (free_cars(seeded), stock(seeded)) == (1, 4)

    assert allocate(seeded, confirm_short_notice=True).status_code == 201


def test_start_tomorrow_needs_no_confirmation(seeded: TestClient) -> None:
    tomorrow = TODAY + timedelta(days=1)
    response = allocate(seeded, start_date=str(tomorrow), confirm_short_notice=False)
    assert response.status_code == 201


def test_taken_space_offers_the_next_free_space(seeded: TestClient) -> None:
    response = allocate(seeded, space_id=sid("space:C1-01"))
    assert response.status_code == 409
    assert "Chỗ trống tiếp theo: C1-05 (C1)" in response.json()["detail"]


def test_second_approval_of_the_same_space_is_refused(seeded: TestClient) -> None:
    assert allocate(seeded).status_code == 201
    # A second staff member approves C1-05 for another car.
    response = allocate(seeded, vehicle_id=sid("vehicle:car-chi"))
    assert response.status_code == 409
    detail = response.json()["detail"]
    assert "C1-05 không còn trống" in detail
    assert "Không còn chỗ trống cho ô tô" in detail


def test_stock_suggests_the_lowest_card(seeded: TestClient) -> None:
    response = seeded.get("/api/v1/parking/cards/stock", headers=HEADERS)
    assert response.json() == {"in_stock": 4, "next_code": "0009"}


def test_staff_pick_a_card_from_stock_by_code(seeded: TestClient) -> None:
    row = allocate(seeded, card_code="0011").json()
    assert (row["card_code"], row["card_status"]) == ("0011", "active")
    stock_now = seeded.get("/api/v1/parking/cards/stock", headers=HEADERS).json()
    assert stock_now == {"in_stock": 3, "next_code": "0009"}


def test_a_new_building_card_code_is_added_and_issued(seeded: TestClient) -> None:
    row = allocate(seeded, card_code=" b-777 ").json()
    assert (row["card_code"], row["card_status"]) == ("B-777", "active")
    assert stock(seeded) == 4


def test_a_card_in_use_is_refused_and_nothing_is_allocated(seeded: TestClient) -> None:
    response = allocate(seeded, card_code="0001")
    assert response.status_code == 409
    assert "0001" in response.json()["detail"]
    assert free_cars(seeded) == 1


def test_card_code_needs_issue_card(seeded: TestClient) -> None:
    assert allocate(seeded, card_code="0009", issue_card=False).status_code == 422


@pytest.mark.parametrize(
    ("start", "end", "first", "last"),
    [(14, None, "full", None), (15, 14, "half", "half"), (1, 15, "full", "full")],
)
def test_fee_basis_follows_the_15th(
    seeded: TestClient, start: int, end: int | None, first: str, last: str | None
) -> None:
    month = TODAY.replace(day=1) + timedelta(days=62)  # a month that starts after today
    start_date = month.replace(day=start)
    end_date = (month + timedelta(days=31)).replace(day=end) if end else None
    row = allocate(
        seeded,
        start_date=str(start_date),
        end_date=str(end_date) if end_date else None,
        issue_card=False,
    ).json()
    assert (row["first_month"], row["last_month"]) == (first, last)


@pytest.mark.skipif(
    not os.getenv("TEST_DATABASE_URL"), reason="the overlap constraint needs PostgreSQL"
)
def test_race_is_stopped_by_the_database_with_the_next_free_space(
    seeded: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert allocate(seeded).status_code == 201
    # Both approvals passed the check before either was saved: only the constraint is left.
    monkeypatch.setattr(service, "_overlaps", lambda *args, **kwargs: False)
    response = allocate(seeded, vehicle_id=sid("vehicle:car-chi"))
    assert response.status_code == 409
    assert "vừa được người khác duyệt" in response.json()["detail"]
    assert "Không còn chỗ trống cho ô tô" in response.json()["detail"]
