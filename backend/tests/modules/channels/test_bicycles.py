"""Bicycles: no plate is asked for; they take a scooter space at the scooter price."""

import uuid
from datetime import date

import pytest

from deeco.modules.channels import analysis, attachments, holds, replies, templates
from deeco.modules.channels.analysis import AnalyzeOutput, check, merge
from deeco.modules.directory import service as directory

TODAY = date(2026, 12, 27)
REQUEST = uuid.UUID("11111111-1111-1111-1111-111111111111")


def output(**changes) -> AnalyzeOutput:
    data = {
        "type": "new_space",
        "summary": "s",
        "summary_en": "s",
        "language": "en",
        "vehicle_type": "bicycle",
        "owner_is_sender": True,
        "plate_text": None,
        "start_date_text": "15 January 2027",
        "end_date_text": None,
        "relative_start_date": None,
        "relative_end_date": None,
        "notice_number": None,
    }
    return AnalyzeOutput.model_validate(data | changes)


def counts(*items: tuple[str, int, str]) -> list[dict]:
    return [{"vehicle_type": t, "count": n, "count_text": text} for t, n, text in items]


def test_a_bicycle_needs_no_plate_and_takes_a_scooter_space() -> None:
    extracted = check(output(), "A space for my bike from 15 January 2027", TODAY)
    assert extracted.bicycle and extracted.vehicle_type == "scooter"
    assert extracted.missing_fields == []
    assert not analysis.needs_asking(extracted, "new_space")
    assert analysis.requested_vehicles(extracted) == [("scooter", 1)]
    assert replies.facts_for(extracted, "vi")["vehicle_type"] == "xe đạp"


def test_a_bike_with_a_real_plate_is_a_scooter() -> None:
    text = "A space for my bike 59-X1 234.56 from 15 January 2027"
    extracted = check(output(plate_text="59-X1 234.56"), text, TODAY)
    assert not extracted.bicycle and extracted.vehicle_type == "scooter"
    assert extracted.plate.normalized == "59X123456"


def test_a_frame_number_is_not_a_plate() -> None:
    text = "My bicycle, frame WTU123, from 15 January 2027"
    extracted = check(output(plate_text="WTU123"), text, TODAY)
    assert extracted.bicycle and extracted.plate is None


def test_references_are_stable_different_and_not_shown_to_the_customer() -> None:
    text = "2 bicycles from 15 January 2027"
    extracted = check(output(vehicle_counts=counts(("bicycle", 2, "2 bicycles"))), text, TODAY)
    once = analysis.with_bicycle_references(extracted, REQUEST, "new_space")
    plates = [v.plate.normalized for v in once.vehicles]
    assert len(set(plates)) == 2 and all(directory.is_bicycle_reference(p) for p in plates)
    assert analysis.with_bicycle_references(extracted, REQUEST, "new_space") == once
    assert analysis.with_bicycle_references(once, REQUEST, "new_space") == once
    # A cancellation is about a bicycle that has its reference already.
    assert analysis.with_bicycle_references(extracted, REQUEST, "cancel_space") == extracted
    # Reading a later reply keeps them.
    reply = check(output(vehicle_type=None, start_date_text=None), "Thanks", TODAY)
    merged = merge(once, reply, "new_space", TODAY)
    assert [v.plate.normalized for v in merged.vehicles] == plates

    single = analysis.with_bicycle_references(
        check(output(), "my bike from 15 January 2027", TODAY), REQUEST, "new_space"
    )
    assert "plate" not in replies.facts_for(single, "en")
    email = templates.waitlist_positions(
        "vi",
        [
            templates.QueuePlace("scooter", once.vehicles[0].plate.text, 1),
            templates.QueuePlace("scooter", "59-X1 234.56", 2),
        ],
    )
    assert "- xe đạp: vị trí số 1" in email.body and "BIKE" not in email.body


def test_scooters_and_bicycles_are_counted_together_and_named_apart() -> None:
    text = "2 scooters, 1 bicycle and 1 car from 15 January 2027"
    extracted = check(
        output(
            vehicle_type=None,
            vehicle_counts=counts(
                ("scooter", 2, "2 scooters"), ("bicycle", 1, "1 bicycle"), ("car", 1, "1 car")
            ),
        ),
        text,
        TODAY,
    )
    assert analysis.requested_vehicles(extracted) == [("scooter", 3), ("car", 1)]
    assert analysis.requested_kinds(extracted) == [("scooter", 2), ("bicycle", 1), ("car", 1)]
    assert [v.bicycle for v in extracted.vehicles] == [False, False, True, False]
    # Only the bicycle is not asked for a plate.
    assert [v.missing_fields for v in extracted.vehicles] == [["plate"], ["plate"], [], ["plate"]]
    asked = replies.questions(extracted, "new_space", "en")
    assert "Vehicle 1 (scooter): Licence plate" in asked and "Vehicle 3" not in asked


@pytest.mark.parametrize(
    ("changes", "text", "bicycle", "plate"),
    [
        ({"vehicle_type": "scooter"}, "Sorry, it is a scooter", False, None),
        (
            {"vehicle_type": None, "plate_text": "59-X1 234.56"},
            "The plate is 59-X1 234.56",
            False,
            "59X123456",
        ),
    ],
)
def test_a_reply_can_turn_the_bicycle_into_a_scooter(changes, text, bicycle, plate) -> None:
    first = analysis.with_bicycle_references(
        check(output(), "my bike from 15 January 2027", TODAY), REQUEST, "new_space"
    )
    merged = merge(
        first, check(output(start_date_text=None, **changes), text, TODAY), "new_space", TODAY
    )
    assert merged.bicycle is bicycle
    assert (merged.plate.normalized if merged.plate else None) == plate
    assert ("plate" in merged.missing_fields) is (plate is None)


def test_a_reply_can_turn_the_scooter_into_a_bicycle() -> None:
    first = check(
        output(vehicle_type="scooter", plate_text="59-X1 234.56"),
        "my scooter 59-X1 234.56 from 15 January 2027",
        TODAY,
    )
    merged = merge(
        first, check(output(start_date_text=None), "It is a bicycle", TODAY), "new_space", TODAY
    )
    assert merged.bicycle and merged.plate is None and merged.missing_fields == []


def test_the_price_says_bicycles_cost_the_same_as_scooters() -> None:
    price = holds.Price("scooter", 1, 250_000, 25_000, "full", 250_000, 25_000)
    plan = holds.HoldPlan(wanted=[("scooter", 1)], start=date(2027, 1, 5), prices=[price])
    for language in ("vi", "en"):
        note = replies.BICYCLE_NOTE[language]
        assert note in holds.details(plan, language, kinds=["bicycle"])
        assert note not in holds.details(plan, language)


def test_scooters_and_bicycles_together_are_named_together() -> None:
    scooter = holds.Price("scooter", 3, 170_000, 17_000, "half", 85_000, 8_500)
    car = holds.Price("car", 1, 1_500_000, 150_000, "half", 750_000, 75_000)
    plan = holds.HoldPlan(
        wanted=[("scooter", 3), ("car", 1)], start=date(2027, 1, 18), prices=[scooter, car]
    )
    kinds = ["scooter", "bicycle", "car"]
    vi = holds.details(plan, "vi", kinds=kinds)
    assert "**3 chỗ xe máy/xe đạp và 1 chỗ ô tô**" in vi
    assert vi.count("- Xe máy/xe đạp: ") == 2 and "- Xe máy: " not in vi
    en = holds.details(plan, "en", kinds=kinds)
    assert "**3 scooter/bicycle spaces and 1 car space**" in en
    assert en.count("- Scooter/bicycle: ") == 2 and "- Scooter: " not in en
    # Bicycles alone keep the name of the space they use.
    assert "**3 chỗ xe máy và" in holds.details(plan, "vi", kinds=["bicycle", "car"])


def test_a_file_row_that_says_bicycle() -> None:
    row = attachments.check_row(
        {"owner_name": "Lê Thị Hoa", "plate": "-", "brand": "Xe đạp", "vehicle_type": "scooter"},
        TODAY,
    )
    assert row["vehicle_type"] == "bicycle" and row["plate"] is None and row["problems"] == []
