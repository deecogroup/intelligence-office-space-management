"""US-21 (#62) Waitlist page: the queue per vehicle type and taking an entry off it.

They run on SQLite and, with TEST_DATABASE_URL, on PostgreSQL.

Seed (BeBee): S1 is full; the scooter queue is Bình (Acme, plate 59F1-999.99) then Mai
(Orchid, no plate yet). Anh (Acme) holds C1-001. The car queue is empty.
"""

import logging

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from deeco.modules.parking import seed as parking_seed

BEBEE = parking_seed.BEBEE_TENANT_ID
HEADERS = {"X-Tenant-Id": str(BEBEE)}
API = "/api/v1/parking"


def sid(key: str) -> str:
    return str(parking_seed.seed_id(BEBEE, key))


BINH = sid("waitlist:binh-scooter")
MAI = sid("waitlist:mai-scooter")
C1_01_ALLOC = sid("allocation:c1-01")


@pytest.fixture
def seeded(client: TestClient) -> TestClient:
    with Session(client.app.state.engine) as session:
        parking_seed.seed(session)
    return client


def queue(client: TestClient, vehicle_type: str = "scooter") -> list[dict]:
    resp = client.get(f"{API}/waitlist", params={"vehicle_type": vehicle_type}, headers=HEADERS)
    assert resp.status_code == 200, resp.text
    return resp.json()


def remove(client: TestClient, entry_id: str, **body):
    return client.post(f"{API}/waitlist/{entry_id}/remove", json=body, headers=HEADERS)


def test_the_scooter_queue_lists_first_in_line_first_with_names(seeded: TestClient) -> None:
    rows = queue(seeded)
    assert [(r["id"], r["position"], r["status"]) for r in rows] == [
        (BINH, 1, "waiting"),
        (MAI, 2, "waiting"),
    ]
    assert rows[0]["company_name"] == "Công ty TNHH Acme"
    assert rows[0]["member_name"] == "Trần Thị Bình"
    assert rows[0]["plate"] == "59F199999"
    assert rows[1]["company_name"] == "Công ty TNHH Orchid"
    assert rows[1]["plate"] is None
    assert rows[0]["kind"] == "new"
    assert rows[0]["swap_from_space_number"] is None


def test_queues_are_per_vehicle_type(seeded: TestClient) -> None:
    assert queue(seeded, "car") == []


def test_a_swap_entry_names_the_space_its_member_keeps(seeded: TestClient) -> None:
    resp = seeded.post(
        f"{API}/allocations/{C1_01_ALLOC}/swap-waitlist",
        json={"new_vehicle_type": "scooter"},
        headers=HEADERS,
    )
    assert resp.status_code == 201, resp.text
    swap = queue(seeded)[2]
    assert (swap["position"], swap["kind"]) == (3, "swap")
    assert swap["member_name"] == "Nguyễn Văn Anh"
    assert (swap["swap_from_zone_name"], swap["swap_from_space_number"]) == ("C1", "C1-001")


def test_removing_the_first_moves_the_others_up_and_keeps_the_reason(
    seeded: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO, logger="deeco.audit"):
        resp = remove(seeded, BINH, reason="  Found parking elsewhere  ")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert (body["status"], body["status_reason"], body["position"]) == (
        "removed",
        "Found parking elsewhere",
        None,
    )
    assert [(r["id"], r["position"]) for r in queue(seeded)] == [(MAI, 1)]
    audit = [r.getMessage() for r in caplog.records if r.name == "deeco.audit"]
    assert any("actor=staff action=leave_waitlist entity=waitlist_entry" in m for m in audit)


def test_removing_needs_a_reason(seeded: TestClient) -> None:
    assert remove(seeded, BINH, reason="   ").status_code == 422
    assert remove(seeded, BINH).status_code == 422
    assert len(queue(seeded)) == 2


def test_an_entry_is_removed_once(seeded: TestClient) -> None:
    assert remove(seeded, BINH, reason="Duplicate").status_code == 200
    again = remove(seeded, BINH, reason="Duplicate")
    assert again.status_code == 422, again.text
    assert again.json()["detail"] == "Mục này đã rời danh sách chờ."


def test_an_unknown_or_other_tenants_entry_is_not_found(seeded: TestClient) -> None:
    other = {"X-Tenant-Id": "00000000-0000-0000-0000-000000000001"}
    resp = seeded.post(f"{API}/waitlist/{BINH}/remove", json={"reason": "x"}, headers=other)
    assert resp.status_code == 404
    assert len(queue(seeded)) == 2
