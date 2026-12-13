"""US-22 manage parking cards (#64): stock, status changes, history, search and audit."""

import logging
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from deeco.core.exceptions import BusinessRuleError, ConflictError
from deeco.core.tenancy import set_tenant
from deeco.modules.parking import seed as parking_seed
from deeco.modules.parking.models import Allocation, Card
from deeco.modules.parking.service import card_range_codes, take_card_from_stock, tenant_today

BEBEE = parking_seed.BEBEE_TENANT_ID
HEADERS = {"X-Tenant-Id": str(BEBEE)}
TODAY = tenant_today()
API = "/api/v1/parking"


def sid(key: str) -> str:
    return str(parking_seed.seed_id(BEBEE, key))


# Seed: cards 0001-0012; 0003 locked (its registration ended), 0005 lost, 0009-0012 in stock.
CARD_0001 = sid("card:0001")
CARD_0003 = sid("card:0003")
CARD_0005 = sid("card:0005")
CARD_0009 = sid("card:0009")
CARD_0011 = sid("card:0011")


@pytest.fixture
def seeded(client: TestClient) -> TestClient:
    with Session(client.app.state.engine) as session:
        parking_seed.seed(session)
    return client


def get(client: TestClient, path: str, **params):
    return client.get(f"{API}/{path}", params=params, headers=HEADERS)


def post(client: TestClient, path: str, body: dict):
    return client.post(f"{API}/{path}", json=body, headers=HEADERS)


def set_status(client: TestClient, card_id: str, status: str, reason: str | None = None):
    return post(client, f"cards/{card_id}/status", {"status": status, "reason": reason})


def test_summary_and_list(seeded: TestClient) -> None:
    counts = get(seeded, "cards/summary").json()["counts"]
    assert counts == {
        "in_stock": 4,
        "active": 6,
        "locked": 1,
        "lost": 1,
        "damaged": 0,
        "retired": 0,
    }
    rows = get(seeded, "cards").json()
    assert [r["code"] for r in rows[:3]] == ["0001", "0002", "0003"]
    first = rows[0]
    assert (first["status"], first["plate"], first["company_name"]) == (
        "active",
        "51A-123.45",
        "Công ty TNHH Acme",
    )
    assert first["vehicle_type"] == "car"
    stock = get(seeded, "cards", status="in_stock").json()
    assert [r["code"] for r in stock] == ["0009", "0010", "0011", "0012"]
    assert stock[0]["plate"] is None and stock[0]["company_name"] is None


@pytest.mark.parametrize(
    ("search", "codes"),
    [
        ("0003", ["0003"]),
        ("51a12345", ["0001"]),  # plate, separators and case ignored
        ("51A-123.45", ["0001"]),
        ("acme", ["0001", "0002", "0004", "0008"]),  # company
        ("nobody", []),
    ],
)
def test_search_by_code_plate_or_company(seeded: TestClient, search: str, codes: list) -> None:
    assert [r["code"] for r in get(seeded, "cards", search=search).json()] == codes


def test_company_filter_keeps_that_companys_cards(seeded: TestClient) -> None:
    rows = get(seeded, "cards").json()
    acme = next(r["company_id"] for r in rows if r["company_name"] == "Công ty TNHH Acme")
    cards = get(seeded, "cards", company_id=acme).json()
    assert [r["code"] for r in cards] == ["0001", "0002", "0004", "0008"]
    # Cards in stock have no company, so they never show under one.
    assert all(r["company_id"] == acme for r in cards)


def test_add_one_card(seeded: TestClient) -> None:
    response = post(seeded, "cards", {"code": " a-100 "})
    assert response.status_code == 201
    assert (response.json()["code"], response.json()["status"]) == ("A-100", "in_stock")
    duplicate = post(seeded, "cards", {"code": "A-100"})
    assert duplicate.status_code == 409
    assert "A-100" in duplicate.json()["detail"]


def test_bulk_add_skips_and_reports_duplicates(seeded: TestClient) -> None:
    response = post(
        seeded, "cards/bulk", {"codes": ["0013", "0009", " 0014", "", "0013", "x" * 41]}
    )
    assert response.status_code == 200
    assert response.json() == {
        "added": ["0013", "0014"],
        "duplicates": ["0009", "0013"],
        "invalid": ["X" * 41],
    }
    assert get(seeded, "cards/summary").json()["counts"]["in_stock"] == 6
    # The existing card was not touched.
    assert get(seeded, f"cards/{CARD_0009}").json()["history"][-1]["action"] == "add"


def test_card_range_codes_keep_prefix_and_width() -> None:
    assert card_range_codes("bb-0099", " BB-0102 ") == ["BB-0099", "BB-0100", "BB-0101", "BB-0102"]
    assert card_range_codes("9", "11") == ["9", "10", "11"]
    assert card_range_codes("A7", "A7") == ["A7"]


@pytest.mark.parametrize(
    ("first", "last"),
    [
        ("BB-01", "BB-0X"),  # last does not end in a number
        ("AA-01", "BB-05"),  # different prefix
        ("0010", "0009"),  # backwards
        ("1", "1001"),  # more than 1000 cards
    ],
)
def test_card_range_codes_refused(first: str, last: str) -> None:
    with pytest.raises(BusinessRuleError):
        card_range_codes(first, last)


def test_range_add_skips_and_reports_duplicates(seeded: TestClient) -> None:
    response = post(seeded, "cards/range", {"first": "0011", "last": "0015"})
    assert response.status_code == 200
    assert response.json() == {
        "added": ["0013", "0014", "0015"],
        "duplicates": ["0011", "0012"],
        "invalid": [],
    }
    assert get(seeded, "cards/summary").json()["counts"]["in_stock"] == 7


def test_range_add_refuses_a_bad_range(seeded: TestClient) -> None:
    response = post(seeded, "cards/range", {"first": "0020", "last": "0015"})
    assert response.status_code == 422
    assert get(seeded, "cards/summary").json()["counts"]["in_stock"] == 4


def test_added_card_has_history(seeded: TestClient) -> None:
    card = post(seeded, "cards", {"code": "0099"}).json()
    history = get(seeded, f"cards/{card['id']}").json()["history"]
    assert [(h["action"], h["from_status"], h["to_status"], h["actor"]) for h in history] == [
        ("add", None, "in_stock", "staff")
    ]


@pytest.mark.parametrize(
    ("card", "status"),
    [
        (CARD_0001, "in_stock"),  # active straight back to stock
        (CARD_0001, "retired"),
        (CARD_0009, "active"),  # issuing only goes through approving a registration
        (CARD_0009, "locked"),
        (CARD_0005, "active"),  # lost
    ],
)
def test_status_changes_outside_the_table_are_refused(
    seeded: TestClient, card: str, status: str
) -> None:
    response = set_status(seeded, card, status, "Test")
    assert response.status_code == 422
    assert "Không thể chuyển thẻ" in response.json()["detail"]


def test_lock_and_unlock_need_a_reason(seeded: TestClient) -> None:
    assert set_status(seeded, CARD_0001, "locked").status_code == 422
    assert set_status(seeded, CARD_0001, "locked", "   ").status_code == 422
    assert set_status(seeded, CARD_0001, "locked", "Unpaid notice").status_code == 200
    assert set_status(seeded, CARD_0001, "active").status_code == 422


def test_status_change_shows_in_history_and_audit_log(
    seeded: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO, logger="deeco.audit"):
        locked = set_status(seeded, CARD_0001, "locked", "Unpaid notice").json()
        unlocked = set_status(seeded, CARD_0001, "active", "Notice paid").json()
    assert locked["status"] == "locked"
    assert unlocked["status"] == "active"
    last = unlocked["history"][-2:]
    assert [(h["action"], h["reason"], h["actor"]) for h in last] == [
        ("lock", "Unpaid notice", "staff"),
        ("unlock", "Notice paid", "staff"),
    ]
    assert last[0]["plate"] == "51A-123.45"
    assert last[0]["company_name"] == "Công ty TNHH Acme"
    audit = [r.getMessage() for r in caplog.records if r.name == "deeco.audit"]
    assert any("actor=staff action=lock entity=card" in m and "reason" in m for m in audit)
    assert any("action=unlock entity=card" in m for m in audit)


def test_unlock_refused_when_the_registration_ended(seeded: TestClient) -> None:
    response = set_status(seeded, CARD_0003, "active", "Customer is back")
    assert response.status_code == 422
    assert "đã kết thúc" in response.json()["detail"]


def test_return_to_stock_and_retire_are_separate_actions(seeded: TestClient) -> None:
    returned = set_status(seeded, CARD_0003, "in_stock").json()
    assert (returned["status"], returned["plate"], returned["allocation_id"]) == (
        "in_stock",
        None,
        None,
    )
    assert returned["issued_on"] is None
    # History keeps who held it.
    assert returned["history"][-1]["action"] == "return_to_stock"
    assert returned["history"][-1]["plate"] is not None

    lost_retired = set_status(seeded, CARD_0005, "retired", "Never found").json()
    assert lost_retired["status"] == "retired"
    assert set_status(seeded, CARD_0005, "in_stock").status_code == 422


def test_damaged_card(seeded: TestClient) -> None:
    damaged = set_status(seeded, CARD_0001, "damaged", "Cracked").json()
    assert damaged["status"] == "damaged"
    assert damaged["plate"] == "51A-123.45"  # still linked to its last vehicle
    assert set_status(seeded, CARD_0001, "retired").json()["status"] == "retired"


def test_unknown_card(seeded: TestClient) -> None:
    missing = sid("card:none")
    assert get(seeded, f"cards/{missing}").status_code == 404
    assert set_status(seeded, missing, "retired").status_code == 404


def test_other_tenant_sees_none_of_the_cards(seeded: TestClient) -> None:
    other = {"X-Tenant-Id": str(parking_seed.OTHER_TENANT_ID)}
    assert seeded.get(f"{API}/cards/{CARD_0001}", headers=other).status_code == 404


# Hooks into US-07 (approve: take a card) and US-12 (end: lock it)

EM_CAR = sid("vehicle:car-em")
C1_05 = sid("space:C1-05")


def allocate(client: TestClient, **overrides):
    # Starts today, so it confirms the 1-day card notice (DC-48).
    body = {
        "vehicle_id": EM_CAR,
        "space_id": C1_05,
        "start_date": str(TODAY),
        "confirm_short_notice": True,
    } | overrides
    return post(client, "allocations", body)


def test_approve_with_a_picked_card(seeded: TestClient) -> None:
    row = allocate(seeded, card_id=CARD_0011).json()
    assert (row["card_code"], row["card_status"]) == ("0011", "active")
    history = get(seeded, f"cards/{CARD_0011}").json()["history"]
    assert history[-1]["action"] == "issue"
    assert history[-1]["allocation_id"] == row["allocation_id"]
    assert history[-1]["plate"] == row["plate"]


def test_approve_with_a_card_not_in_stock_is_refused(seeded: TestClient) -> None:
    response = allocate(seeded, card_id=CARD_0001)
    assert response.status_code == 409
    assert "không còn trong kho" in response.json()["detail"]
    # Nothing was saved.
    assert allocate(seeded).status_code == 201


def test_ending_a_registration_locks_its_card(seeded: TestClient) -> None:
    row = allocate(seeded, start_date=str(TODAY - timedelta(days=10))).json()
    card_id = sid(f"card:{row['card_code']}")
    ended = post(
        seeded,
        f"allocations/{row['allocation_id']}/end",
        {"end_date": str(TODAY - timedelta(days=1))},
    )
    assert ended.json()["card_status"] == "locked"
    last = get(seeded, f"cards/{card_id}").json()["history"][-1]
    assert (last["action"], last["from_status"], last["to_status"], last["reason"]) == (
        "lock",
        "active",
        "locked",
        "Registration ended",
    )


def test_voiding_returns_the_card_with_history(seeded: TestClient) -> None:
    row = allocate(seeded).json()
    card_id = sid(f"card:{row['card_code']}")
    post(seeded, f"allocations/{row['allocation_id']}/void", {"reason": "Wrong space"})
    card = get(seeded, f"cards/{card_id}").json()
    assert card["status"] == "in_stock"
    assert [h["action"] for h in card["history"]][-2:] == ["issue", "return_to_stock"]


# PostgreSQL: taking a card is atomic


def _free_allocations(session: Session) -> list[Allocation]:
    """Two seed allocations without a card: the future C1-003 one and the voided C1-005 one."""
    ids = [
        parking_seed.seed_id(BEBEE, "allocation:c1-03-future"),
        parking_seed.seed_id(BEBEE, "allocation:c1-05-voided"),
    ]
    return [session.get(Allocation, i) for i in ids]


def test_two_approvals_at_once_take_different_cards(pg_engine: Engine) -> None:
    with Session(pg_engine) as setup:
        parking_seed.seed(setup)
    with Session(pg_engine) as first, Session(pg_engine) as second:
        set_tenant(first, BEBEE)
        set_tenant(second, BEBEE)
        a, _ = _free_allocations(first)
        _, b = _free_allocations(second)
        # Both transactions are open at the same time; the first holds its card's row lock.
        card_a = take_card_from_stock(first, BEBEE, a, "staff")
        card_b = take_card_from_stock(second, BEBEE, b, "staff")
        assert card_a.code != card_b.code
        first.commit()
        second.commit()
    with Session(pg_engine) as check:
        set_tenant(check, BEBEE)
        stock = check.scalars(
            select(Card.code).where(Card.tenant_id == BEBEE, Card.status == "in_stock")
        ).all()
        assert sorted(stock) == ["0011", "0012"]


def test_a_picked_card_cannot_be_taken_twice(pg_engine: Engine) -> None:
    with Session(pg_engine) as setup:
        parking_seed.seed(setup)
    picked = parking_seed.seed_id(BEBEE, "card:0010")
    with Session(pg_engine) as first:
        set_tenant(first, BEBEE)
        a, _ = _free_allocations(first)
        take_card_from_stock(first, BEBEE, a, "staff", card_id=picked)
        first.commit()
    with Session(pg_engine) as second:
        set_tenant(second, BEBEE)
        _, b = _free_allocations(second)
        with pytest.raises(ConflictError):
            take_card_from_stock(second, BEBEE, b, "staff", card_id=picked)
