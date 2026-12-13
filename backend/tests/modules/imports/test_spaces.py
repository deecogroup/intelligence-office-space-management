"""Data import #79, DC-98: the Parking spaces sheet by zone, with the holders of its places.

Against the Directory and Parking seed on PostgreSQL (see `parking/seed.py`): zone C1 (cars)
with 4 places in use, C1-005 the only free one and C1-004 disabled, zone S1 (scooters) full,
cards 0009 to 0012 in stock, and two customers waiting for a scooter space. Orchid has no
space limit. Everything is fictional.
"""

from datetime import timedelta

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from deeco.core.exceptions import ConflictError
from deeco.modules.directory import service as directory
from deeco.modules.imports import service
from deeco.modules.imports.schemas import BillingGap
from deeco.modules.parking import service as parking
from deeco.modules.parking import sheets
from deeco.modules.parking.models import Allocation, Card, Space, SpaceHold, Zone
from deeco.modules.parking.seed import seed_id

from .conftest import BEBEE, book

HEADER = [
    "Zone*",
    "Vehicle type",
    "Places",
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


def places(db: Session, zone: str) -> list[str]:
    """The zone's spaces in use, by number."""
    return sorted(
        db.scalars(
            select(Space.number)
            .join(Zone, Zone.id == Space.zone_id)
            .where(Space.tenant_id == BEBEE, Zone.name == zone, Space.status == "active")
        )
    )


def holder_space(db: Session, plate: str) -> str | None:
    """The space the import registered this plate on."""
    vehicle = directory.find_vehicle_by_plate(db, BEBEE, plate)
    return db.scalar(
        select(Space.number)
        .join(Allocation, Allocation.space_id == Space.id)
        .where(
            Allocation.tenant_id == BEBEE,
            Allocation.vehicle_id == vehicle.id,
            Allocation.approved_by == "staff-1",
            Allocation.voided_at.is_(None),
        )
    )


def orchid_cars(*plates: str) -> tuple[str, list[list]]:
    """A Vehicles sheet adding cars for Orchid's Mai (no space limit)."""
    return (
        "Vehicles",
        [["Company*", "Owner*", "Plate*", "Vehicle type*"]]
        + [["Công ty TNHH Orchid", "Hoàng Thanh Mai", plate, "car"] for plate in plates],
    )


def in_stock(db: Session) -> int:
    return db.scalar(select(func.count()).where(Card.tenant_id == BEBEE, Card.status == "in_stock"))


SPACES = [
    HEADER,
    # Em's car takes C1-005, C1's only free place, with card 0009 from stock.
    ["C1", None, None, "51A-999.01", "0009", None, "01/11/2026", None],
    # Anh's saved registration in C1: matched.
    ["c1", None, None, "51A-123.45", None, None, "01/06/2026", None],
    # A new car zone with a free place: nobody waits for a car, so no offer.
    ["C2", "car", None, None, None, None, None, None],
    # A new scooter zone with two free places: offered to the two customers waiting.
    ["S2", "scooter", None, None, None, None, None, None],
    ["s2", "xe máy", None, None, None, None, None, None],
    # Chi's car on C2's other place, with a card the building gave in March (not saved yet).
    ["C2", None, None, "51F-246.80", "bb-0413", "15/03/2026", ddmmyyyy(3), None],
    # Bình's car holds C1-002 until June 2027: the registration does not load.
    ["C1", None, None, "51K-135.79", None, None, ddmmyyyy(3), None],
    # Hoa's scooter already holds S1-002.
    ["S1", None, None, "59-C2 345.67", None, None, ddmmyyyy(3), None],
]


def test_zones_and_holders_check_then_load(db: Session) -> None:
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
        9: ("matched", "error"),
    }
    found = rows(checked)
    assert found[3].warnings == ["Registration: Already on space C1-001."]
    assert found[8].errors == ["Registration: This vehicle already has a space on these dates."]
    assert found[9].errors == ["Registration: This vehicle already has a space on these dates."]
    sheet = next(s for s in checked.sheets if s.name == "Parking spaces")
    assert sheet.linked_label == "Registration"
    assert sheet.warnings == []
    assert sheet.linked_counts == {"new": 2, "matched": 1, "error": 2}
    # Two new scooter places are left free and two customers wait for one.
    assert checked.effects.offers == 2
    assert checked.effects.billing_gaps == []
    # The check saved nothing.
    assert places(db, "C2") == [] and in_stock(db) == 4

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
        9: (False, False),
    }
    zone = db.scalar(select(Zone).where(Zone.tenant_id == BEBEE, Zone.name == "S2"))
    assert (zone.vehicle_type, zone.next_space_number) == ("scooter", 3)
    # Code numbers the places; the holder takes the zone's first place.
    assert places(db, "S2") == ["S2-001", "S2-002"]
    assert places(db, "C2") == ["C2-001", "C2-002"]
    assert holder_space(db, "51F-246.80") == "C2-001"
    assert holder_space(db, "51A-999.01") == "C1-005"

    em = db.scalar(
        select(Allocation).where(
            Allocation.tenant_id == BEBEE,
            Allocation.space_id == space(db, "C1-005").id,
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
    # Offers go out after the commit, for the new places still free only.
    assert (holds(db, "S2-001"), holds(db, "S2-002"), holds(db, "C2-001"), holds(db, "C2-002")) == (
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


def test_holders_beyond_the_free_places_grow_the_zone(db: Session) -> None:
    """C1 has one free place for three holders: it grows by two, putting back the disabled
    C1-004 before adding C1-006, with a warning."""
    cars = ("51H-200.01", "51H-200.02", "51H-200.03")
    content = book(
        orchid_cars(*cars),
        (
            "Parking spaces",
            [HEADER] + [["C1", None, None, plate, None, None, ddmmyyyy(1), None] for plate in cars],
        ),
    )
    checked = run(db, content)
    assert statuses(checked) == {2: ("matched", "new"), 3: ("new", "new"), 4: ("new", "new")}
    assert rows(checked)[2].warnings == ["Places raised from 4 to 6 for the holders in this file."]
    assert checked.effects.offers == 0  # nobody waits for a car, and no place is left free

    loaded = run(db, content, dry_run=False)
    assert {n: (r.loaded, r.linked_loaded) for n, r in rows(loaded).items()} == {
        2: (False, True),
        3: (True, True),
        4: (True, True),
    }
    assert [holder_space(db, plate) for plate in cars] == ["C1-005", "C1-004", "C1-006"]
    assert places(db, "C1") == ["C1-001", "C1-002", "C1-003", "C1-004", "C1-005", "C1-006"]
    assert space(db, "C1-004").disabled_reason is None


def test_a_zone_never_needs_more_than_the_most_places(db: Session, monkeypatch) -> None:
    """A zone has at most 500 places (as the Zones page): when its holders or rows need
    more, none of the zone's rows loads and its Places row says why."""
    # C1 has 4 places; three holders need two more: 6, above a limit of 5.
    monkeypatch.setattr(sheets, "MAX_ZONE_PLACES", 5)
    cars = ("51H-200.01", "51H-200.02", "51H-200.03")
    content = book(
        orchid_cars(*cars),
        (
            "Parking spaces",
            [HEADER] + [["C1", None, None, plate, None, None, ddmmyyyy(1), None] for plate in cars],
        ),
    )
    checked = run(db, content)
    assert statuses(checked) == {
        2: ("error", "skipped"),
        3: ("error", "skipped"),
        4: ("error", "skipped"),
    }
    assert rows(checked)[2].errors == [
        "Zone C1 would need 6 places for the rows in this file, more than 5. Split the "
        "holders over more zones.",
        "Registration: Skipped: the zone was not saved.",
    ]
    assert rows(checked)[3].errors[0] == "Not loaded: zone C1 needs too many places."
    run(db, content, dry_run=False)
    assert places(db, "C1") == ["C1-001", "C1-002", "C1-003", "C1-005"]
    assert [holder_space(db, plate) for plate in cars] == [None, None, None]
    monkeypatch.undo()

    # A new zone without Places gets one place per row: 501 rows are too many.
    many = book(("Parking spaces", [HEADER] + [["S9", "scooter"] + [None] * 6] * 501))
    found = rows(run(db, many, dry_run=False))
    assert found[2].errors == [
        "Zone S9 would need 501 places for the rows in this file, more than 500. Split the "
        "holders over more zones."
    ]
    assert {r.status for r in found.values()} == {"error"}
    assert places(db, "S9") == []


def test_places_of_a_new_zone(db: Session) -> None:
    """Places is the zone's total, given on any one row; the free places are offered to the
    queue."""
    content = book(
        (
            "Parking spaces",
            [
                HEADER,
                ["S5", "scooter", None, "59-C2 345.67", None, None, ddmmyyyy(1), None],
                ["S5", None, 5, None, None, None, None, None],
                ["S5", None, "5", None, None, None, None, None],  # the same Places again
                ["S6", "scooter", 3, None, None, None, None, None],
                ["S6", None, 4, None, None, None, None, None],
                ["S7", "scooter", "many", None, None, None, None, None],
                ["S7", "scooter", 501, None, None, None, None, None],
            ],
        )
    )
    checked = run(db, content)
    found = rows(checked)
    # Hoa's scooter already has a space: her registration does not load, the zone does.
    assert statuses(checked)[2] == ("new", "error")
    assert (found[3].status, found[4].status, found[5].status) == ("new", "new", "new")
    assert found[6].errors == [
        "Places 4 differs from row 5 (3). Give a zone's places once, or the same on every row."
    ]
    assert found[7].errors == ["Places 'many' must be a whole number from 0 to 500."]
    assert found[8].errors == ["Places '501' must be a whole number from 0 to 500."]
    # S5's five places and S6's three are free; two customers wait for a scooter.
    assert checked.effects.offers == 2

    run(db, content, dry_run=False)
    assert places(db, "S5") == [f"S5-00{n}" for n in range(1, 6)]
    assert places(db, "S6") == ["S6-001", "S6-002", "S6-003"]
    assert places(db, "S7") == []
    assert (holds(db, "S5-001"), holds(db, "S5-002"), holds(db, "S5-003")) == (1, 1, 0)


def test_a_smaller_places_takes_free_places_away(db: Session) -> None:
    """C1 has 4 places in use and one free (C1-005): Places 3 takes it away, Places 2 is
    refused and the zone keeps its places."""
    fewer = book(("Parking spaces", [HEADER, ["C1", None, 3, None, None, None, None, None]]))
    too_few = book(("Parking spaces", [HEADER, ["C1", None, 2, None, None, None, None, None]]))
    refused = rows(run(db, too_few))[2]
    assert (refused.status, refused.errors) == (
        "error",
        [
            "Places 2 is too few: 3 places of zone C1 are in use, booked or held for customers. "
            "The zone keeps its 4 places."
        ],
    )
    checked = rows(run(db, fewer))[2]
    assert (checked.status, checked.warnings) == (
        "matched",
        ["Places lowered from 4 to 3: free places are taken away from the highest number."],
    )
    run(db, fewer, dry_run=False)
    # C1-005 had a (voided) registration, so it is blocked rather than deleted.
    assert places(db, "C1") == ["C1-001", "C1-002", "C1-003"]
    assert space(db, "C1-005").status == "disabled"


def test_an_old_file_with_space_numbers_loads(db: Session) -> None:
    """A file made before DC-98: the Space number column is ignored with one warning, and a
    new zone gets one place per row."""
    content = book(
        (
            "Parking spaces",
            [
                ["Zone*", "Vehicle type", "Space number*", "Holder plate"],
                ["C8", "car", "C8-01", None],
                ["C8", None, "C8-02", None],
            ],
        )
    )
    checked = run(db, content)
    sheet = next(s for s in checked.sheets if s.name == "Parking spaces")
    assert sheet.warnings == [
        "Space number is ignored: code numbers the spaces (B1-001). Each holder takes the next "
        "free place in its zone."
    ]
    assert statuses(checked) == {2: ("new", None), 3: ("new", None)}
    run(db, content, dry_run=False)
    assert places(db, "C8") == ["C8-001", "C8-002"]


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
                ["C1", None, None, cars[2], None, None, None, None],
                ["C1", None, None, cars[3], None, None, "01/12/2026", "01/01/2026"],
                ["C1", None, None, "59-B1 234.56", None, None, ddmmyyyy(1), None],
                ["C1", None, None, cars[5], "0003", None, ddmmyyyy(1), None],
                ["C1", None, None, cars[6], "0001", None, ddmmyyyy(1), None],
                ["C1", None, None, "30A-123.45", None, None, ddmmyyyy(1), None],
                ["C1", None, None, None, "0010", None, ddmmyyyy(1), None],
                ["C1", "scooter", None, None, None, None, None, None],
                ["Z9", None, None, None, None, None, None, None],
                ["C 1", None, None, None, None, None, None, None],
                ["C1", None, None, cars[13], None, None, "1 Dec 2026", None],
                ["C1", None, None, cars[2], None, None, ddmmyyyy(1), None],
            ],
        ),
    )
    found = rows(run(db, content))
    messages = {n: (r.status, r.linked_status, r.errors) for n, r in found.items()}
    assert messages[2] == ("error", None, ["Same holder plate as row 13."])
    assert messages[3][1] == "error"
    assert any("has passed" in m for m in messages[3][2])
    assert any("before the start date" in m for m in messages[3][2])
    assert messages[4] == (
        "matched",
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
            "a free place."
        ],
    )
    assert messages[9][2] == [
        "Zone C1 is saved for cars. Leave Vehicle type empty, or use another zone name."
    ]
    assert messages[10][2] == ["Zone Z9 is not saved yet: give its Vehicle type (car or scooter)."]
    assert messages[11][0] == "error" and "cannot start space numbers" in messages[11][2][0]
    assert messages[12][2] == ["Start date '1 Dec 2026' must be a date written dd/mm/yyyy."]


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
                ["S3", "scooter", None, "59-G1 111.11", None, None, start, None],
                ["S3", "scooter", None, "59-G1 222.22", None, None, start, None],
                ["S3", "scooter", None, "59-G1 333.33", None, None, start, None],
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
    # Two of S3's three places stay free, and two customers wait for a scooter space.
    assert checked.effects.offers == 2

    loaded = run(db, content, dry_run=False)
    assert {n: r.linked_loaded for n, r in rows(loaded).items()} == {2: True, 3: False, 4: False}
    # The place with a holder is never offered; the free ones are.
    assert holder_space(db, "59-G1 111.11") == "S3-001"
    assert (holds(db, "S3-001"), holds(db, "S3-002"), holds(db, "S3-003")) == (0, 1, 1)


def test_one_kind_tab(db: Session) -> None:
    content = book(("Sheet1", [HEADER, ["C2", "car", 2, None, None, None, None, None]]))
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
        db.add(Space(tenant_id=BEBEE, zone_id=zone_id, number="c1-001", created_by="t"))
        parking._flush_or_conflict(db)
    assert space(db, "C1-31") is not None  # the earlier row is still there
    db.rollback()

    db.add(Space(tenant_id=BEBEE, zone_id=zone_id, number="C1-32", created_by="t"))
    db.add(Space(tenant_id=BEBEE, zone_id=zone_id, number="c1-001", created_by="t"))
    with pytest.raises(IntegrityError):
        parking._flush(db)
    # The whole transaction was rolled back, and the session is usable again.
    assert space(db, "C1-32") is None
    assert space(db, "C1-001") is not None
