"""DC-78: office rent and service charge on the monthly payment notice.

Rooms and leases are made through the Office spaces API; notices for December 2026 (31 days)
are generated with no parking at all. They run on SQLite and, with TEST_DATABASE_URL, on
PostgreSQL.
"""

import uuid
from datetime import date
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from deeco.core.tenancy import set_tenant
from deeco.modules.billing import service as billing
from deeco.modules.billing.models import NoticeLine
from deeco.modules.offices import rules
from deeco.modules.offices.schemas import RentLine

TENANT = uuid.UUID("b7ac05db-664e-5fad-af7b-6e3812e93557")
HEADERS = {"X-Tenant-Id": str(TENANT)}
OFFICES = "/api/v1/offices"
BILLING = "/api/v1/billing"
DECEMBER = {"period_year": 2026, "period_month": 12}


def ok(response) -> dict | list:
    assert response.status_code in (200, 201), response.text
    return response.json()


@pytest.fixture
def setup(client: TestClient) -> dict:
    """A private office 3.02 (25 m², 15,000,000 + 85,000 per m²) and a cowork room 3.05
    (2,500,000 a seat), and two companies."""
    floor = ok(client.post(f"{OFFICES}/floors", json={"name": "Floor 3"}, headers=HEADERS))
    room = {"max_seats": 6, "area_m2": "25.00", "monthly_fee": 15_000_000}
    office = ok(
        client.post(
            f"{OFFICES}/floors/{floor['id']}/rooms",
            json={**room, "name": "3.02", "kind": "private_office", "service_fee_per_m2": 85_000},
            headers=HEADERS,
        )
    )
    cowork = ok(
        client.post(
            f"{OFFICES}/floors/{floor['id']}/rooms",
            json={
                **room,
                "name": "3.05",
                "kind": "cowork",
                "max_seats": 20,
                "monthly_fee": 2_500_000,
            },
            headers=HEADERS,
        )
    )
    companies = {
        name: ok(client.post("/api/v1/directory/companies", json={"name": name}, headers=HEADERS))
        for name in ("Acme", "Lotus")
    }
    return {"office": office, "cowork": cowork, **companies}


def lease(client: TestClient, room: dict, company: dict, start: str, **extra) -> dict:
    body = {"company_id": company["id"], "start_date": start, **extra}
    return ok(client.post(f"{OFFICES}/rooms/{room['id']}/leases", json=body, headers=HEADERS))


def generate(client: TestClient) -> dict[str, dict]:
    """December's notices with their lines, by company name."""
    made = ok(client.post(f"{BILLING}/notices/generate", json=DECEMBER, headers=HEADERS))
    details = [ok(client.get(f"{BILLING}/notices/{n['id']}", headers=HEADERS)) for n in made]
    return {d["company_name"]: d for d in details}


def lines(notice: dict) -> list[tuple]:
    return sorted(
        (
            line["line_type"],
            line["description"],
            int(Decimal(line["amount"])),
            int(Decimal(line["vat_amount"])),
            int(Decimal(line["total"])),
        )
        for line in notice["lines"]
    )


def test_a_full_month_lease_bills_rent_and_service_with_vat(
    client: TestClient, setup: dict
) -> None:
    lease(client, setup["office"], setup["Acme"], "2026-11-01")
    notices = generate(client)
    # Acme has no parking at all, and still gets a notice.
    assert list(notices) == ["Acme"]
    assert lines(notices["Acme"]) == [
        (
            "office_rent",
            "Office rent: Room 3.02 (1–31 Dec 2026) / "
            "Tiền thuê văn phòng: Phòng 3.02 (01/12/2026 – 31/12/2026)",
            15_000_000,
            1_500_000,
            16_500_000,
        ),
        (
            "office_service",
            "Service charge: Room 3.02, 25 m² (1–31 Dec 2026) / "
            "Phí quản lý: Phòng 3.02, 25 m² (01/12/2026 – 31/12/2026)",
            2_125_000,
            212_500,
            2_337_500,
        ),
    ]
    assert notices["Acme"]["status"] == "draft"


def test_a_part_month_is_charged_by_day(client: TestClient, setup: dict) -> None:
    # Cowork from 15 Dec: 17 of 31 days of 4 × 2,500,000.
    lease(client, setup["cowork"], setup["Lotus"], "2026-12-15", seats=4)
    # A private office whose last day is 10 Dec: 10 of 31 days, no service charge set.
    lease(client, setup["cowork"], setup["Acme"], "2026-11-01", seats=2, end_date="2026-12-10")
    notices = generate(client)
    assert lines(notices["Lotus"]) == [
        (
            "office_rent",
            "Cowork: Room 3.05, 4 seats (15–31 Dec 2026 · 17 of 31 days) / "
            "Chỗ ngồi chung: Phòng 3.05, 4 chỗ (15/12/2026 – 31/12/2026 · 17/31 ngày)",
            5_483_871,  # 10,000,000 × 17 ÷ 31 = 5,483,870.97, half up
            548_387,
            6_032_258,
        )
    ]
    [acme] = lines(notices["Acme"])
    assert acme[2:] == (1_612_903, 161_290, 1_774_193)  # 5,000,000 × 10 ÷ 31


def test_voided_leases_and_leases_outside_the_month_are_not_billed(
    client: TestClient, setup: dict
) -> None:
    later = lease(client, setup["office"], setup["Acme"], "2027-01-01")
    lease(client, setup["cowork"], setup["Lotus"], "2026-10-01", seats=1, end_date="2026-11-30")
    ok(
        client.post(
            f"{OFFICES}/leases/{later['id']}/void", json={"reason": "Typo"}, headers=HEADERS
        )
    )
    assert ok(client.post(f"{BILLING}/notices/generate", json=DECEMBER, headers=HEADERS)) == []


def test_a_draft_follows_a_changed_lease(client: TestClient, setup: dict) -> None:
    made = lease(client, setup["office"], setup["Acme"], "2026-11-01")
    generate(client)
    ok(
        client.patch(
            f"{OFFICES}/leases/{made['id']}", json={"end_date": "2026-12-15"}, headers=HEADERS
        )
    )
    again = ok(client.post(f"{BILLING}/notices/generate", json=DECEMBER, headers=HEADERS))
    assert len(again) == 1  # the draft changed
    detail = ok(client.get(f"{BILLING}/notices/{again[0]['id']}", headers=HEADERS))
    assert {line["line_type"]: int(Decimal(line["amount"])) for line in detail["lines"]} == {
        "office_rent": 7_258_065,  # 15,000,000 × 15 ÷ 31
        "office_service": 1_028_226,  # 2,125,000 × 15 ÷ 31
    }


def test_the_recheck_works_office_lines_out_again(client: TestClient, setup: dict) -> None:
    lease(client, setup["office"], setup["Acme"], "2026-12-15")
    notice = generate(client)["Acme"]
    recheck = ok(client.get(f"{BILLING}/notices/{notice['id']}/recheck", headers=HEADERS))
    # No rate cards exist; a notice with only office lines still rechecks.
    assert recheck["outcome"] == "correct"
    assert len(recheck["lines"]) == 2

    # A wrong stored amount is found, and the correction takes the amount worked out again.
    with Session(client.app.state.engine) as session:
        set_tenant(session, TENANT)
        session.execute(
            update(NoticeLine)
            .where(
                NoticeLine.notice_id == uuid.UUID(notice["id"]),
                NoticeLine.line_type == "office_rent",
            )
            .values(amount=9_999_999, vat_amount=999_999, total=10_999_998)
        )
        session.commit()
    recheck = ok(client.get(f"{BILLING}/notices/{notice['id']}/recheck", headers=HEADERS))
    assert recheck["outcome"] == "mismatch"
    [wrong] = recheck["differing_lines"]
    assert int(Decimal(wrong["computed_amount"])) == 8_225_806  # 15,000,000 × 17 ÷ 31
    # Only an approved or sent notice is corrected (US-14).
    ok(client.post(f"{BILLING}/notices/{notice['id']}/approve", json={}, headers=HEADERS))
    correction = ok(client.post(f"{BILLING}/notices/{notice['id']}/corrections", headers=HEADERS))
    with Session(client.app.state.engine) as session:
        set_tenant(session, TENANT)
        copied = session.scalars(
            select(NoticeLine).where(
                NoticeLine.notice_id == uuid.UUID(correction["correction"]["id"])
            )
        ).all()
    assert {(x.line_type, int(x.amount)) for x in copied} == {
        ("office_rent", 8_225_806),
        ("office_service", 1_165_323),
    }
    assert all(x.source_id is not None for x in copied)


def test_a_recheck_without_the_office_inputs_cannot_tell(client: TestClient, setup: dict) -> None:
    lease(client, setup["office"], setup["Acme"], "2026-11-01")
    notice = generate(client)["Acme"]
    with Session(client.app.state.engine) as session:
        set_tenant(session, TENANT)
        row = billing._get_notice(session, TENANT, uuid.UUID(notice["id"]))
        row.input_snapshot = {"rates": {}}
        session.commit()
    recheck = ok(client.get(f"{BILLING}/notices/{notice['id']}/recheck", headers=HEADERS))
    assert recheck["outcome"] == "cannot_tell"


def test_the_invoice_pdf_carries_the_office_lines(client: TestClient, setup: dict) -> None:
    lease(client, setup["office"], setup["Acme"], "2026-11-01")
    notice = generate(client)["Acme"]
    with Session(client.app.state.engine) as session:
        set_tenant(session, TENANT)
        pdf = billing.build_notice_invoice_pdf(session, TENANT, uuid.UUID(notice["id"]))
    assert pdf[:4] == b"%PDF"


def test_invoice_lines_use_the_vietnamese_text_and_add_up() -> None:
    class Stored:
        def __init__(self, description, amount, vat):
            self.description, self.amount, self.vat_amount = description, amount, vat
            self.total, self.vat_rate = amount + vat, Decimal("0.10")
            self.line_type, self.vehicle_type, self.billing_unit = "office_rent", None, None

    office = [
        Stored(
            "Office rent: Room 3.02 (…) / Tiền thuê văn phòng: Phòng 3.02 (…)",
            15_000_000,
            1_500_000,
        ),
        Stored("Service charge: Room 3.02 / Phí quản lý: Phòng 3.02", 2_125_000, 212_500),
    ]
    invoice, totals = billing._build_invoice_lines_from_notice(office, 2026, 12)
    assert [line[0] for line in invoice] == [
        "Tiền thuê văn phòng: Phòng 3.02 (…)",
        "Phí quản lý: Phòng 3.02",
    ]
    assert invoice[0][1:] == (1, 15_000_000, 10, 15_000_000, 1_500_000, 16_500_000)
    assert (totals["subtotal"], totals["vat10"], totals["total"]) == (
        17_125_000,
        1_712_500,
        18_837_500,
    )


def test_invoice_from_stored_lines_shows_office_lines_in_vietnamese() -> None:
    """The invoice is built from the notice's stored lines: office rent and service lines come
    after the card fees, in Vietnamese, and each line's own VAT rate splits the 8% and 10% rows."""

    class Stored:
        def __init__(self, line_type, description, amount, vat_rate, vehicle_type=None):
            self.line_type, self.description = line_type, description
            self.amount, self.vat_rate = amount, Decimal(vat_rate)
            self.vat_amount = int(amount * Decimal(vat_rate))
            self.total = amount + self.vat_amount
            self.vehicle_type, self.billing_unit = vehicle_type, None

    stored = [
        Stored(
            "office_rent",
            "Office rent: Room 3.02 (…) / Tiền thuê văn phòng: Phòng 3.02 (…)",
            15_000_000,
            "0.10",
        ),
        Stored("card_fee", "Phí cấp lại thẻ xe", 100_000, "0.08"),
        Stored(
            "office_service",
            "Service charge: Room 3.02 / Phí quản lý: Phòng 3.02",
            2_125_000,
            "0.10",
        ),
    ]
    invoice, totals = billing._build_invoice_lines_from_notice(stored, 2026, 12)
    assert [line[0] for line in invoice] == [
        "Phí cấp lại thẻ xe",
        "Tiền thuê văn phòng: Phòng 3.02 (…)",
        "Phí quản lý: Phòng 3.02",
    ]
    assert invoice[1][1:] == (1, 15_000_000, 10, 15_000_000, 1_500_000, 16_500_000)
    assert totals["subtotal"] == 17_225_000
    assert totals["vat8"] == 8_000
    assert totals["vat10"] == 1_712_500
    assert totals["total"] == 17_225_000 + 8_000 + 1_712_500


@pytest.mark.parametrize(
    ("fee", "days", "days_in_month", "expected"),
    [
        (15_000_000, 31, 31, 15_000_000),
        (15_000_000, 15, 31, 7_258_065),
        (10_000_000, 17, 31, 5_483_871),
        (10_000_000, 14, 28, 5_000_000),
        (1, 1, 2, 1),  # 0.5 rounds half up
        (3, 1, 3, 1),
    ],
)
def test_prorate(fee, days, days_in_month, expected) -> None:
    assert rules.prorate(fee, days, days_in_month) == expected


def test_a_part_month_says_its_days_in_both_languages() -> None:
    rent = RentLine(
        lease_id=uuid.uuid4(),
        company_id=uuid.uuid4(),
        room_name="3.02",
        kind="private_office",
        seats=None,
        area_m2=Decimal("25.50"),
        first_day=date(2027, 2, 1),
        last_day=date(2027, 2, 14),
        days=14,
        days_in_month=28,
        monthly_fee=1,
        service_fee=1,
        rent=1,
        service=1,
    )
    assert billing.office_line_description(rent, "office_service") == (
        "Service charge: Room 3.02, 25.5 m² (1–14 Feb 2027 · 14 of 28 days) / "
        "Phí quản lý: Phòng 3.02, 25.5 m² (01/02/2027 – 14/02/2027 · 14/28 ngày)"
    )
