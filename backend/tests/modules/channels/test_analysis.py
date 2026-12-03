"""The code checks after `analyze_request` (#41): grounding, dates, plates, missing fields."""

from datetime import date

import pytest

from deeco.modules.channels.analysis import (
    AnalyzeOutput,
    check,
    parse_date_text,
    requested_vehicles,
)

TODAY = date(2026, 11, 24)


def output(**fields) -> AnalyzeOutput:
    base = {
        "type": "other",
        "summary": "s",
        "summary_en": "s",
        "language": "en",
        "vehicle_type": None,
        "plate_text": None,
        "start_date_text": None,
        "end_date_text": None,
        "relative_start_date": None,
        "relative_end_date": None,
        "notice_number": None,
        "missing_fields": [],
        "unclear": False,
    }
    return AnalyzeOutput.model_validate({**base, **fields})


def test_unknown_type_fails_validation() -> None:
    with pytest.raises(ValueError):
        output(type="parking")


@pytest.mark.parametrize("written", ["51F-123.45", "51F12345", "51f 123 45", "51F-12345"])
def test_plate_grounded_in_any_written_form(written: str) -> None:
    result = check(output(plate_text="51F-123.45"), f"My plate is {written}.", TODAY)
    assert result.plate is not None
    assert result.plate.normalized == "51F12345"
    assert result.plate.verified


def test_plate_not_in_email_is_removed_and_counted() -> None:
    result = check(output(plate_text="51F-999.99"), "My plate is 51F-123.45.", TODAY)
    assert result.plate is None
    assert result.not_found == ["plate"]


def test_plate_failing_the_format_is_unverified() -> None:
    result = check(output(plate_text="ABC-1"), "Plate ABC-1 please.", TODAY)
    assert result.plate is not None and not result.plate.verified


def test_scooter_plate_with_series_letter_and_digit() -> None:
    result = check(output(plate_text="59-X1 123.45"), "xe máy biển 59-X1 123.45", TODAY)
    assert result.plate is not None and result.plate.normalized == "59X112345"
    assert result.plate.verified


def test_notice_number_must_appear() -> None:
    ok = check(output(notice_number="TB-2026-0042"), "notice tb-2026-0042 is wrong", TODAY)
    assert ok.notice_number == "TB-2026-0042"
    guessed = check(output(notice_number="TB-1"), "my notice is wrong", TODAY)
    assert guessed.notice_number is None and guessed.not_found == ["notice_number"]


def test_vietnamese_text_grounds_across_unicode_forms() -> None:
    import unicodedata

    decomposed = unicodedata.normalize("NFD", "từ ngày mai")
    result = check(
        output(start_date_text="ngày mai", relative_start_date="2026-11-25"), decomposed, TODAY
    )
    assert result.start_date is not None and result.start_date.value == date(2026, 11, 25)
    assert result.start_date.source == "relative"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("25/12/2026", date(2026, 12, 25)),
        ("25-12-26", date(2026, 12, 25)),
        ("15.01", date(2027, 1, 15)),  # no year: the nearest date on or after today
        ("ngày 30/11", date(2026, 11, 30)),
        ("24/11", date(2026, 11, 24)),  # today counts
        ("05/05", date(2027, 5, 5)),  # same day and month reads one way only
    ],
)
def test_dates_are_read_day_first(text: str, expected: date) -> None:
    parsed = parse_date_text(text, TODAY)
    assert parsed.value == expected and not parsed.ambiguous and parsed.source == "text"


def test_ambiguous_date_is_flagged_and_not_stored() -> None:
    parsed = parse_date_text("03/04", TODAY)
    assert parsed.ambiguous and parsed.value is None
    assert parsed.candidates == [date(2027, 4, 3), date(2027, 3, 4)]


def test_impossible_date_has_no_value() -> None:
    parsed = parse_date_text("31/02/2027", TODAY)
    assert parsed.value is None and not parsed.ambiguous


def test_relative_date_is_a_suggestion_only_for_relative_text() -> None:
    result = check(
        output(start_date_text="next Monday", relative_start_date="2026-11-30"),
        "Start next Monday please",
        TODAY,
    )
    assert result.start_date is not None
    assert (result.start_date.value, result.start_date.source) == (date(2026, 11, 30), "relative")
    # A numeric date is read by code; the model's ISO value is ignored.
    numeric = check(
        output(start_date_text="25/12/2026", relative_start_date="2026-01-01"),
        "from 25/12/2026",
        TODAY,
    )
    assert numeric.start_date is not None and numeric.start_date.value == date(2026, 12, 25)


def test_implausible_relative_date_is_dropped() -> None:
    result = check(
        output(start_date_text="tomorrow", relative_start_date="2031-01-01"), "from tomorrow", TODAY
    )
    assert result.start_date is not None and result.start_date.value is None


def test_relative_date_without_text_is_a_guess() -> None:
    result = check(output(relative_start_date="2026-11-25"), "a space please", TODAY)
    assert result.start_date is None


def test_date_text_not_in_email_is_removed() -> None:
    result = check(output(end_date_text="31/12/2026"), "cancel my space", TODAY)
    assert result.end_date is None and result.not_found == ["end_date"]


def test_missing_fields_union_of_model_and_code() -> None:
    # The model forgot that a new space needs a plate; code adds it.
    result = check(
        output(type="new_space", vehicle_type="car", missing_fields=["start_date"]),
        "a car space please",
        TODAY,
    )
    assert result.missing_fields == [
        "vehicle_owner",
        "owner_email",
        "plate",
        "vehicle_model",
        "start_date",
    ]


def test_missing_field_the_email_has_is_not_missing() -> None:
    result = check(
        output(type="fee_dispute", notice_number="TB-7", missing_fields=["notice_number"]),
        "notice TB-7 is wrong",
        TODAY,
    )
    assert result.missing_fields == []


def test_ambiguous_date_is_not_missing() -> None:
    result = check(output(type="cancel_space", end_date_text="03/04"), "cancel on 03/04", TODAY)
    assert result.end_date is not None and result.end_date.ambiguous
    assert result.missing_fields == []


def test_unknown_missing_field_names_are_dropped() -> None:
    result = check(
        output(type="card_replacement", missing_fields=["phone", "plate"]), "hello", TODAY
    )
    assert result.missing_fields == ["plate"]


def test_fields_the_type_never_needs_are_not_missing() -> None:
    # Seen in the first live run: the model lists the vehicle owner and model for an
    # "Other" email and for a cancellation; neither type needs them.
    assert (
        check(output(missing_fields=["vehicle_owner", "plate"]), "hello", TODAY).missing_fields
        == []
    )
    cancel = check(
        output(type="cancel_space", missing_fields=["vehicle_owner", "vehicle_model", "end_date"]),
        "hello",
        TODAY,
    )
    assert cancel.missing_fields == ["end_date"]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("1 January 2027", date(2027, 1, 1)),
        ("January 1st, 2027", date(2027, 1, 1)),
        ("15th of Dec", date(2026, 12, 15)),
        ("ngày 15 tháng 12 năm 2026", date(2026, 12, 15)),
        ("ngay 3 thang 4", date(2027, 4, 3)),  # labelled, so not ambiguous
        ("Ngày 30 Tháng 11", date(2026, 11, 30)),
    ],
)
def test_dates_with_words_read_one_way(text: str, expected: date) -> None:
    parsed = parse_date_text(text, TODAY)
    assert parsed.value == expected and not parsed.ambiguous


# Several vehicles in one request (US-05): counts per type, checked against the email

MULTI = "I would like to book parking spaces for my company. It will be 3 motorbike and 2 cars."


def counts(*items: tuple[str, int, str]) -> list[dict]:
    return [{"vehicle_type": t, "count": n, "count_text": text} for t, n, text in items]


def test_counts_per_type_are_kept_and_name_the_types() -> None:
    result = check(
        output(
            type="new_space",
            vehicle_counts=counts(("scooter", 3, "3 motorbike"), ("car", 2, "2 cars")),
        ),
        MULTI,
        TODAY,
    )
    assert [(c.vehicle_type, c.count) for c in result.vehicle_counts] == [
        ("scooter", 3),
        ("car", 2),
    ]
    # Two types: no single vehicle type, yet the type is not asked for again.
    assert result.vehicle_type is None
    assert "vehicle_type" not in result.missing_fields
    assert requested_vehicles(result) == [("scooter", 3), ("car", 2)]


def test_a_count_in_words_is_grounded_like_any_text() -> None:
    result = check(
        output(type="new_space", vehicle_counts=counts(("car", 2, "hai ô tô"))),
        "Công ty cần đăng ký chỗ cho hai ô tô.",
        TODAY,
    )
    assert [(c.vehicle_type, c.count) for c in result.vehicle_counts] == [("car", 2)]
    # One type: it is the vehicle type too.
    assert result.vehicle_type == "car"


@pytest.mark.parametrize(
    "item",
    [
        ("car", 5, "2 cars"),  # the digits say another number
        ("car", 2, "two cars"),  # not in the email
        ("car", 0, "2 cars"),  # not a count
        ("car", 1, "xe 4 bánh"),  # four wheels, not four cars (a live answer)
    ],
)
def test_a_count_the_email_does_not_give_is_dropped(item: tuple[str, int, str]) -> None:
    email = MULTI + " Loại xe: xe 4 bánh."
    result = check(output(type="new_space", vehicle_counts=counts(item)), email, TODAY)
    assert result.vehicle_counts == []
    assert "vehicle_counts" in result.not_found
    assert "vehicle_type" in result.missing_fields


def test_one_vehicle_of_the_stated_type_without_counts() -> None:
    result = check(output(type="new_space", vehicle_type="car"), "A car space, please.", TODAY)
    assert requested_vehicles(result) == [("car", 1)]
