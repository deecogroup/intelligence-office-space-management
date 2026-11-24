"""US-23 replace a lost or damaged card (#65): fee, warranty, swap, fee line, draft."""

from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from deeco.core.tenancy import set_tenant
from deeco.modules.parking import seed as parking_seed
from deeco.modules.parking import service
from deeco.modules.parking.models import Card, CardReplacement

BEBEE = parking_seed.BEBEE_TENANT_ID
HEADERS = {"X-Tenant-Id": str(BEBEE)}
API = "/api/v1/parking"
# A fixed "today": card 0006 (issued 15 Sep 2026) is in warranty until 15 Mar 2027, card
# 0004 (issued 1 May 2026) left it on 1 Nov 2026.
TODAY = date(2026, 12, 15)


def sid(key: str) -> str:
    return str(parking_seed.seed_id(BEBEE, key))


# Seed: 0004 active (Acme scooter, issued 1 May 2026), 0006 active (Lotus scooter, issued
# 15 Sep 2026), 0003 locked (registration ended), 0005 lost (vehicle already has 0006),
# 0009-0012 in stock.
CARD_0003 = sid("card:0003")
CARD_0004 = sid("card:0004")
CARD_0005 = sid("card:0005")
CARD_0006 = sid("card:0006")
CARD_0009 = sid("card:0009")
CARD_0011 = sid("card:0011")


@pytest.fixture
def seeded(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setattr(service, "tenant_today", lambda: TODAY)
    with Session(client.app.state.engine) as session:
        parking_seed.seed(session)
    return client


def preview(client: TestClient, card_id: str, reason: str):
    return client.get(
        f"{API}/cards/{card_id}/replacement", params={"reason": reason}, headers=HEADERS
    )


def replace(client: TestClient, card_id: str, reason: str, **extra):
    return client.post(
        f"{API}/cards/{card_id}/replace", json={"reason": reason} | extra, headers=HEADERS
    )


def card(client: TestClient, card_id: str) -> dict:
    return client.get(f"{API}/cards/{card_id}", headers=HEADERS).json()


def fee_lines(client: TestClient, month: date = TODAY):
    with Session(client.app.state.engine) as session:
        set_tenant(session, BEBEE)
        return service.list_card_fee_lines(session, BEBEE, month)


def replacement_count(client: TestClient) -> int:
    with Session(client.app.state.engine) as session:
        set_tenant(session, BEBEE)
        return session.scalar(select(func.count()).select_from(CardReplacement))


# Fee rules (pure functions)


@pytest.mark.parametrize(
    ("reason", "warranty_ends_on", "on_date", "total", "under_warranty"),
    [
        ("chip_fault", date(2027, 3, 15), date(2026, 12, 15), 0, True),
        ("chip_fault", date(2027, 3, 15), date(2027, 3, 15), 0, True),  # last day still free
        ("chip_fault", date(2027, 3, 15), date(2027, 3, 16), 132_000, False),
        ("chip_fault", None, date(2026, 12, 15), 132_000, False),
        ("lost", date(2027, 3, 15), date(2026, 12, 15), 132_000, False),
        ("damaged", date(2027, 3, 15), date(2026, 12, 15), 132_000, False),
    ],
)
def test_replacement_fee(reason, warranty_ends_on, on_date, total, under_warranty) -> None:
    fee = service.replacement_fee(reason, warranty_ends_on, on_date)
    assert (fee.total_amount, fee.under_warranty) == (total, under_warranty)
    assert fee.fee_amount == (0 if under_warranty else 120_000)
    assert fee.total_amount == fee.fee_amount + fee.vat_amount
    assert fee.billing_month == on_date.replace(day=1)


def test_vat_is_whole_vnd_rounded_half_up() -> None:
    assert service.vat_on(120_000, 10) == 12_000
    assert service.vat_on(5, 10) == 1
    assert service.vat_on(4, 10) == 0


# Scenarios from the ticket


def test_lost_card_adds_a_fee_line_to_this_months_notice(seeded: TestClient) -> None:
    response = replace(seeded, CARD_0004, "lost", note="Lost in the lift")
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["already_saved"] is False
    assert result["fee"] == {
        "under_warranty": False,
        "fee_amount": 120_000,
        "vat_rate_percent": 10,
        "vat_amount": 12_000,
        "total_amount": 132_000,
        "billing_month": "2026-12-01",
    }
    (line,) = fee_lines(seeded)
    assert (line.old_card_code, line.new_card_code, line.reason, line.total_amount) == (
        "0004",
        "0009",
        "lost",
        132_000,
    )
    assert str(line.company_id) == sid("company:acme")
    assert fee_lines(seeded, date(2027, 1, 1)) == []


def test_old_card_is_locked_and_new_card_is_active_on_the_same_vehicle(
    seeded: TestClient,
) -> None:
    before = card(seeded, CARD_0004)
    result = replace(seeded, CARD_0004, "lost").json()

    old, new = result["old_card"], result["new_card"]
    assert (old["code"], old["status"]) == ("0004", "lost")
    assert (new["code"], new["status"]) == ("0009", "active")
    assert new["vehicle_id"] == before["vehicle_id"]
    assert new["allocation_id"] == before["allocation_id"]
    assert (new["issued_on"], new["warranty_ends_on"]) == ("2026-12-15", "2027-06-15")

    last_old = card(seeded, CARD_0004)["history"][-1]
    assert (last_old["action"], last_old["from_status"], last_old["to_status"]) == (
        "replace",
        "active",
        "lost",
    )
    assert last_old["reason"] == "Replaced by card 0009 (lost)"
    last_new = card(seeded, CARD_0009)["history"][-1]
    assert (last_new["action"], last_new["reason"]) == ("issue", "Replaces card 0004 (lost)")
    assert last_new["plate"] == before["plate"]


def test_chip_fault_within_warranty_is_free_with_no_fee_line(seeded: TestClient) -> None:
    result = replace(seeded, CARD_0006, "chip_fault").json()
    assert result["fee"]["under_warranty"] is True
    assert result["fee"]["total_amount"] == 0
    assert result["old_card"]["status"] == "damaged"
    assert fee_lines(seeded) == []
    vi, en = result["drafts"]
    assert "Không thu phí" in vi["body"]
    assert "no fee" in en["body"]


def test_chip_fault_after_warranty_is_charged(seeded: TestClient) -> None:
    result = replace(seeded, CARD_0004, "chip_fault").json()
    assert result["fee"]["under_warranty"] is False
    assert result["fee"]["total_amount"] == 132_000
    assert result["old_card"]["status"] == "damaged"
    assert len(fee_lines(seeded)) == 1


def test_physically_damaged_card_is_charged(seeded: TestClient) -> None:
    result = replace(seeded, CARD_0006, "damaged").json()
    assert result["old_card"]["status"] == "damaged"
    assert result["fee"]["total_amount"] == 132_000


def test_submitting_twice_makes_one_new_card_and_one_fee_line(seeded: TestClient) -> None:
    first = replace(seeded, CARD_0004, "lost").json()
    second = replace(seeded, CARD_0004, "lost")
    assert second.status_code == 200
    assert second.json()["already_saved"] is True
    assert second.json()["id"] == first["id"]
    assert second.json()["new_card"]["code"] == first["new_card"]["code"]
    assert replacement_count(seeded) == 1
    assert len(fee_lines(seeded)) == 1
    stock = seeded.get(f"{API}/cards/stock", headers=HEADERS).json()
    assert stock["in_stock"] == 3


def test_no_card_in_stock_changes_nothing(seeded: TestClient) -> None:
    for code in ("0009", "0010", "0011", "0012"):
        retired = seeded.post(
            f"{API}/cards/{sid(f'card:{code}')}/status",
            json={"status": "retired"},
            headers=HEADERS,
        )
        assert retired.status_code == 200
    assert "Hết thẻ trong kho" in preview(seeded, CARD_0004, "lost").json()["blocked_reason"]

    response = replace(seeded, CARD_0004, "lost")
    assert response.status_code == 422
    assert "Hết thẻ trong kho" in response.json()["detail"]
    assert card(seeded, CARD_0004)["status"] == "active"
    assert card(seeded, CARD_0004)["history"][-1]["action"] == "issue"
    assert replacement_count(seeded) == 0


def test_staff_can_pick_the_new_card(seeded: TestClient) -> None:
    result = replace(seeded, CARD_0004, "lost", new_card_id=CARD_0011).json()
    assert result["new_card"]["code"] == "0011"


def test_picked_card_not_in_stock_is_refused(seeded: TestClient) -> None:
    response = replace(seeded, CARD_0004, "lost", new_card_id=CARD_0006)
    assert response.status_code == 409
    assert card(seeded, CARD_0004)["status"] == "active"
    assert replacement_count(seeded) == 0


def test_card_of_an_ended_registration_is_refused(seeded: TestClient) -> None:
    response = replace(seeded, CARD_0003, "lost")
    assert response.status_code == 422
    assert "đã kết thúc" in response.json()["detail"]
    assert preview(seeded, CARD_0003, "lost").json()["blocked_reason"]


def test_lost_card_of_a_vehicle_that_already_has_a_new_one_is_refused(
    seeded: TestClient,
) -> None:
    response = replace(seeded, CARD_0005, "lost")
    assert response.status_code == 422
    assert "0006" in response.json()["detail"]


def test_card_in_stock_cannot_be_replaced(seeded: TestClient) -> None:
    assert replace(seeded, CARD_0009, "lost").status_code == 422


def test_card_already_reported_lost_can_be_replaced(seeded: TestClient) -> None:
    lost = seeded.post(f"{API}/cards/{CARD_0004}/status", json={"status": "lost"}, headers=HEADERS)
    assert lost.status_code == 200
    assert replace(seeded, CARD_0004, "damaged").status_code == 422  # reason must match
    result = replace(seeded, CARD_0004, "lost").json()
    assert (result["old_card"]["status"], result["new_card"]["status"]) == ("lost", "active")
    last = card(seeded, CARD_0004)["history"][-1]
    assert (last["action"], last["from_status"], last["to_status"]) == ("replace", "lost", "lost")


def test_second_replacement_in_a_short_period_is_flagged(seeded: TestClient) -> None:
    first = replace(seeded, CARD_0004, "lost").json()
    assert first["recent_replacements"] == []
    new_card = sid(f"card:{first['new_card']['code']}")

    shown = preview(seeded, new_card, "damaged").json()
    assert [r["old_card_code"] for r in shown["recent_replacements"]] == ["0004"]
    assert shown["repeat_window_days"] == service.REPEAT_REPLACEMENT_DAYS

    second = replace(seeded, new_card, "damaged").json()
    assert [r["id"] for r in second["recent_replacements"]] == [first["id"]]


def test_preview_shows_fee_and_stock_without_saving(seeded: TestClient) -> None:
    shown = preview(seeded, CARD_0006, "chip_fault").json()
    assert shown["fee"]["total_amount"] == 0
    assert shown["card"]["warranty_ends_on"] == "2027-03-15"
    assert shown["in_stock"] == 4
    assert shown["suggested_card"]["code"] == "0009"
    assert [c["code"] for c in shown["stock_cards"]] == ["0009", "0010", "0011", "0012"]
    assert shown["blocked_reason"] is None
    assert preview(seeded, CARD_0006, "lost").json()["fee"]["total_amount"] == 132_000
    assert card(seeded, CARD_0006)["status"] == "active"
    assert replacement_count(seeded) == 0


def test_confirmation_drafts_in_both_languages(seeded: TestClient) -> None:
    result = replace(seeded, CARD_0004, "lost").json()
    vi, en = result["drafts"]  # Acme has no language set: Vietnamese first
    assert (vi["language"], en["language"]) == ("vi", "en")
    plate = result["new_card"]["plate"]
    assert vi["subject"] == f"Thẻ xe mới 0009 cho xe {plate}"
    assert "120.000 VND + VAT 10% 12.000 VND = 132.000 VND" in vi["body"]
    assert "tháng 12/2026 của Công ty TNHH Acme" in vi["body"]
    assert "15/12/2026" in vi["body"]
    assert "120,000 VND + VAT 10% 12,000 VND = 132,000 VND" in en["body"]
    assert "December 2026 payment notice for Công ty TNHH Acme" in en["body"]
    assert "Thẻ cũ 0004 đã bị khóa" in vi["body"]


def test_replacement_is_audited(seeded: TestClient, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level("INFO", logger="deeco.audit"):
        replace(seeded, CARD_0004, "lost")
    assert any("action=replace entity=card" in r.getMessage() for r in caplog.records)


def test_unknown_card_and_other_tenant(seeded: TestClient) -> None:
    assert replace(seeded, sid("card:none"), "lost").status_code == 404
    assert preview(seeded, sid("card:none"), "lost").status_code == 404
    other = {"X-Tenant-Id": str(parking_seed.OTHER_TENANT_ID)}
    response = seeded.post(
        f"{API}/cards/{CARD_0004}/replace", json={"reason": "lost"}, headers=other
    )
    assert response.status_code == 404


def test_unknown_reason_is_rejected(seeded: TestClient) -> None:
    assert replace(seeded, CARD_0004, "stolen").status_code == 422
    assert card(seeded, CARD_0004)["status"] == "active"


def test_two_cards_never_issued_to_one_vehicle(seeded: TestClient) -> None:
    replace(seeded, CARD_0004, "lost")
    with Session(seeded.app.state.engine) as session:
        set_tenant(session, BEBEE)
        mine = Card.tenant_id == BEBEE
        vehicle = session.scalar(select(Card.vehicle_id).where(mine, Card.code == "0004"))
        active = session.scalars(
            select(Card.code).where(mine, Card.vehicle_id == vehicle, Card.status == "active")
        ).all()
    assert active == ["0009"]


def test_two_submits_at_the_same_moment_save_one_replacement(
    pg_engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from deeco.modules.parking.schemas import CardReplace

    monkeypatch.setattr(service, "tenant_today", lambda: TODAY)
    with Session(pg_engine) as setup:
        parking_seed.seed(setup)
    barrier = Barrier(2)

    def submit():
        with Session(pg_engine) as session:
            set_tenant(session, BEBEE)
            barrier.wait()
            done = service.replace_card(
                session,
                BEBEE,
                parking_seed.seed_id(BEBEE, "card:0004"),
                CardReplace(reason="lost"),
                "staff",
            )
            return done.id, done.new_card.code, done.already_saved

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda _: submit(), range(2)))
    assert results[0][:2] == results[1][:2]
    assert sorted(r[2] for r in results) == [False, True]
    with Session(pg_engine) as check:
        set_tenant(check, BEBEE)
        count = check.scalar(
            select(func.count())
            .select_from(CardReplacement)
            .where(CardReplacement.tenant_id == BEBEE)
        )
        stock = check.scalars(
            select(Card.code).where(Card.tenant_id == BEBEE, Card.status == "in_stock")
        ).all()
    assert count == 1
    assert sorted(stock) == ["0010", "0011", "0012"]
