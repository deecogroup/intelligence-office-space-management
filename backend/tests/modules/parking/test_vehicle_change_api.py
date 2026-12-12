"""US-10 change vehicle (#51): staff swap the vehicle inside the same allocation.

Each test is one Given/When/Then of the issue's test scenarios, or one of its rules. They
run on SQLite and, with TEST_DATABASE_URL, on PostgreSQL. The database constraints
(exclusion on the vehicle history, row-level security) are in `test_vehicle_change_db.py`.

Seed (BeBee): Giang (member of Acme) holds S1-01 since 1 May 2026 with scooter 59-B1 234.56
and card 0004; Anh (administrator of Acme) holds C1-01 with a car and card 0001; Khánh
changed vehicle on S1-03 on 1 Nov and kept card 0007; cards 0009-0012 are in stock.
"""

from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from deeco.core.tenancy import set_tenant
from deeco.modules.directory import service as directory
from deeco.modules.directory.schemas import VehicleCreate
from deeco.modules.parking import seed as parking_seed
from deeco.modules.parking.models import Allocation, Card
from deeco.modules.parking.schemas import AllocationCreate
from deeco.modules.parking.service import create_allocation, tenant_today

BEBEE = parking_seed.BEBEE_TENANT_ID
HEADERS = {"X-Tenant-Id": str(BEBEE)}
API = "/api/v1/parking"


def sid(key: str) -> str:
    return str(parking_seed.seed_id(BEBEE, key))


S1_01 = sid("allocation:s1-01")
C1_01 = sid("allocation:c1-01")
S1_03 = sid("allocation:s1-03")
GIANG = sid("member:giang")
OLD_PLATE = "59-B1 234.56"


@pytest.fixture
def seeded(client: TestClient) -> TestClient:
    with Session(client.app.state.engine) as session:
        parking_seed.seed(session)
    return client


def add_vehicle(
    client: TestClient,
    member: str = GIANG,
    plate: str = "59-K1 777.88",
    vehicle_type: str = "scooter",
    brand_model: str | None = "Honda Lead",
    *,
    confirmed: bool = False,
) -> str:
    """A new vehicle in Directory, as staff create it before approving."""
    with Session(client.app.state.engine) as session:
        set_tenant(session, BEBEE)
        vehicle = directory.create_vehicle(
            session,
            BEBEE,
            VehicleCreate(
                member_id=member,
                plate=plate,
                vehicle_type=vehicle_type,
                brand_model=brand_model,
                plate_confirmed=confirmed,
            ),
            "staff",
        )
    return str(vehicle.id)


def change(client: TestClient, allocation: str, vehicle: str, **body):
    payload = {"new_vehicle_id": vehicle, "effective_date": tenant_today().isoformat(), **body}
    return client.post(
        f"{API}/allocations/{allocation}/vehicle-change", json=payload, headers=HEADERS
    )


def preview(client: TestClient, allocation: str, **params):
    params.setdefault("effective_date", tenant_today().isoformat())
    return client.get(
        f"{API}/allocations/{allocation}/vehicle-change", params=params, headers=HEADERS
    )


def get(client: TestClient, path: str, **params):
    return client.get(f"{API}/{path}", params=params, headers=HEADERS)


def mismatched_cards(client: TestClient) -> list[str]:
    """#28 consistency query: an active card whose vehicle is not its allocation's."""
    with Session(client.app.state.engine) as session:
        set_tenant(session, BEBEE)
        return list(
            session.scalars(
                select(Card.code)
                .join(Allocation, Allocation.id == Card.allocation_id)
                .where(Card.status == "active", Card.vehicle_id != Allocation.vehicle_id)
            )
        )


# Scenario 1: a valid plate and date, approved: same allocation, history up to the day before.


def test_same_allocation_continues_with_the_new_vehicle(seeded: TestClient) -> None:
    new = add_vehicle(seeded)
    response = change(seeded, S1_01, new)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["allocation"]["allocation_id"] == S1_01  # not ended and started again
    assert body["allocation"]["vehicle_id"] == new
    assert (body["allocation"]["plate"], body["allocation"]["brand_model"]) == (
        "59-K1 777.88",
        "Honda Lead",
    )
    assert (body["old_vehicle"]["plate"], body["new_vehicle"]["plate"]) == (
        OLD_PLATE,
        "59-K1 777.88",
    )
    assert body["already_saved"] is False
    history = [(h["plate"], h["valid_from"], h["valid_to"]) for h in body["history"]]
    yesterday = (tenant_today() - timedelta(days=1)).isoformat()
    assert history == [
        (OLD_PLATE, "2026-05-01", yesterday),
        ("59-K1 777.88", tenant_today().isoformat(), None),
    ]
    assert get(seeded, f"allocations/{S1_01}/vehicles").json() == body["history"]
    # The list of parked vehicles shows the new one, once, on the same space.
    rows = [r for r in get(seeded, "vehicles").json() if r["space_number"] == "S1-01"]
    assert [(r["allocation_id"], r["plate"]) for r in rows] == [(S1_01, "59-K1 777.88")]


# Scenario 2 is about billing (US-20): see test_vehicle_change_db.py.


# Scenario 3: keep. The card moves to the new plate in the same transaction; search finds
# it by the old or the new plate.


def test_keep_moves_the_card_to_the_new_vehicle(seeded: TestClient) -> None:
    new = add_vehicle(seeded)
    body = change(seeded, S1_01, new, card_action="keep").json()
    assert body["card_action"] == "keep"
    assert (body["kept_card"]["code"], body["kept_card"]["plate"]) == ("0004", "59-K1 777.88")
    assert body["kept_card"]["status"] == "active"
    assert body["locked_card"] is None and body["new_card"] is None
    assert mismatched_cards(seeded) == []
    for plate in (OLD_PLATE, "59k177788", "59B123456"):
        assert [c["code"] for c in get(seeded, "cards", search=plate).json()] == ["0004"]
    card = get(seeded, f"cards/{sid('card:0004')}").json()
    assert card["earlier_plates"] == [OLD_PLATE]
    last = card["history"][-1]
    assert (last["action"], last["from_status"], last["to_status"], last["plate"]) == (
        "move_vehicle",
        "active",
        "active",
        "59-K1 777.88",
    )
    # The stock is untouched.
    assert get(seeded, "cards/summary").json()["counts"]["in_stock"] == 4


def test_keep_is_the_default(seeded: TestClient) -> None:
    body = change(seeded, S1_01, add_vehicle(seeded)).json()
    assert body["card_action"] == "keep"
    assert body["kept_card"]["code"] == "0004"


# Scenario 4: replace. The old card is locked and still shows the old plate; a new card is
# active on the new plate.


def test_replace_locks_the_old_card_and_issues_one_from_stock(seeded: TestClient) -> None:
    new = add_vehicle(seeded)
    body = change(seeded, S1_01, new, card_action="replace").json()
    assert (body["locked_card"]["code"], body["locked_card"]["status"]) == ("0004", "locked")
    assert body["locked_card"]["plate"] == OLD_PLATE
    assert body["locked_card"]["allocation_id"] == S1_01
    assert (body["new_card"]["code"], body["new_card"]["status"]) == ("0009", "active")
    assert body["new_card"]["plate"] == "59-K1 777.88"
    assert body["kept_card"] is None
    assert mismatched_cards(seeded) == []
    # The space shows its current card only, not the locked one.
    rows = [r for r in get(seeded, "vehicles").json() if r["space_number"] == "S1-01"]
    assert [(r["card_code"], r["card_status"]) for r in rows] == [("0009", "active")]
    # The old plate still finds the old card.
    assert "0004" in [c["code"] for c in get(seeded, "cards", search=OLD_PLATE).json()]
    assert [c["code"] for c in get(seeded, "cards", search="59-K1 777.88").json()] == ["0009"]
    counts = get(seeded, "cards/summary").json()["counts"]
    assert (counts["in_stock"], counts["locked"]) == (3, 2)


def test_replace_with_a_card_staff_picked(seeded: TestClient) -> None:
    body = change(
        seeded, S1_01, add_vehicle(seeded), card_action="replace", new_card_id=sid("card:0011")
    ).json()
    assert body["new_card"]["code"] == "0011"


def test_the_old_card_cannot_be_unlocked_after_a_replace(seeded: TestClient) -> None:
    change(seeded, S1_01, add_vehicle(seeded), card_action="replace")
    response = seeded.post(
        f"{API}/cards/{sid('card:0004')}/status",
        json={"status": "active", "reason": "Customer found it"},
        headers=HEADERS,
    )
    assert response.status_code == 422
    assert "xe cũ" in response.json()["detail"]


def test_the_new_card_can_still_be_replaced_when_lost(seeded: TestClient) -> None:
    """US-23 still works with the old locked card on the same allocation."""
    body = change(seeded, S1_01, add_vehicle(seeded), card_action="replace").json()
    response = seeded.post(
        f"{API}/cards/{body['new_card']['id']}/replace", json={"reason": "lost"}, headers=HEADERS
    )
    assert response.status_code == 200, response.text
    assert response.json()["new_card"]["plate"] == "59-K1 777.88"
    assert mismatched_cards(seeded) == []


# Scenario 5: replace with no card in stock: nothing changes and staff are told.


def test_replace_with_no_stock_changes_nothing(seeded: TestClient) -> None:
    for code in ("0009", "0010", "0011", "0012"):
        seeded.post(
            f"{API}/cards/{sid(f'card:{code}')}/status", json={"status": "retired"}, headers=HEADERS
        )
    new = add_vehicle(seeded)
    shown = preview(seeded, S1_01, new_vehicle_id=new, card_action="replace").json()
    assert shown["in_stock"] == 0 and "Hết thẻ" in shown["blocked_reason"]
    response = change(seeded, S1_01, new, card_action="replace")
    assert response.status_code == 422
    assert "Hết thẻ" in response.json()["detail"] and "giữ thẻ" in response.json()["detail"]
    history = get(seeded, f"allocations/{S1_01}/vehicles").json()
    assert [h["plate"] for h in history] == [OLD_PLATE]
    card = get(seeded, f"cards/{sid('card:0004')}").json()
    assert (card["status"], card["plate"]) == ("active", OLD_PLATE)
    # Staff can then keep the card.
    assert change(seeded, S1_01, new, card_action="keep").status_code == 200


# Scenario 6: refused with the reason.


def test_a_vehicle_of_another_type_is_refused(seeded: TestClient) -> None:
    car = add_vehicle(seeded, plate="51K-111.22", vehicle_type="car", brand_model="Kia Morning")
    response = change(seeded, S1_01, car)
    assert response.status_code == 422
    assert "Điều chỉnh chỗ" in response.json()["detail"]


def test_another_type_is_said_before_a_date_problem(seeded: TestClient) -> None:
    """#84 (staging request 49): the car can never go on a scooter space, so that is the
    reason staff see, not the date that is too early or not here yet."""
    car = add_vehicle(seeded, plate="51K-111.22", vehicle_type="car", brand_model="Kia Morning")
    tomorrow = (tenant_today() + timedelta(days=1)).isoformat()
    for when in (tomorrow, "2026-05-01"):
        shown = preview(seeded, S1_01, new_vehicle_id=car, effective_date=when).json()
        assert shown["blocked_code"] == "other_type", when
        response = change(seeded, S1_01, car, effective_date=when, confirm_past_date=True)
        assert response.status_code == 422 and "Điều chỉnh chỗ" in response.json()["detail"]


def test_another_owner_is_said_before_a_date_problem(seeded: TestClient) -> None:
    linh = add_vehicle(seeded, member=sid("member:linh"))
    tomorrow = (tenant_today() + timedelta(days=1)).isoformat()
    shown = preview(seeded, S1_01, new_vehicle_id=linh, effective_date=tomorrow).json()
    assert shown["blocked_code"] == "other_owner"


def test_a_vehicle_of_another_member_is_refused(seeded: TestClient) -> None:
    linh = add_vehicle(seeded, member=sid("member:linh"))
    response = change(seeded, S1_01, linh)
    assert response.status_code == 422
    detail = response.json()["detail"]
    assert "Ngô Thùy Linh" in detail and "chuyển nhượng" in detail


def test_a_vehicle_on_another_active_allocation_is_refused(seeded: TestClient) -> None:
    second = add_vehicle(seeded)
    with Session(seeded.app.state.engine) as session:
        parking_seed.seed_free_spaces(session, BEBEE)
        session.commit()
        set_tenant(session, BEBEE)
        create_allocation(
            session,
            BEBEE,
            AllocationCreate(
                vehicle_id=second,
                space_id=sid("space:S2-01"),
                start_date=tenant_today() + timedelta(days=5),
                issue_card=False,
            ),
            "staff",
        )
    response = change(seeded, S1_01, second)
    assert response.status_code == 409
    assert "S2-01" in response.json()["detail"]


def test_the_current_vehicle_or_an_unknown_one_is_refused(seeded: TestClient) -> None:
    current = change(seeded, S1_01, sid("vehicle:scooter-giang"))
    assert current.status_code == 422 and "đang dùng chỗ này" in current.json()["detail"]
    unknown = change(seeded, S1_01, sid("vehicle:nope"))
    assert unknown.status_code == 404 and "Danh bạ" in unknown.json()["detail"]


def test_a_deactivated_vehicle_is_refused(seeded: TestClient) -> None:
    response = change(seeded, S1_03, sid("vehicle:scooter-khanh-old"))
    assert response.status_code == 422
    assert "ngưng dùng" in response.json()["detail"]


# Scenario 7: a plate in the wrong format is unverified and staff must confirm.


def test_an_unverified_plate_needs_confirmation(seeded: TestClient) -> None:
    odd = add_vehicle(seeded, plate="NG-0123", confirmed=True)
    shown = preview(seeded, S1_01, new_vehicle_id=odd).json()
    assert shown["new_vehicle"]["plate_verified"] is False
    assert [w["code"] for w in shown["warnings"]] == ["unverified_plate"]
    refused = change(seeded, S1_01, odd)
    assert refused.status_code == 422
    assert refused.json()["code"] == "confirmation_required"
    assert change(seeded, S1_01, odd, confirm_unverified_plate=True).status_code == 200


# Scenario 9: an effective date in the past gives staff a warning.


def test_a_past_effective_date_needs_confirmation(seeded: TestClient) -> None:
    new = add_vehicle(seeded)
    past = (tenant_today() - timedelta(days=3)).isoformat()
    shown = preview(seeded, S1_01, new_vehicle_id=new, effective_date=past).json()
    assert shown["blocked_reason"] is None
    assert [w["code"] for w in shown["warnings"]] == ["past_date"]
    refused = change(seeded, S1_01, new, effective_date=past)
    assert refused.status_code == 422
    assert refused.json()["code"] == "confirmation_required"
    assert "đã qua" in refused.json()["detail"]
    body = change(seeded, S1_01, new, effective_date=past, confirm_past_date=True).json()
    assert body["history"][-1]["valid_from"] == past


# Rules: the effective date is required; no future dates in version 1 (DC-51 decision 2).


def test_the_effective_date_is_required(seeded: TestClient) -> None:
    response = seeded.post(
        f"{API}/allocations/{S1_01}/vehicle-change",
        json={"new_vehicle_id": add_vehicle(seeded)},
        headers=HEADERS,
    )
    assert response.status_code == 422


def test_a_future_effective_date_is_refused(seeded: TestClient) -> None:
    new = add_vehicle(seeded)
    tomorrow = (tenant_today() + timedelta(days=1)).isoformat()
    response = change(seeded, S1_01, new, effective_date=tomorrow)
    assert response.status_code == 422
    assert "chưa tới" in response.json()["detail"]
    assert [h["plate"] for h in get(seeded, f"allocations/{S1_01}/vehicles").json()] == [OLD_PLATE]


def test_the_effective_date_must_follow_the_current_vehicle(seeded: TestClient) -> None:
    """The current vehicle keeps at least one day; a wrong vehicle from day one is voided."""
    response = change(
        seeded, S1_01, add_vehicle(seeded), effective_date="2026-05-01", confirm_past_date=True
    )
    assert response.status_code == 422
    assert "01/05/2026" in response.json()["detail"]


def test_an_ended_allocation_cannot_change_vehicle(seeded: TestClient) -> None:
    ended = sid("allocation:c1-03-ended")
    car = add_vehicle(seeded, member=sid("member:chi"), plate="51K-222.33", vehicle_type="car")
    response = change(seeded, ended, car)
    assert response.status_code == 422
    assert "kết thúc" in response.json()["detail"]


# The form submitted twice makes one change.


def test_submitting_twice_returns_the_first_change(seeded: TestClient) -> None:
    new = add_vehicle(seeded)
    first = change(seeded, S1_01, new, card_action="replace").json()
    again = change(seeded, S1_01, new, card_action="replace")
    assert again.status_code == 200
    assert again.json()["already_saved"] is True
    assert again.json()["new_card"]["code"] == first["new_card"]["code"]
    assert len(get(seeded, f"allocations/{S1_01}/vehicles").json()) == 2
    assert get(seeded, "cards/summary").json()["counts"]["in_stock"] == 3


# The old plate is free again from the effective date, never before.


def test_the_old_vehicle_keeps_its_days_on_the_old_space(seeded: TestClient) -> None:
    change(seeded, S1_01, add_vehicle(seeded))
    with Session(seeded.app.state.engine) as session:
        parking_seed.seed_free_spaces(session, BEBEE)
        session.commit()
        set_tenant(session, BEBEE)
        old = sid("vehicle:scooter-giang")
        with pytest.raises(Exception, match="đã có chỗ đậu"):
            create_allocation(
                session,
                BEBEE,
                AllocationCreate(
                    vehicle_id=old,
                    space_id=sid("space:S2-01"),
                    start_date=tenant_today() - timedelta(days=2),
                    confirm_short_notice=True,
                    issue_card=False,
                ),
                "staff",
            )
        session.rollback()
        created = create_allocation(
            session,
            BEBEE,
            AllocationCreate(
                vehicle_id=old,
                space_id=sid("space:S2-01"),
                start_date=tenant_today() + timedelta(days=2),
                issue_card=False,
            ),
            "staff",
        )
    assert created.space_number == "S2-01"


# The history follows the allocation's dates.


def test_ending_after_a_change_closes_the_new_vehicles_period(seeded: TestClient) -> None:
    change(seeded, S1_01, add_vehicle(seeded))
    end = (tenant_today() + timedelta(days=30)).isoformat()
    ended = seeded.post(f"{API}/allocations/{S1_01}/end", json={"end_date": end}, headers=HEADERS)
    assert ended.status_code == 200
    assert get(seeded, f"allocations/{S1_01}/vehicles").json()[-1]["valid_to"] == end
    too_early = seeded.post(
        f"{API}/allocations/{S1_01}/end",
        json={"end_date": (tenant_today() - timedelta(days=1)).isoformat()},
        headers=HEADERS,
    )
    assert too_early.status_code == 422
    assert "đổi từ ngày" in too_early.json()["detail"]


def test_voiding_frees_every_plate_of_the_allocation(seeded: TestClient) -> None:
    # Nobody waits for a scooter, so the voided space is not held for the queue (US-09).
    for key in ("binh-scooter", "mai-scooter"):
        removed = seeded.post(
            f"{API}/waitlist/{sid(f'waitlist:{key}')}/remove",
            json={"reason": "Not needed in this test"},
            headers=HEADERS,
        )
        assert removed.status_code == 200, removed.text
    new = add_vehicle(seeded)
    change(seeded, S1_01, new)
    voided = seeded.post(
        f"{API}/allocations/{S1_01}/void", json={"reason": "Wrong customer"}, headers=HEADERS
    )
    assert voided.status_code == 204
    assert get(seeded, f"allocations/{S1_01}/vehicles").json() == []
    # Both scooters can hold S1-01 again from today.
    with Session(seeded.app.state.engine) as session:
        set_tenant(session, BEBEE)
        again = create_allocation(
            session,
            BEBEE,
            AllocationCreate(
                vehicle_id=sid("vehicle:scooter-giang"),
                space_id=sid("space:S1-01"),
                start_date=tenant_today(),
                confirm_short_notice=True,
                issue_card=False,
            ),
            "staff",
        )
    assert again.allocation_id != S1_01


def test_a_new_allocation_starts_its_history(seeded: TestClient) -> None:
    with Session(seeded.app.state.engine) as session:
        parking_seed.seed_free_spaces(session, BEBEE)
        session.commit()
        set_tenant(session, BEBEE)
        created = create_allocation(
            session,
            BEBEE,
            AllocationCreate(
                vehicle_id=add_vehicle(seeded),
                space_id=sid("space:S2-02"),
                start_date=tenant_today() + timedelta(days=3),
                issue_card=False,
            ),
            "staff",
        )
    history = get(seeded, f"allocations/{created.allocation_id}/vehicles").json()
    assert [(h["plate"], h["valid_from"], h["valid_to"]) for h in history] == [
        ("59-K1 777.88", (tenant_today() + timedelta(days=3)).isoformat(), None)
    ]


def test_seed_history_of_the_kept_card(seeded: TestClient) -> None:
    history = get(seeded, f"allocations/{S1_03}/vehicles").json()
    assert [(h["plate"], h["valid_from"], h["valid_to"]) for h in history] == [
        ("59-D3 111.22", "2026-10-01", "2026-10-31"),
        ("59-D3 456.78", "2026-11-01", None),
    ]
    assert [c["code"] for c in get(seeded, "cards", search="59-D3 111.22").json()] == ["0007"]


# The review screen (preview) saves nothing.


def test_preview_shows_both_vehicles_and_the_card(seeded: TestClient) -> None:
    new = add_vehicle(seeded)
    shown = preview(seeded, S1_01, new_vehicle_id=new, card_action="replace").json()
    assert shown["current_vehicle"]["plate"] == OLD_PLATE
    assert shown["new_vehicle"]["plate"] == "59-K1 777.88"
    assert shown["current_card"]["code"] == "0004"
    assert (shown["in_stock"], shown["suggested_card"]["code"]) == (4, "0009")
    assert shown["blocked_reason"] is None and shown["warnings"] == []
    assert [h["plate"] for h in get(seeded, f"allocations/{S1_01}/vehicles").json()] == [OLD_PLATE]


def test_preview_without_a_new_vehicle_says_to_create_it(seeded: TestClient) -> None:
    shown = preview(seeded, S1_01).json()
    assert shown["new_vehicle"] is None
    assert "Tạo xe" in shown["blocked_reason"]


# Confirmation email (task "Confirmation email"), built in code in both languages.


def test_confirmation_drafts_in_both_languages(seeded: TestClient) -> None:
    body = change(seeded, S1_01, add_vehicle(seeded)).json()
    vi, en = body["drafts"]  # Giang's company has no language: Vietnamese first
    assert (vi["language"], en["language"]) == ("vi", "en")
    day = tenant_today().strftime("%d/%m/%Y")
    assert vi["subject"] == "Xác nhận đổi xe cho chỗ S1-01"
    for text in ("Đặng Hoàng Giang", day, "59-K1 777.88 (Honda Lead)", OLD_PLATE, "0004"):
        assert text in vi["body"]
    assert "không thay đổi" in vi["body"]
    assert en["subject"] == "Vehicle change confirmed for space S1-01"
    assert "59-K1 777.88 (Honda Lead) replaces vehicle 59-B1 234.56" in en["body"]
    assert "does not change" in en["body"]


def test_confirmation_after_replace_names_both_cards(seeded: TestClient) -> None:
    vi, en = change(seeded, S1_01, add_vehicle(seeded), card_action="replace").json()["drafts"]
    assert "Thẻ cũ 0004 đã bị khóa" in vi["body"] and "0009" in vi["body"]
    assert "old card 0004 is locked" in en["body"] and "0009" in en["body"]


# Another tenant sees nothing.


def test_another_tenant_cannot_change_or_read_bebee_allocations(seeded: TestClient) -> None:
    other = {"X-Tenant-Id": str(parking_seed.OTHER_TENANT_ID)}
    response = seeded.get(f"{API}/allocations/{S1_01}/vehicles", headers=other)
    assert response.status_code == 404
    response = seeded.post(
        f"{API}/allocations/{S1_01}/vehicle-change",
        json={
            "new_vehicle_id": sid("vehicle:scooter-giang"),
            "effective_date": tenant_today().isoformat(),
        },
        headers=other,
    )
    assert response.status_code == 404
