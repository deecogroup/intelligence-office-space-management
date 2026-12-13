"""US-09 (#50) offer a freed space to the queue: holds, decline, expiry, conversion.

They run on SQLite and, with TEST_DATABASE_URL, on PostgreSQL.

Seed (BeBee): S1 is full (S1-001 Giang, Acme); the scooter queue is Bình (#1, plate
59F1-999.99) then Mai (#2, no plate). Car spaces: C1-001 Anh, C1-005 free; nobody waits
for a car.
"""

import logging
import uuid
from datetime import UTC, datetime, time, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update
from sqlalchemy.orm import Session

from deeco.core.exceptions import BusinessRuleError
from deeco.core.tenancy import set_tenant
from deeco.modules.directory import service as directory
from deeco.modules.directory.schemas import VehicleCreate
from deeco.modules.parking import daily, service
from deeco.modules.parking import seed as parking_seed
from deeco.modules.parking.models import WaitlistEntry
from deeco.modules.parking.schemas import AllocationCreate
from deeco.modules.parking.service import TENANT_TIME_ZONE, tenant_today

BEBEE = parking_seed.BEBEE_TENANT_ID
HEADERS = {"X-Tenant-Id": str(BEBEE)}
API = "/api/v1/parking"
TODAY = tenant_today()
YESTERDAY = TODAY - timedelta(days=1)


def sid(key: str) -> str:
    return str(parking_seed.seed_id(BEBEE, key))


S1 = sid("zone:S1")
S1_01 = sid("space:S1-01")
S1_01_ALLOC = sid("allocation:s1-01")
C1_01_ALLOC = sid("allocation:c1-01")
BINH = sid("waitlist:binh-scooter")
MAI = sid("waitlist:mai-scooter")


@pytest.fixture
def seeded(client: TestClient) -> TestClient:
    with Session(client.app.state.engine) as session:
        parking_seed.seed(session)
    return client


def post(client: TestClient, path: str, body: dict | None = None):
    return client.post(f"{API}/{path}", json=body or {}, headers=HEADERS)


def get(client: TestClient, path: str, **params):
    response = client.get(f"{API}/{path}", params=params, headers=HEADERS)
    assert response.status_code == 200, response.text
    return response.json()


def end(client: TestClient, allocation: str, day) -> None:
    response = post(client, f"allocations/{allocation}/end", {"end_date": str(day)})
    assert response.status_code == 200, response.text


def holds(client: TestClient) -> list[dict]:
    return get(client, "holds")


def queue(client: TestClient, vehicle_type: str = "scooter") -> list[dict]:
    return get(client, "waitlist", vehicle_type=vehicle_type)


def expires(hold: dict) -> datetime:
    value = datetime.fromisoformat(hold["expires_at"])
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def deadline(days: int) -> datetime:
    return datetime.combine(TODAY + timedelta(days=days), time.max, tzinfo=TENANT_TIME_ZONE)


def test_an_ended_allocation_holds_the_space_for_the_first_in_line(seeded: TestClient) -> None:
    end(seeded, S1_01_ALLOC, YESTERDAY)
    [hold] = holds(seeded)
    assert (hold["space_number"], hold["waitlist_entry_id"], hold["status"]) == (
        "S1-001",
        BINH,
        "offered",
    )
    assert hold["held_from"] == str(TODAY)
    assert expires(hold) == deadline(3)
    rows = queue(seeded)
    assert [(r["id"], r["position"], r["status"]) for r in rows] == [
        (BINH, 1, "offered"),
        (MAI, 2, "waiting"),
    ]
    assert rows[0]["hold"]["id"] == hold["id"]
    assert rows[1]["hold"] is None
    # The held space is not free for anyone else.
    assert get(seeded, "availability", vehicle_type="scooter")["free_count"] == 0
    zone = next(z for z in get(seeded, "zones") if z["name"] == "S1")
    assert (zone["held_count"], zone["offered_count"], zone["free_count"]) == (3, 1, 0)
    space = get(seeded, f"spaces/{S1_01}")
    assert space["hold"]["waitlist_entry_id"] == BINH


def test_a_future_end_is_offered_by_the_daily_pass_from_the_day_after(
    seeded: TestClient,
) -> None:
    end(seeded, S1_01_ALLOC, TODAY + timedelta(days=2))
    assert holds(seeded) == []
    later = datetime.combine(TODAY + timedelta(days=3), time(9), tzinfo=TENANT_TIME_ZONE)
    done = daily.run_once(seeded.app.state.engine, [BEBEE], now=later)
    assert done[BEBEE] == (1, 0, 0)
    [hold] = holds(seeded)
    assert (hold["waitlist_entry_id"], hold["held_from"]) == (BINH, str(TODAY + timedelta(days=3)))
    # The pass is idempotent.
    assert daily.run_once(seeded.app.state.engine, [BEBEE], now=later)[BEBEE] == (0, 0, 0)
    assert len(holds(seeded)) == 1


def test_with_an_empty_queue_the_space_simply_becomes_free(seeded: TestClient) -> None:
    before = get(seeded, "availability", vehicle_type="car")["free_count"]
    end(seeded, C1_01_ALLOC, YESTERDAY)
    assert holds(seeded) == []
    assert get(seeded, "availability", vehicle_type="car")["free_count"] == before + 1


def test_declining_offers_the_space_to_the_next_in_line(seeded: TestClient, caplog) -> None:
    end(seeded, S1_01_ALLOC, YESTERDAY)
    [first] = holds(seeded)
    with caplog.at_level(logging.INFO, logger="deeco.audit"):
        response = post(seeded, f"holds/{first['id']}/decline", {"reason": "Found parking"})
    assert response.status_code == 200, response.text
    assert (response.json()["status"], response.json()["status_reason"]) == (
        "declined",
        "Found parking",
    )
    [second] = holds(seeded)
    assert (second["waitlist_entry_id"], second["space_number"]) == (MAI, "S1-001")
    assert [(r["id"], r["position"]) for r in queue(seeded)] == [(MAI, 1)]
    audit = [r.getMessage() for r in caplog.records if r.name == "deeco.audit"]
    assert any("action=declined_offer entity=space_hold" in m for m in audit)
    # Declining needs a reason, and only once.
    assert post(seeded, f"holds/{second['id']}/decline", {"reason": " "}).status_code == 422
    assert post(seeded, f"holds/{first['id']}/decline", {"reason": "x"}).status_code == 422


def test_an_unconfirmed_hold_expires_and_the_next_is_offered(seeded: TestClient) -> None:
    end(seeded, S1_01_ALLOC, YESTERDAY)
    after = deadline(3) + timedelta(minutes=1)
    done = daily.run_once(seeded.app.state.engine, [BEBEE], now=after.astimezone(UTC))
    assert done[BEBEE] == (0, 1, 0)
    [hold] = holds(seeded)
    assert hold["waitlist_entry_id"] == MAI
    expired = get(seeded, "holds", active_only=False)
    assert {h["status"] for h in expired} == {"expired", "offered"}
    # Bình left the queue as expired; Mai is first.
    assert [(r["id"], r["position"]) for r in queue(seeded)] == [(MAI, 1)]


def test_a_confirmed_hold_waits_for_staff_and_does_not_expire(seeded: TestClient) -> None:
    end(seeded, S1_01_ALLOC, YESTERDAY)
    [hold] = holds(seeded)
    confirmed = post(seeded, f"holds/{hold['id']}/confirm")
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["status"] == "confirmed"
    assert post(seeded, f"holds/{hold['id']}/confirm").status_code == 200  # again: no change
    far = datetime.now(UTC) + timedelta(days=60)
    assert daily.run_once(seeded.app.state.engine, [BEBEE], now=far)[BEBEE] == (0, 0, 0)
    assert holds(seeded)[0]["status"] == "confirmed"


def test_approving_the_held_space_for_its_request_converts_the_hold(seeded: TestClient) -> None:
    request_id = uuid.uuid4()
    engine = seeded.app.state.engine
    with Session(engine) as session:
        set_tenant(session, BEBEE)
        session.execute(
            update(WaitlistEntry)
            .where(WaitlistEntry.id == uuid.UUID(BINH))
            .values(request_id=request_id)
        )
        scooter = directory.create_vehicle(
            session,
            BEBEE,
            VehicleCreate(
                member_id=sid("member:binh"), plate="59F1-999.99", vehicle_type="scooter"
            ),
            "staff",
        )
        session.commit()
    end(seeded, S1_01_ALLOC, YESTERDAY)
    [hold] = holds(seeded)

    def allocate(source_request_id):
        with Session(engine) as session:
            set_tenant(session, BEBEE)
            return service.create_allocation(
                session,
                BEBEE,
                AllocationCreate(
                    vehicle_id=scooter.id,
                    space_id=uuid.UUID(S1_01),
                    start_date=TODAY,
                    confirm_short_notice=True,
                    issue_card=False,
                    source_request_id=source_request_id,
                ),
                "staff",
            )

    with pytest.raises(BusinessRuleError, match="đang được giữ"):
        allocate(uuid.uuid4())
    allocation = allocate(request_id)
    done = get(seeded, f"holds/{hold['id']}")
    assert (done["status"], done["allocation_id"]) == ("converted", str(allocation.allocation_id))
    assert holds(seeded) == []
    # Approval then takes the customer off the queue (channels does it after allocating).
    with Session(engine) as session:
        set_tenant(session, BEBEE)
        service.leave_waitlist(
            session, BEBEE, uuid.UUID(BINH), status="allocated", reason=None, actor="staff"
        )
    assert [(r["id"], r["position"], r["hold"]) for r in queue(seeded)] == [(MAI, 1, None)]


def test_removing_an_offered_customer_passes_the_space_on(seeded: TestClient) -> None:
    end(seeded, S1_01_ALLOC, YESTERDAY)
    removed = post(seeded, f"waitlist/{BINH}/remove", {"reason": "Moved out"})
    assert removed.status_code == 200, removed.text
    [hold] = holds(seeded)
    assert hold["waitlist_entry_id"] == MAI
    released = [h for h in get(seeded, "holds", active_only=False) if h["status"] == "released"]
    assert released[0]["status_reason"] == "Nhân viên đã đưa khách ra khỏi danh sách chờ."


def places(client: TestClient, zone: str, count: int):
    return client.patch(f"{API}/zones/{zone}", json={"capacity": count}, headers=HEADERS)


def test_a_new_or_put_back_place_goes_to_the_queue_first(seeded: TestClient) -> None:
    assert places(seeded, S1, 6).status_code == 200
    assert {(h["space_number"], h["waitlist_entry_id"]) for h in holds(seeded)} == {
        ("S1-005", BINH),
        ("S1-006", MAI),
    }
    # Nobody else waits: the next new place is simply free.
    assert places(seeded, S1, 7).status_code == 200
    assert len(holds(seeded)) == 2
    with Session(seeded.app.state.engine) as session:
        set_tenant(session, BEBEE)
        joined = service.join_waitlist(
            session,
            BEBEE,
            member_id=uuid.UUID(sid("member:em")),
            vehicle_type="car",
            plate=None,
            request_id=uuid.uuid4(),
            actor="system",
        )
        session.commit()
    # Growing C1 puts back C1-004 (blocked before DC-98), offered to the car customer.
    grown = places(seeded, sid("zone:C1"), 5)
    assert grown.status_code == 200, grown.text
    put_back = {h["space_number"]: h["waitlist_entry_id"] for h in holds(seeded)}
    assert put_back["C1-004"] == str(joined.entry.id)


def test_a_held_space_cannot_be_taken_away_or_extended_onto(seeded: TestClient) -> None:
    end(seeded, S1_01_ALLOC, YESTERDAY)
    # S1-001 is held for Bình, the others are in use: the zone cannot give up a place.
    refused = places(seeded, S1, 3)
    assert refused.status_code == 422
    assert "sức chứa tối thiểu là 4" in refused.json()["detail"]
    longer = seeded.patch(
        f"{API}/allocations/{S1_01_ALLOC}",
        json={"end_date": str(TODAY + timedelta(days=30))},
        headers=HEADERS,
    )
    assert longer.status_code == 422
    assert longer.json()["detail"] == (
        f"Chỗ S1-001 đang được giữ cho khách trong danh sách chờ từ {TODAY:%d/%m/%Y}."
    )


def test_the_swap_entry_takes_its_held_space_and_frees_the_old_one(seeded: TestClient) -> None:
    for entry in (BINH, MAI):
        assert post(seeded, f"waitlist/{entry}/remove", {"reason": "x"}).status_code == 200
    joined = post(
        seeded, f"allocations/{C1_01_ALLOC}/swap-waitlist", {"new_vehicle_type": "scooter"}
    )
    assert joined.status_code == 201, joined.text
    swap_entry = joined.json()["waitlist_entry"]["id"]
    end(seeded, S1_01_ALLOC, YESTERDAY)
    [hold] = holds(seeded)
    assert hold["waitlist_entry_id"] == swap_entry
    # The new space takes the holder's own scooter (US-11, DC-52 decision 1).
    with Session(seeded.app.state.engine) as session:
        set_tenant(session, BEBEE)
        scooter = directory.create_vehicle(
            session,
            BEBEE,
            VehicleCreate(
                member_id=sid("member:anh"), plate="59-K1 777.88", vehicle_type="scooter"
            ),
            "staff",
        )
    swapped = post(
        seeded,
        f"allocations/{C1_01_ALLOC}/swap",
        {
            "new_vehicle_type": "scooter",
            "new_vehicle_id": str(scooter.id),
            # No zone: code takes the space held for the swap entry (DC-98).
            "effective_date": str(TODAY),
            # Today leaves no day to register the card (US-11 decision 3).
            "confirm_short_notice": True,
        },
    )
    assert swapped.status_code == 201, swapped.text
    assert swapped.json()["new_allocation"]["space_id"] == S1_01
    assert get(seeded, f"holds/{hold['id']}")["status"] == "converted"
    assert queue(seeded) == []


def test_the_hold_length_is_a_tenant_setting(seeded: TestClient) -> None:
    assert get(seeded, "settings") == {"offer_hold_days": 3}
    changed = seeded.put(f"{API}/settings", json={"offer_hold_days": 5}, headers=HEADERS)
    assert changed.status_code == 200, changed.text
    assert changed.json() == {"offer_hold_days": 5}
    assert (
        seeded.put(f"{API}/settings", json={"offer_hold_days": 0}, headers=HEADERS).status_code
        == 422
    )
    end(seeded, S1_01_ALLOC, YESTERDAY)
    assert expires(holds(seeded)[0]) == deadline(5)


def test_staff_can_offer_a_space_that_was_free_already(seeded: TestClient) -> None:
    nobody = post(seeded, "waitlist/offer", {"vehicle_type": "car"})
    assert nobody.status_code == 422
    assert nobody.json()["detail"] == "Không có ai đang chờ chỗ ô tô."
    full = post(seeded, "waitlist/offer", {"vehicle_type": "scooter"})
    assert full.status_code == 422
    assert full.json()["detail"] == "Không có chỗ xe máy nào trống để mời."
    with Session(seeded.app.state.engine) as session:
        parking_seed.seed_free_spaces(session, BEBEE)
        session.commit()
    offered = post(seeded, "waitlist/offer", {"vehicle_type": "scooter"})
    assert offered.status_code == 201, offered.text
    assert (offered.json()["space_number"], offered.json()["waitlist_entry_id"]) == ("S2-001", BINH)


def test_listeners_hear_about_holds_after_the_commit(seeded: TestClient) -> None:
    heard = []
    unsubscribe = service.on_hold_changed(lambda bind, tenant, hold, status: heard.append(status))
    try:
        end(seeded, S1_01_ALLOC, YESTERDAY)
        [hold] = holds(seeded)
        post(seeded, f"holds/{hold['id']}/decline", {"reason": "No"})
    finally:
        unsubscribe()
    assert heard == ["offered", "declined", "offered"]
