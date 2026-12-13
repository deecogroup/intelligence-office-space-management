"""US-11 Adjust a space (#52): staff swap a space's type, or queue the holder for it.

Each test is one Given/When/Then of the issue's test scenarios, one of its rules, or one of
the decisions in docs/decisions/DC-52-us-11-adjust-space.md. They run on SQLite and, with
TEST_DATABASE_URL, on PostgreSQL.

Seed (BeBee):
- Anh (administrator of Acme) holds C1-001 with car 51A-123.45 since 1 Jun 2026, card 0001.
- Acme may hold 3 scooter spaces and holds 2 (S1-001, S1-004); Lotus may hold 2 and holds 2.
- S1 is full; with `free_spaces=True` zones C2 and S2 add free spaces (S2-001, S2-002 ...).
- Cards 0009 to 0012 are in stock.
"""

import uuid
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from deeco.core.tenancy import set_tenant
from deeco.modules.directory import service as directory
from deeco.modules.directory.schemas import VehicleCreate
from deeco.modules.parking import seed as parking_seed
from deeco.modules.parking import service
from deeco.modules.parking.service import tenant_today

BEBEE = parking_seed.BEBEE_TENANT_ID
HEADERS = {"X-Tenant-Id": str(BEBEE)}
API = "/api/v1/parking"
TODAY = tenant_today()
# Two days ahead: no short-notice confirmation needed (a card is registered a day ahead).
SOON = TODAY + timedelta(days=2)


def sid(key: str) -> str:
    return str(parking_seed.seed_id(BEBEE, key))


C1_01 = sid("allocation:c1-01")  # Anh's car allocation on C1-001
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


def add_vehicle(
    client: TestClient,
    member: str = "anh",
    plate: str = "59-K1 777.88",
    vehicle_type: str = "scooter",
) -> str:
    """A vehicle of the new type in Directory, as staff add it before approving."""
    with Session(client.app.state.engine) as session:
        set_tenant(session, BEBEE)
        vehicle = directory.create_vehicle(
            session,
            BEBEE,
            VehicleCreate(
                member_id=sid(f"member:{member}"),
                plate=plate,
                vehicle_type=vehicle_type,
                brand_model="Honda Lead",
            ),
            "staff",
        )
    return str(vehicle.id)


def swap(client: TestClient, allocation_id: str, vehicle_id: str, **body):
    payload = {
        "new_vehicle_type": "scooter",
        "new_vehicle_id": vehicle_id,
        "effective_date": str(SOON),
        **body,
    }
    return client.post(f"{API}/allocations/{allocation_id}/swap", json=payload, headers=HEADERS)


def waitlist(client: TestClient, allocation_id: str, **body):
    payload = {"new_vehicle_type": "scooter", **body}
    return client.post(
        f"{API}/allocations/{allocation_id}/swap-waitlist", json=payload, headers=HEADERS
    )


def preview(client: TestClient, allocation_id: str, **params):
    params.setdefault("new_vehicle_type", "scooter")
    return client.get(f"{API}/allocations/{allocation_id}/swap", params=params, headers=HEADERS)


def card(client: TestClient, code: str) -> dict:
    return client.get(f"{API}/cards/{sid(f'card:{code}')}", headers=HEADERS).json()


def queue(client: TestClient) -> list:
    """Everyone waiting for a scooter space now (Parking's own list)."""
    with Session(client.app.state.engine) as session:
        set_tenant(session, BEBEE)
        return service.list_waitlist(session, BEBEE, "scooter")


def entry_now(client: TestClient, entry_id: str):
    with Session(client.app.state.engine) as session:
        set_tenant(session, BEBEE)
        return service.get_waitlist_entry(session, BEBEE, uuid.UUID(entry_id))


# Scenario 1 (AC 1, AC 2): a free scooter space; staff approve a car-to-scooter swap: the car
# allocation ends and the scooter one starts on the same date.


def test_a_free_space_of_the_new_type_is_found(seeded_free: TestClient) -> None:
    shown = preview(seeded_free, C1_01, effective_date=str(SOON))
    assert shown.status_code == 200, shown.text
    body = shown.json()
    assert body["availability"]["free_count"] == 15
    assert body["availability"]["candidates"][0]["number"] == "S2-001"
    # DC-98: the zone picker, each zone of the new type with its free spaces.
    assert [(z["zone_name"], z["free_count"]) for z in body["zones"]] == [("S1", 0), ("S2", 15)]
    assert body["limit_reason"] is None
    assert body["limit_reason_vi"] is None
    assert (body["current_card"], body["in_stock"]) == ("0001", 4)
    assert body["waiting"] is None


def test_swap_ends_the_car_allocation_and_starts_the_scooter_one(seeded_free: TestClient) -> None:
    scooter = add_vehicle(seeded_free)
    response = swap(seeded_free, C1_01, scooter)
    assert response.status_code == 201, response.text
    old, new = response.json()["old_allocation"], response.json()["new_allocation"]
    assert (old["end_reason"], old["end_date"]) == ("swapped", str(SOON - timedelta(days=1)))
    assert (new["start_date"], new["end_date"]) == (str(SOON), None)
    assert (new["space_number"], new["vehicle_type"]) == ("S2-001", "scooter")
    # Decision 1: the scooter parks on the scooter space, not the car.
    assert new["vehicle_id"] == scooter and new["plate"] == "59-K1 777.88"
    assert old["vehicle_id"] == ANH_CAR


def test_a_move_within_the_same_type_keeps_the_vehicle_and_frees_its_own_space(
    seeded_free: TestClient,
) -> None:
    # Lotus holds its 2 of 2 scooter spaces; Hoa moves her scooter to another scooter space.
    # Her own space ends the day before, so the lease limit does not count it twice.
    hoa = sid("allocation:s1-02")
    shown = preview(seeded_free, hoa, effective_date=str(SOON)).json()
    assert shown["limit_reason"] is None
    response = swap(seeded_free, hoa, sid("vehicle:scooter-hoa"))
    assert response.status_code == 201, response.text
    body = response.json()
    new = body["new_allocation"]
    assert (new["space_number"], new["vehicle_type"]) == ("S2-001", "scooter")
    assert new["vehicle_id"] == sid("vehicle:scooter-hoa")
    vi, en = body["drafts"]
    assert "to another scooter space" in en["body"]
    assert en["subject"].startswith("Space change approved")
    assert vi["subject"].startswith("Đã duyệt đổi chỗ đậu cho xe")


def test_the_card_is_replaced_by_default(seeded_free: TestClient) -> None:
    body = swap(seeded_free, C1_01, add_vehicle(seeded_free)).json()
    assert body["new_allocation"]["card_code"] == "0009"
    old_card = card(seeded_free, "0001")
    assert (old_card["status"], old_card["plate"]) == ("locked", "51A-123.45")


def test_kept_card_moves_to_the_new_space_and_vehicle_with_its_history(
    seeded_free: TestClient,
) -> None:
    body = swap(seeded_free, C1_01, add_vehicle(seeded_free), card_action="keep").json()
    assert body["new_allocation"]["card_code"] == "0001"
    kept = card(seeded_free, "0001")
    assert kept["status"] == "active"
    assert kept["allocation_id"] == body["new_allocation"]["allocation_id"]
    assert kept["plate"] == "59-K1 777.88"
    assert kept["history"][-1]["action"] == "move_allocation"


def test_drafts_come_in_both_languages(seeded_free: TestClient) -> None:
    drafts = swap(seeded_free, C1_01, add_vehicle(seeded_free)).json()["drafts"]
    assert [d["language"] for d in drafts] == ["vi", "en"]
    assert "S2-001" in drafts[0]["body"] and "S2-001" in drafts[1]["body"]


# Scenario 3 (as far as it goes without US-09): after the swap, the car space is free for the
# car queue from the effective date.


def test_the_old_space_is_free_from_the_effective_date(seeded_free: TestClient) -> None:
    swap(seeded_free, C1_01, add_vehicle(seeded_free))
    free = seeded_free.get(
        f"{API}/availability",
        params={"vehicle_type": "car", "start_date": str(SOON), "limit": 50},
        headers=HEADERS,
    ).json()
    assert "C1-001" in [c["number"] for c in free["candidates"]]


# Scenario 2 (AC 3): no scooter space: the customer keeps the car space and is #N in the
# scooter queue, and is told so.


def test_none_free_keeps_the_space_and_queues_the_holder(seeded: TestClient) -> None:
    assert preview(seeded, C1_01).json()["availability"]["free_count"] == 0
    ahead = len(queue(seeded))
    response = waitlist(seeded, C1_01, new_vehicle_id=add_vehicle(seeded))
    assert response.status_code == 201, response.text
    body = response.json()
    entry = body["waitlist_entry"]
    assert (entry["kind"], entry["status"], entry["vehicle_type"]) == ("swap", "waiting", "scooter")
    # Number N: behind everyone already waiting for a scooter space.
    assert entry["plate"] == "59K177788" and entry["position"] == ahead + 1
    assert body["kept_allocation"]["allocation_id"] == C1_01
    assert body["kept_allocation"]["end_date"] is None
    vi, en = body["drafts"]
    assert f"#{entry['position']}" in vi["body"] and f"#{entry['position']}" in en["body"]
    # The preview now shows the open entry.
    assert preview(seeded, C1_01).json()["waiting"]["id"] == entry["id"]


def test_joining_twice_returns_the_same_entry(seeded: TestClient) -> None:
    first = waitlist(seeded, C1_01).json()["waitlist_entry"]
    second = waitlist(seeded, C1_01).json()["waitlist_entry"]
    assert second["id"] == first["id"]


def test_the_swap_closes_the_holders_swap_entry(seeded_free: TestClient) -> None:
    entry = waitlist(seeded_free, C1_01).json()["waitlist_entry"]
    swap(seeded_free, C1_01, add_vehicle(seeded_free))
    assert preview(seeded_free, C1_01).json()["waiting"] is None
    left = entry_now(seeded_free, entry["id"])
    assert (left.status, left.position) == ("allocated", None)


# Scenario 4: a withdrawn swap request leaves the queue; the car space is unchanged.


def test_a_withdrawn_request_leaves_the_queue_and_keeps_the_space(seeded: TestClient) -> None:
    entry = waitlist(seeded, C1_01).json()["waitlist_entry"]
    response = seeded.post(
        f"{API}/waitlist/{entry['id']}/withdraw",
        json={"reason": "The customer kept the car"},
        headers=HEADERS,
    )
    assert response.status_code == 200, response.text
    assert (response.json()["status"], response.json()["position"]) == ("withdrawn", None)
    assert preview(seeded, C1_01).json()["waiting"] is None
    rows = seeded.get(f"{API}/vehicles", headers=HEADERS).json()
    c1 = next(r for r in rows if r["allocation_id"] == C1_01)
    assert (c1["space_number"], c1["end_date"], c1["card_code"]) == ("C1-001", None, "0001")


def test_withdrawing_needs_a_reason(seeded: TestClient) -> None:
    entry = waitlist(seeded, C1_01).json()["waitlist_entry"]
    response = seeded.post(
        f"{API}/waitlist/{entry['id']}/withdraw", json={"reason": " "}, headers=HEADERS
    )
    assert response.status_code == 422


# Refused with the reason.


@pytest.mark.parametrize(
    ("vehicle", "reason"),
    [
        ({"member": "binh", "plate": "59-K1 111.11"}, "không thuộc người giữ chỗ"),
        ({"vehicle_type": "car", "plate": "51K-222.33"}, "không phải xe máy"),
    ],
)
def test_the_new_vehicle_must_be_the_holders_of_the_new_type(
    seeded_free: TestClient, vehicle: dict, reason: str
) -> None:
    response = swap(seeded_free, C1_01, add_vehicle(seeded_free, **vehicle))
    assert response.status_code == 422
    assert reason in response.json()["detail"]


def test_code_takes_the_first_free_space_of_the_zone_picked(seeded_free: TestClient) -> None:
    # DC-98: staff pick a zone (or none), never a space.
    scooter = add_vehicle(seeded_free)
    by_space = swap(seeded_free, C1_01, scooter, space_id=sid("space:S2-02"))
    assert by_space.status_code == 422
    response = swap(seeded_free, C1_01, scooter, zone_id=sid("zone:S2"))
    assert response.status_code == 201, response.text
    assert response.json()["new_allocation"]["space_number"] == "S2-001"


def test_a_zone_of_another_type_is_refused(seeded_free: TestClient) -> None:
    response = swap(seeded_free, C1_01, add_vehicle(seeded_free), zone_id=sid("zone:C2"))
    assert response.status_code == 422
    assert "dành cho ô tô" in response.json()["detail"]


def test_a_full_zone_is_refused(seeded: TestClient) -> None:
    response = swap(seeded, C1_01, add_vehicle(seeded), zone_id=sid("zone:S1"))
    assert response.status_code == 409
    assert "trong khu S1" in response.json()["detail"]


def test_the_company_lease_limit_applies(seeded_free: TestClient) -> None:
    # Lotus holds its 2 scooter spaces; Dũng's car allocation starts 1 Jan 2027.
    dung = sid("allocation:c1-03-future")
    response = swap(
        seeded_free,
        dung,
        add_vehicle(seeded_free, member="dung", plate="59-K1 333.44"),
        effective_date="2027-01-02",
    )
    assert response.status_code == 422
    assert "2/2" in response.json()["detail"]
    shown = preview(seeded_free, dung, effective_date="2027-01-02").json()
    assert "2/2" in shown["limit_reason"]
    assert "so no more can be approved" in shown["limit_reason"]
    assert "theo hợp đồng" in shown["limit_reason_vi"]


def test_the_old_space_keeps_at_least_one_day(seeded_free: TestClient) -> None:
    response = swap(seeded_free, C1_01, add_vehicle(seeded_free), effective_date="2026-06-01")
    assert response.status_code == 422
    assert "01/06/2026" in response.json()["detail"]


def test_replace_with_no_stock_changes_nothing(seeded_free: TestClient) -> None:
    for code in ("0009", "0010", "0011", "0012"):
        seeded_free.post(
            f"{API}/cards/{sid(f'card:{code}')}/status", json={"status": "retired"}, headers=HEADERS
        )
    response = swap(seeded_free, C1_01, add_vehicle(seeded_free))
    assert response.status_code == 422
    assert "Hết thẻ" in response.json()["detail"]
    assert preview(seeded_free, C1_01).json()["allocation"]["end_date"] is None


# Dates (decision 3): short notice and past dates need a confirmation.


def test_a_short_notice_date_needs_confirmation(seeded_free: TestClient) -> None:
    scooter = add_vehicle(seeded_free)
    refused = swap(seeded_free, C1_01, scooter, effective_date=str(TODAY))
    assert refused.status_code == 422 and refused.json()["code"] == "confirmation_required"
    done = swap(seeded_free, C1_01, scooter, effective_date=str(TODAY), confirm_short_notice=True)
    assert done.status_code == 201, done.text


def test_a_past_date_needs_confirmation_and_keeps_the_card(seeded_free: TestClient) -> None:
    scooter = add_vehicle(seeded_free)
    past = str(TODAY - timedelta(days=3))
    refused = swap(seeded_free, C1_01, scooter, effective_date=past, card_action="keep")
    assert refused.status_code == 422 and refused.json()["code"] == "confirmation_required"
    done = swap(
        seeded_free, C1_01, scooter, effective_date=past, card_action="keep", confirm_past_date=True
    )
    assert done.status_code == 201, done.text
    # The old allocation's end was processed, but the kept card had moved first.
    assert done.json()["new_allocation"]["card_code"] == "0001"
    assert card(seeded_free, "0001")["status"] == "active"


def test_unknown_allocation_or_vehicle(seeded_free: TestClient) -> None:
    unknown = sid("allocation:nope")
    assert swap(seeded_free, unknown, add_vehicle(seeded_free)).status_code == 404
    assert swap(seeded_free, C1_01, sid("vehicle:nope")).status_code == 404
    assert waitlist(seeded_free, unknown).status_code == 404


def confirmation(client: TestClient, allocation_id: str, zone: str | None = None, **params):
    params = {"new_vehicle_type": "scooter", "effective_date": str(SOON)} | params
    if zone:
        params["zone_id"] = sid(f"zone:{zone}")
    return client.get(
        f"{API}/allocations/{allocation_id}/swap/confirmation", params=params, headers=HEADERS
    )


def test_the_confirmation_shown_before_approving_is_the_one_the_swap_gives(
    seeded_free: TestClient,
) -> None:
    # DC-98: no space is picked; the preview names the space the swap will take.
    shown = confirmation(seeded_free, C1_01)
    assert shown.status_code == 200, shown.text
    assert {d["language"] for d in shown.json()} == {"vi", "en"}
    assert "S2-001" in shown.json()[0]["body"]
    done = swap(seeded_free, C1_01, add_vehicle(seeded_free))
    assert done.status_code == 201, done.text
    assert shown.json() == done.json()["drafts"]


def test_the_confirmation_follows_the_zone_picked(seeded_free: TestClient) -> None:
    assert "S2-001" in confirmation(seeded_free, C1_01, "S2").json()[0]["body"]
    # A zone of the other type has no space for a scooter.
    assert confirmation(seeded_free, C1_01, "C2").status_code == 422
    # A full zone: nothing to preview.
    assert confirmation(seeded_free, C1_01, "S1").status_code == 409
