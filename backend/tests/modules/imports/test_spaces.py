"""Data import #79: the Parking spaces sheet, with the holder of each space.

Against the Directory and Parking seed on PostgreSQL (see `parking/seed.py`): zone C1 (cars)
with C1-05 free and C1-04 disabled, zone S1 (scooters) full, cards 0009 to 0012 in stock,
and two customers waiting for a scooter space. Everything is fictional.
"""

from datetime import timedelta

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from deeco.core.exceptions import ConflictError
from deeco.modules.imports import service
from deeco.modules.imports.schemas import BillingGap
from deeco.modules.parking import service as parking
from deeco.modules.parking.models import Allocation, Card, Space, SpaceHold, Zone
from deeco.modules.parking.seed import seed_id

from .conftest import BEBEE, book

HEADER = [
    "Zone*",
    "Vehicle type",
    "Space number*",
    "Holder plate",
    "Card code",
    "Card issued on",
    "Start date",
    "End date",
]
TODAY = parking.tenant_today()


def ddmmyyyy(days: int) -> str:
    """A date `days` from today, as staff write it."""
    return f"{TODAY + timedelta(days=days):%d/%m/%Y}"


def run(db: Session, content: bytes, *, dry_run: bool = True, kind=None):
    return service.run_import(db, BEBEE, content, kind=kind, dry_run=dry_run, actor="staff-1")


def rows(report, name: str = "Parking spaces") -> dict[int, object]:
    return {r.row: r for r in next(s for s in report.sheets if s.name == name).rows}


def statuses(report, name: str = "Parking spaces") -> dict[int, tuple]:
    return {n: (r.status, r.linked_status) for n, r in rows(report, name).items()}


def space(db: Session, number: str) -> Space | None:
    return db.scalar(select(Space).where(Space.tenant_id == BEBEE, Space.number == number))


def card(db: Session, code: str) -> Card | None:
    return db.scalar(select(Card).where(Card.tenant_id == BEBEE, Card.code == code))


def holds(db: Session, number: str) -> int:
    return db.scalar(
        select(func.count())
        .select_from(SpaceHold)
        .join(Space, Space.id == SpaceHold.space_id)
        .where(SpaceHold.tenant_id == BEBEE, Space.number == number)
    )


def in_stock(db: Session) -> int:
    return db.scalar(select(func.count()).where(Card.tenant_id == BEBEE, Card.status == "in_stock"))


SPACES = [
    HEADER,
    # Em's car on the free C1-05, with card 0009 from stock.
    ["C1", None, "C1-05", "51A-999.01", "0009", None, "01/11/2026", None],
    # Anh's saved registration on C1-01: matched.
    ["c1", None, "C1-01", "51A-123.45", None, None, "01/06/2026", None],
    # A new car zone with a free space: nobody waits for a car, so no offer.
    ["C2", "car", "C2-01", None, None, None, None, None],
    # A new scooter zone with two free spaces: offered to the two customers waiting.
    ["S2", "scooter", "S2-01", None, None, None, None, None],
    ["S2", "xe máy", "s2-02", None, None, None, None, None],
    # Chi's car on a new space, with a card the building gave in March (not saved yet).
    ["C2", None, "C2-02", "51F-246.80", "bb-0413", "15/03/2026", ddmmyyyy(3), None],
    # C1-02 is Bình's until June 2027: the space loads, the registration does not.
    ["C1", None, "C1-02", "51K-135.79", None, None, ddmmyyyy(3), None],
    # Hoa's scooter already holds S1-02: the new space loads without it.
    ["S1", None, "S1-09", "59-C2 345.67", None, None, ddmmyyyy(3), None],
]


def test_spaces_and_holders_check_then_load(db: Session) -> None:
    content = book(("Parking spaces", SPACES))
    checked = run(db, content)
    assert checked.errors == []
    assert statuses(checked) == {
        2: ("matched", "new"),
        3: ("matched", "matched"),
        4: ("new", None),
        5: ("new", None),
        6: ("new", None),
        7: ("new", "new"),
        8: ("matched", "error"),
        9: ("new", "error"),
    }
    found = rows(checked)
    assert found[8].errors == [
        "Registration: Space C1-02 already has a registration on these dates."
    ]
    assert found[9].errors == ["Registration: This vehicle already has a space on these dates."]
    sheet = next(s for s in checked.sheets if s.name == "Parking spaces")
    assert sheet.linked_label == "Registration"
    assert sheet.linked_counts == {"new": 2, "matched": 1, "error": 2}
    # Two new scooter spaces are left free and two customers wait for one.
    assert checked.effects.offers == 2
    assert checked.effects.billing_gaps == []
    # The check saved nothing.
    assert space(db, "C2-01") is None and in_stock(db) == 4

    loaded = run(db, content, dry_run=False)
    assert loaded.effects.offers == 2
    assert {n: (r.loaded, r.linked_loaded) for n, r in rows(loaded).items()} == {
        2: (False, True),
        3: (False, False),
        4: (True, False),
        5: (True, False),
        6: (True, False),
        7: (True, True),
        8: (False, False),
        9: (True, False),
    }
    zone = db.scalar(select(Zone).where(Zone.tenant_id == BEBEE, Zone.name == "S2"))
    assert zone.vehicle_type == "scooter"
    assert space(db, "S2-02") is not None  # saved in capitals

    em = db.scalar(
        select(Allocation).where(
            Allocation.tenant_id == BEBEE,
            Allocation.space_id == space(db, "C1-05").id,
            Allocation.voided_at.is_(None),
        )
    )
    assert (em.start_date.isoformat(), em.end_date, em.approved_by) == (
        "2026-11-01",
        None,
        "staff-1",
    )
    # 0009 is issued, dated from the start; the rows without a code took no card from stock.
    assert (card(db, "0009").status, card(db, "0009").issued_on) == ("active", em.start_date)
    assert in_stock(db) == 3
    # The building's card is added and dated as given, so its warranty counts from March.
    given = card(db, "BB-0413")
    assert (given.status, given.issued_on.isoformat(), given.warranty_ends_on.isoformat()) == (
        "active",
        "2026-03-15",
        "2026-09-15",
    )
    # Offers go out after the commit, for the new spaces still free only.
    assert (holds(db, "S2-01"), holds(db, "S2-02"), holds(db, "C2-01"), holds(db, "C2-02")) == (
        1,
        1,
        0,
        0,
    )

    again = run(db, content)
    assert statuses(again) == {
        2: ("matched", "matched"),
        3: ("matched", "matched"),
        4: ("matched", None),
        5: ("matched", None),
        6: ("matched", None),
        7: ("matched", "matched"),
        8: ("matched", "error"),
        9: ("matched", "error"),
    }
    assert again.effects.offers == 0


def test_holder_rules(db: Session) -> None:
    # New cars for Acme's Anh, one per row: the same holder plate twice is an error.
    cars = [f"51H-100.{n:02d}" for n in range(14)]
    vehicles = [["Company*", "Owner*", "Plate*", "Vehicle type*"]] + [
        ["Công ty TNHH Acme", "Nguyễn Văn Anh", plate, "car"] for plate in cars
    ]
    content = book(
        ("Vehicles", vehicles),
        (
            "Parking spaces",
            [
                HEADER,
                ["C1", None, "C1-21", cars[2], None, None, None, None],
                ["C1", None, "C1-22", cars[3], None, None, "01/12/2026", "01/01/2026"],
                ["C1", None, "C1-23", "59-B1 234.56", None, None, ddmmyyyy(1), None],
                ["C1", None, "C1-24", cars[5], "0003", None, ddmmyyyy(1), None],
                ["C1", None, "C1-25", cars[6], "0001", None, ddmmyyyy(1), None],
                ["C1", None, "C1-26", "30A-123.45", None, None, ddmmyyyy(1), None],
                ["C1", None, "C1-27", None, "0010", None, ddmmyyyy(1), None],
                ["C1", "scooter", "C1-28", None, None, None, None, None],
                ["Z9", None, "Z9-01", None, None, None, None, None],
                ["C1", None, "C 1/04", None, None, None, None, None],
                ["C1", None, "C1-04", cars[12], None, None, ddmmyyyy(1), None],
                ["C1", None, "C1-29", cars[13], None, None, "1 Dec 2026", None],
            ],
        ),
    )
    found = rows(run(db, content))
    messages = {n: (r.status, r.linked_status, r.errors) for n, r in found.items()}
    assert messages[2] == (
        "new",
        "error",
        ["Registration: Start date is missing: a holder needs the start of their registration."],
    )
    assert messages[3][1] == "error"
    assert any("has passed" in m for m in messages[3][2])
    assert any("before the start date" in m for m in messages[3][2])
    assert messages[4] == (
        "new",
        "error",
        ["Registration: The vehicle is a scooter, but zone C1 is for cars."],
    )
    assert messages[5][2] == [
        "Registration: Card 0003 is locked. Use another card, or change it on Parking cards first."
    ]
    assert messages[6][2] == [
        "Registration: Card 0001 is already in use for another vehicle or registration."
    ]
    # The other tenant's plate is not found here.
    assert messages[7][2] == [
        "Registration: No active vehicle has this plate. Add it on the Vehicles sheet."
    ]
    assert messages[8] == (
        "error",
        None,
        [
            "Card code and Start date need a Holder plate. Add the plate, or leave them empty for "
            "a free space."
        ],
    )
    assert messages[9][2] == [
        "Zone C1 is saved for cars. Leave Vehicle type empty, or use another zone name."
    ]
    assert messages[10][2] == ["Zone Z9 is not saved yet: give its Vehicle type (car or scooter)."]
    assert messages[11][0] == "error" and "may use only letters" in messages[11][2][0]
    assert messages[12] == (
        "matched",
        "error",
        ["Registration: Space C1-04 is disabled. Turn it back on first."],
    )
    assert found[12].warnings == ["Space C1-04 is disabled."]
    assert messages[13][2] == ["Start date '1 Dec 2026' must be a date written dd/mm/yyyy."]


def test_holders_from_the_other_sheets_and_the_space_limit(db: Session) -> None:
    """A holder can be a vehicle the Vehicles sheet adds, for a company the Companies sheet
    adds with a space limit; a vehicle row with an error skips its registration."""
    start = ddmmyyyy(2)
    content = book(
        (
            "Companies",
            [["Company name*", "Scooter space limit"], ["Công ty TNHH Gió Mới", 1]],
        ),
        (
            "Members",
            [
                ["Company*", "Full name*", "Email"],
                ["Công ty TNHH Gió Mới", "Đinh Thị Nga", "nga@giomoi.vn"],
            ],
        ),
        (
            "Vehicles",
            [
                ["Company*", "Owner*", "Plate*", "Vehicle type*"],
                ["Công ty TNHH Gió Mới", "Đinh Thị Nga", "59-G1 111.11", "scooter"],
                ["Công ty TNHH Gió Mới", "Đinh Thị Nga", "59-G1 222.22", "scooter"],
                ["Công ty TNHH Gió Mới", "Đinh Thị Nga", "59-G1 333.33", "xe tải"],
            ],
        ),
        (
            "Parking spaces",
            [
                HEADER,
                ["S3", "scooter", "S3-01", "59-G1 111.11", None, None, start, None],
                ["S3", "scooter", "S3-02", "59-G1 222.22", None, None, start, None],
                ["S3", "scooter", "S3-03", "59-G1 333.33", None, None, start, None],
            ],
        ),
    )
    checked = run(db, content)
    assert statuses(checked) == {2: ("new", "new"), 3: ("new", "error"), 4: ("new", "skipped")}
    found = rows(checked)
    assert found[3].errors == [
        "Registration: Công ty TNHH Gió Mới would hold 2 scooter spaces, past its limit of 1. "
        "Raise the limit on the company first."
    ]
    assert found[4].errors == [
        "Registration: Skipped: the vehicle's row 4 on the Vehicles sheet will not load."
    ]
    assert checked.effects.billing_gaps == [
        BillingGap(
            company="Công ty TNHH Gió Mới", missing=["notice email", "tax code", "billing address"]
        )
    ]
    # S3-02 and S3-03 stay free, and two customers wait for a scooter space.
    assert checked.effects.offers == 2

    loaded = run(db, content, dry_run=False)
    assert {n: r.linked_loaded for n, r in rows(loaded).items()} == {2: True, 3: False, 4: False}
    # The space with a holder is never offered; the free ones are.
    assert (holds(db, "S3-01"), holds(db, "S3-02"), holds(db, "S3-03")) == (0, 1, 1)


def test_one_kind_tab(db: Session) -> None:
    content = book(("Sheet1", [HEADER, ["C2", "car", "C2-01", None, None, None, None, None]]))
    report = run(db, content, kind="spaces")
    assert [s.name for s in report.sheets] == ["Sheet1"]
    assert statuses(report, "Sheet1") == {2: ("new", None)}


def test_a_clash_inside_a_savepoint_undoes_that_savepoint_only(db: Session) -> None:
    """Parking's flush on a clash: inside a savepoint (one import row) only that savepoint is
    undone and the session goes on; outside one, the whole transaction, as before."""
    zone_id = seed_id(BEBEE, "zone:C1")
    earlier = Space(tenant_id=BEBEE, zone_id=zone_id, number="C1-31", created_by="t")
    db.add(earlier)
    db.flush()
    with pytest.raises(ConflictError), db.begin_nested():
        db.add(Space(tenant_id=BEBEE, zone_id=zone_id, number="c1-01", created_by="t"))
        parking._flush_or_conflict(db)
    assert space(db, "C1-31") is not None  # the earlier row is still there
    db.rollback()

    db.add(Space(tenant_id=BEBEE, zone_id=zone_id, number="C1-32", created_by="t"))
    db.add(Space(tenant_id=BEBEE, zone_id=zone_id, number="c1-01", created_by="t"))
    with pytest.raises(IntegrityError):
        parking._flush(db)
    # The whole transaction was rolled back, and the session is usable again.
    assert space(db, "C1-32") is None
    assert space(db, "C1-01") is not None
