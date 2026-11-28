"""Tests for the billing data model and calculate_line service function.

Unit tests (calculate_line) run without a database.
Persistence tests require PostgreSQL via the session fixture in conftest.py.
"""

import uuid
from decimal import Decimal

import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from deeco.core.tenancy import set_tenant
from deeco.modules.billing.models import Notice, NoticeLine, OneOffFee, RateCard
from deeco.modules.billing.service import calculate_line

# A fixed tenant id reused across all persistence tests in this file.
TENANT = uuid.uuid4()


# ---------------------------------------------------------------------------
# Unit tests for calculate_line — no database required
# ---------------------------------------------------------------------------


def test_calculate_line_full_month_scooter() -> None:
    # From BeBee template: 250,000 VND + 10% VAT = 275,000 VND.
    amount, vat_amount, total = calculate_line(Decimal("250000"))
    assert amount == Decimal("250000")
    assert vat_amount == Decimal("25000.00")
    assert total == Decimal("275000.00")


def test_calculate_line_half_month_scooter() -> None:
    # Half-month rate: 125,000 VND + 10% VAT = 137,500 VND.
    amount, vat_amount, total = calculate_line(Decimal("125000"))
    assert amount == Decimal("125000")
    assert vat_amount == Decimal("12500.00")
    assert total == Decimal("137500.00")


def test_calculate_line_custom_vat_rate() -> None:
    # Caller may pass a different VAT rate; the result is still whole VND.
    amount, vat_amount, total = calculate_line(Decimal("100000"), Decimal("0.08"))
    assert vat_amount == Decimal("8000")
    assert total == Decimal("108000")


@pytest.mark.parametrize(
    ("amount", "vat", "total"),
    [
        # 33,335 * 10% = 3,333.5: half a đồng rounds up.
        ("33335", "3334", "36669"),
        # 33,334 * 10% = 3,333.4: rounds down.
        ("33334", "3333", "36667"),
        ("1", "0", "1"),
    ],
)
def test_calculate_line_rounds_vat_to_a_whole_dong_per_line(
    amount: str, vat: str, total: str
) -> None:
    _, vat_amount, line_total = calculate_line(Decimal(amount))
    assert vat_amount == Decimal(vat) and vat_amount == vat_amount.to_integral_value()
    assert line_total == Decimal(total)


# ---------------------------------------------------------------------------
# Persistence tests — require PostgreSQL (pg_engine / session fixture)
# ---------------------------------------------------------------------------


def _make_notice(session: Session, **kw) -> Notice:
    """Create and flush a Notice with sensible defaults."""
    notice = Notice(
        tenant_id=kw.pop("tenant_id", TENANT),
        period_month=kw.pop("period_month", 11),
        period_year=kw.pop("period_year", 2026),
        corrects_notice_id=kw.pop("corrects_notice_id", None),
        input_snapshot=kw.pop("input_snapshot", {}),
        **kw,
    )
    session.add(notice)
    session.flush()
    return notice


def _refused(session: Session, action) -> None:
    """Assert that action raises IntegrityError, then roll back the savepoint."""
    savepoint = session.begin_nested()
    with pytest.raises(IntegrityError):
        action()
        session.flush()
    savepoint.rollback()


def test_rate_card_persists(session: Session) -> None:
    # A rate card is saved and can be retrieved with the correct values.
    set_tenant(session, TENANT)
    rc = RateCard(
        tenant_id=TENANT,
        vehicle_type="scooter",
        billing_unit="full_month",
        amount=Decimal("250000.00"),
    )
    session.add(rc)
    session.commit()
    session.refresh(rc)

    # id is assigned by the database (UUID default).
    assert rc.id is not None
    assert rc.amount == Decimal("250000.00")
    assert rc.vehicle_type == "scooter"


def test_rate_card_unique_per_tenant_vehicle_type_billing_unit(session: Session) -> None:
    # Two rows with the same (tenant, vehicle_type, billing_unit) are rejected.
    set_tenant(session, TENANT)
    session.add(
        RateCard(
            tenant_id=TENANT,
            vehicle_type="car",
            billing_unit="full_month",
            amount=Decimal("500000.00"),
        )
    )
    session.flush()
    _refused(
        session,
        lambda: session.add(
            RateCard(
                tenant_id=TENANT,
                vehicle_type="car",
                billing_unit="full_month",
                amount=Decimal("600000.00"),
            )
        ),
    )


def test_rate_card_rejects_invalid_vehicle_type(session: Session) -> None:
    # 'bicycle' is not an allowed vehicle_type.
    set_tenant(session, TENANT)
    _refused(
        session,
        lambda: session.add(
            RateCard(
                tenant_id=TENANT,
                vehicle_type="bicycle",
                billing_unit="full_month",
                amount=Decimal("100000.00"),
            )
        ),
    )


def test_notice_with_lines_persists(session: Session) -> None:
    # A notice and its lines are saved and the relationship resolves correctly.
    set_tenant(session, TENANT)
    notice = _make_notice(
        session,
        input_snapshot={"rates": {"scooter_full_month": "250000.00"}},
    )

    # Compute line values using calculate_line so the test mirrors real usage.
    amount, vat_amount, total = calculate_line(Decimal("250000.00"))
    line = NoticeLine(
        tenant_id=TENANT,
        notice_id=notice.id,
        vehicle_type="scooter",
        billing_unit="full_month",
        amount=amount,
        vat_rate=Decimal("0.1000"),
        vat_amount=vat_amount,
        total=total,
    )
    session.add(line)
    session.commit()

    # Re-fetch to confirm persistence and that the back-reference resolves.
    fetched = session.get(Notice, notice.id)
    assert fetched is not None
    assert len(fetched.lines) == 1
    assert fetched.lines[0].total == Decimal("275000.00")


def test_corrected_notice_links_to_original(session: Session) -> None:
    # A correction notice stores the id of the notice it replaces.
    set_tenant(session, TENANT)
    original = _make_notice(session)
    session.commit()

    # corrects_notice_id points at the original notice's id.
    correction = _make_notice(session, corrects_notice_id=original.id)
    session.commit()
    session.refresh(correction)

    assert correction.corrects_notice_id == original.id


def test_corrected_notice_must_belong_to_same_tenant(session: Session) -> None:
    # A correction notice cannot point at a notice owned by a different tenant.
    set_tenant(session, TENANT)
    original = _make_notice(session)
    session.commit()

    other_tenant = uuid.uuid4()
    # Trying to create a correction that crosses tenant boundaries is rejected.
    _refused(
        session,
        lambda: session.add(
            Notice(
                tenant_id=other_tenant,
                period_month=11,
                period_year=2026,
                corrects_notice_id=original.id,
                input_snapshot={},
            )
        ),
    )


def test_one_off_fee_lost_card_persists(session: Session) -> None:
    # A lost-card fee of 120,000 VND is saved with the correct values.
    set_tenant(session, TENANT)
    fee = OneOffFee(
        tenant_id=TENANT,
        fee_type="lost_card",
        amount=Decimal("120000.00"),
        description="Lost or damaged parking card",
    )
    session.add(fee)
    session.commit()
    session.refresh(fee)

    assert fee.id is not None
    assert fee.amount == Decimal("120000.00")
    assert fee.fee_type == "lost_card"


def test_one_off_fee_rejects_unknown_type(session: Session) -> None:
    # 'replacement_remote' is not a defined fee type.
    set_tenant(session, TENANT)
    _refused(
        session,
        lambda: session.add(
            OneOffFee(
                tenant_id=TENANT,
                fee_type="replacement_remote",
                amount=Decimal("50000.00"),
                description="Unknown fee",
            )
        ),
    )
