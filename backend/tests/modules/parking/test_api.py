import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from deeco.modules.parking import seed as parking_seed

BEBEE = parking_seed.BEBEE_TENANT_ID
OTHER = parking_seed.OTHER_TENANT_ID
ACME = parking_seed.seed_id(BEBEE, "company:acme")
LOTUS = parking_seed.seed_id(BEBEE, "company:lotus")


@pytest.fixture
def seeded(client: TestClient) -> TestClient:
    with Session(client.app.state.engine) as session:
        parking_seed.seed(session)
    return client


def get(client: TestClient, path: str, tenant=BEBEE, **params):
    return client.get(
        f"/api/v1/parking/{path}", params=params, headers={"X-Tenant-Id": str(tenant)}
    )


def test_lists_the_tenants_vehicles_with_their_cards(seeded: TestClient) -> None:
    response = get(seeded, "vehicles", on_date="2026-11-21")
    assert response.status_code == 200
    rows = response.json()
    # 9 seeded allocations minus the ended and the voided one.
    assert len(rows) == 7
    by_space = {r["space_number"]: r for r in rows}
    assert set(by_space) == {"C1-001", "C1-002", "C1-003", "S1-001", "S1-002", "S1-003", "S1-004"}
    c1 = by_space["C1-001"]
    assert (c1["card_code"], c1["vehicle_type"]) == ("0001", "car")
    # Names, plate and brand come from Directory.
    assert (c1["company_name"], c1["member_name"]) == ("Công ty TNHH Acme", "Nguyễn Văn Anh")
    assert (c1["plate"], c1["brand_model"]) == ("51A-123.45", "Toyota Vios")
    # S1-003 changed vehicle: the list shows the current one.
    assert by_space["S1-003"]["plate"] == "59-D3 456.78"
    # Sorted by company name (CP Lotus before TNHH Acme), then zone and space.
    assert [r["space_number"] for r in rows] == [
        "C1-003",
        "S1-002",
        "S1-003",
        "C1-001",
        "C1-002",
        "S1-001",
        "S1-004",
    ]
    assert by_space["C1-003"]["start_date"] == "2027-01-01"  # future start, no card yet
    assert by_space["C1-003"]["card_code"] is None
    # S1-002 lost card 0005; only the replacement shows.
    assert by_space["S1-002"]["card_code"] == "0006"


def test_filters_by_company_and_date(seeded: TestClient) -> None:
    acme = get(seeded, "vehicles", on_date="2026-11-21", company_id=str(ACME)).json()
    assert {r["company_id"] for r in acme} == {str(ACME)}
    assert sorted(r["space_number"] for r in acme) == ["C1-001", "C1-002", "S1-001", "S1-004"]

    later = get(seeded, "vehicles", on_date="2027-07-01").json()
    assert "C1-002" not in {r["space_number"] for r in later}  # ended 30 Jun 2027

    earlier = get(seeded, "vehicles", on_date="2026-10-01").json()
    assert "C1-003" in [r["space_number"] for r in earlier if r["card_status"] == "locked"]


def test_filters_by_period(seeded: TestClient) -> None:
    # 1-30 Nov 2026: C1-003's future allocation (from 1 Jan 2027) is outside the period.
    rows = get(seeded, "vehicles", on_date="2026-11-01", to_date="2026-11-30").json()
    assert sorted(r["space_number"] for r in rows) == [
        "C1-001",
        "C1-002",
        "S1-001",
        "S1-002",
        "S1-003",
        "S1-004",
    ]
    counts = get(seeded, "companies", on_date="2026-11-01", to_date="2026-11-30").json()
    assert {r["company_id"]: r["vehicle_count"] for r in counts} == {str(ACME): 4, str(LOTUS): 2}
    # A single day: S1-003 (from 1 Oct, new vehicle from 1 Nov) counts on 1 Nov.
    one_day = get(seeded, "vehicles", on_date="2026-11-01", to_date="2026-11-01").json()
    assert "S1-003" in {r["space_number"] for r in one_day}
    reversed_period = get(seeded, "vehicles", on_date="2026-11-30", to_date="2026-11-01")
    assert reversed_period.status_code == 422


def test_lists_companies_with_counts(seeded: TestClient) -> None:
    response = get(seeded, "companies", on_date="2026-11-21")
    assert response.status_code == 200
    companies = response.json()
    assert [(c["company_name"], c["vehicle_count"]) for c in companies] == [
        ("Công ty CP Lotus", 3),
        ("Công ty TNHH Acme", 4),
    ]
    assert {c["company_id"] for c in companies} == {str(ACME), str(LOTUS)}


def test_each_tenant_sees_only_its_own_vehicles(seeded: TestClient) -> None:
    other = get(seeded, "vehicles", tenant=OTHER, on_date="2026-11-21").json()
    assert len(other) == 7
    assert {r["plate"][:2] for r in other} == {"30", "29"}  # tenant B's own vehicles
    assert {r["company_id"] for r in other}.isdisjoint({str(ACME), str(LOTUS)})
    assert get(seeded, "vehicles", tenant=uuid.uuid4()).json() == []
    # Another tenant's company id gives nothing, not that tenant's rows.
    assert get(seeded, "vehicles", tenant=OTHER, company_id=str(ACME)).json() == []


def test_paging(seeded: TestClient) -> None:
    all_rows = get(seeded, "vehicles", on_date="2026-11-21").json()
    page = get(seeded, "vehicles", on_date="2026-11-21", offset=2, limit=3).json()
    assert page == all_rows[2:5]


@pytest.mark.parametrize(
    ("headers", "params"),
    [
        ({}, {}),
        ({"X-Tenant-Id": "not-a-uuid"}, {}),
        ({"X-Tenant-Id": str(BEBEE)}, {"limit": 501}),
        ({"X-Tenant-Id": str(BEBEE)}, {"company_id": "acme"}),
        ({"X-Tenant-Id": str(BEBEE)}, {"on_date": "21/11/2026"}),
    ],
)
def test_invalid_requests(client: TestClient, headers: dict, params: dict) -> None:
    response = client.get("/api/v1/parking/vehicles", headers=headers, params=params)
    assert response.status_code == 422


def test_company_spaces_held_route(seeded: TestClient) -> None:
    """#73: the company form's limit warning."""
    response = get(seeded, f"companies/{ACME}/spaces-held")
    assert response.status_code == 200, response.text
    assert (response.json()["car"], response.json()["scooter"]) == (2, 2)
    assert get(seeded, f"companies/{uuid.uuid4()}/spaces-held").status_code == 404
