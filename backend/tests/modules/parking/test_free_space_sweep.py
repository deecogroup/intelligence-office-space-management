"""#72: the daily pass offers spaces that are free while customers wait.

US-09's offers start when something happens to a space. These spaces became free without
such an event: they are written straight into the table, as the seed's free zones are (and
as spaces free before US-09 went live were). They run on SQLite and, with
TEST_DATABASE_URL, on PostgreSQL.

Seed (BeBee): S1 is full; the scooter queue is Bình (#1) then Mai (#2). Car spaces C1-005
(and C2-001 to C2-10 with the free zones) are free; nobody waits for a car. The free zones
add S2-001 to S2-15.
"""

from datetime import timedelta

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from deeco.core.tenancy import set_tenant
from deeco.modules.parking import daily
from deeco.modules.parking import seed as parking_seed
from deeco.modules.parking.models import Space
from deeco.modules.parking.service import tenant_today

BEBEE = parking_seed.BEBEE_TENANT_ID
HEADERS = {"X-Tenant-Id": str(BEBEE)}
API = "/api/v1/parking"


def sid(key: str) -> str:
    return str(parking_seed.seed_id(BEBEE, key))


BINH = sid("waitlist:binh-scooter")
MAI = sid("waitlist:mai-scooter")
S1_01_ALLOC = sid("allocation:s1-01")


def get(client: TestClient, path: str, **params):
    response = client.get(f"{API}/{path}", params=params, headers=HEADERS)
    assert response.status_code == 200, response.text
    return response.json()


def held(client: TestClient) -> set[tuple[str, str]]:
    """(waitlist entry, space number) of each active hold."""
    return {(h["waitlist_entry_id"], h["space_number"]) for h in get(client, "holds")}


def run(client: TestClient) -> tuple[int, int, int]:
    return daily.run_once(client.app.state.engine, [BEBEE])[BEBEE]


def seed(client: TestClient, *, free_spaces: bool) -> None:
    with Session(client.app.state.engine) as session:
        parking_seed.seed(session, free_spaces=free_spaces)


def test_free_spaces_go_to_everyone_waiting_and_a_second_pass_changes_nothing(
    client: TestClient,
) -> None:
    seed(client, free_spaces=True)
    cars_free = get(client, "availability", vehicle_type="car")["free_count"]

    assert run(client) == (0, 0, 2)
    assert held(client) == {(BINH, "S2-001"), (MAI, "S2-002")}
    assert [(r["id"], r["status"]) for r in get(client, "waitlist", vehicle_type="scooter")] == [
        (BINH, "offered"),
        (MAI, "offered"),
    ]
    # Nobody waits for a car, so no car space is held.
    assert get(client, "availability", vehicle_type="car")["free_count"] == cars_free

    assert run(client) == (0, 0, 0)
    assert len(held(client)) == 2


def test_one_free_space_goes_to_the_first_in_line_only(client: TestClient) -> None:
    seed(client, free_spaces=False)
    engine = client.app.state.engine
    with Session(engine) as session:
        set_tenant(session, BEBEE)
        session.add(
            Space(tenant_id=BEBEE, zone_id=parking_seed.seed_id(BEBEE, "zone:S1"), number="S1-009")
        )
        session.commit()

    assert run(client) == (0, 0, 1)
    assert held(client) == {(BINH, "S1-009")}
    rows = get(client, "waitlist", vehicle_type="scooter")
    assert [(r["id"], r["status"]) for r in rows] == [(BINH, "offered"), (MAI, "waiting")]


def test_nothing_is_offered_without_a_free_space(client: TestClient) -> None:
    seed(client, free_spaces=False)
    assert run(client) == (0, 0, 0)
    assert held(client) == set()


def test_a_customer_already_offered_a_space_is_skipped(client: TestClient) -> None:
    seed(client, free_spaces=True)
    # Ending S1-001 offers it to Bình at once (US-09's own trigger), before any pass.
    response = client.post(
        f"{API}/allocations/{S1_01_ALLOC}/end",
        json={"end_date": str(tenant_today() - timedelta(days=1))},
        headers=HEADERS,
    )
    assert response.status_code == 200, response.text
    assert held(client) == {(BINH, "S1-001")}

    assert run(client) == (0, 0, 1)
    assert held(client) == {(BINH, "S1-001"), (MAI, "S2-001")}
