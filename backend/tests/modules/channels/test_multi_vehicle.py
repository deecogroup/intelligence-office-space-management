"""Several vehicles in one request, a plate given twice, and a start date read from a part
of a month (DC-41)."""

from datetime import date

import pytest

from deeco.modules.channels import analysis, replies
from deeco.modules.channels.analysis import AnalyzeOutput, check, merge, parse_date_text

TODAY = date(2026, 11, 28)

EMAIL = (
    "Toi muốn giữ 2 chiếc xe máy:\n"
    "- Honda Lead (59X1-234.56) | Lê Thị Hoa\n"
    "- Yamaha Janus (59X2-345.67) | Phạm Văn Nam\n\n"
    "Cả 2 xe sẽ bắt đầu được giữ từ giữa tháng sau."
)


def output(**changes) -> AnalyzeOutput:
    data = {
        "type": "new_space",
        "summary": "s",
        "summary_en": "s",
        "language": "vi",
        "vehicle_type": "scooter",
        "plate_text": None,
        "start_date_text": "giữa tháng sau",
        "end_date_text": None,
        "relative_start_date": None,
        "relative_end_date": None,
        "notice_number": None,
        "vehicle_counts": [{"vehicle_type": "scooter", "count": 2, "count_text": "2 chiếc xe máy"}],
        "vehicles": [
            {
                "vehicle_type": "scooter",
                "vehicle_owner_text": "Lê Thị Hoa",
                "vehicle_model_text": "Honda Lead",
                "plate_text": "59X1-234.56",
            },
            {
                "vehicle_type": None,
                "vehicle_owner_text": "Phạm Văn Nam",
                "vehicle_model_text": "Yamaha Janus",
                "plate_text": "59X2-345.67",
            },
        ],
    }
    data.update(changes)
    return AnalyzeOutput.model_validate(data)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("giữa tháng sau", date(2026, 12, 15)),
        ("từ đầu tháng tới", date(2026, 12, 1)),
        ("giua thang sau", date(2026, 12, 15)),
        ("cuối tháng 2", date(2027, 2, 28)),
        ("cuối tháng này", date(2026, 11, 30)),
        ("mid next month", date(2026, 12, 15)),
        ("early next month", date(2026, 12, 1)),
        ("mid-December", date(2026, 12, 15)),
        ("the beginning of January", date(2027, 1, 1)),
    ],
)
def test_a_part_of_a_month_is_read_as_one_day_to_confirm(text, expected) -> None:
    value = parse_date_text(text, TODAY)
    assert (value.value, value.source) == (expected, "period")


def test_a_month_without_which_one_is_not_a_date() -> None:
    assert parse_date_text("giữa tháng", TODAY).value is None
    assert parse_date_text("15/12", TODAY).source == "text"


def test_each_vehicle_is_listed_with_its_own_details() -> None:
    extracted = check(output(), EMAIL, TODAY)
    assert [(v.vehicle_owner, v.plate.normalized, v.vehicle_model) for v in extracted.vehicles] == [
        ("Lê Thị Hoa", "59X123456", "Honda Lead"),
        ("Phạm Văn Nam", "59X234567", "Yamaha Janus"),
    ]
    # The type from the counts fills the vehicle that did not say.
    assert [v.vehicle_type for v in extracted.vehicles] == ["scooter", "scooter"]
    assert extracted.plate is None and extracted.vehicle_owner is None
    assert extracted.missing_fields == []
    assert extracted.duplicate_plates == []
    assert extracted.start_date.value == date(2026, 12, 15)
    assert analysis.requested_vehicles(extracted) == [("scooter", 2)]


def test_a_count_without_details_asks_for_each_vehicle() -> None:
    extracted = check(
        output(vehicles=[], start_date_text=None),
        "Tôi muốn giữ 2 chiếc xe máy.",
        TODAY,
    )
    assert len(extracted.vehicles) == 2
    assert [v.missing_fields for v in extracted.vehicles] == [
        ["vehicle_owner", "plate", "vehicle_model"]
    ] * 2
    text = replies.questions(extracted, "new_space", "vi")
    assert text.split(replies.DETAIL_SEPARATOR) == [
        "Xe số 1: Chủ xe; Biển số xe; Hãng và dòng xe",
        "Xe số 2: Chủ xe; Biển số xe; Hãng và dòng xe",
        "Ngày bắt đầu gửi xe: Vui lòng cung cấp ngày cụ thể theo định dạng ngày/tháng/năm.",
    ]


def test_one_vehicle_keeps_the_single_fields() -> None:
    one = output(
        vehicle_counts=[],
        vehicles=[
            {
                "vehicle_type": "scooter",
                "vehicle_owner_text": "Lê Thị Hoa",
                "vehicle_model_text": "Honda Lead",
                "plate_text": "59X1-234.56",
            }
        ],
    )
    extracted = check(one, EMAIL, TODAY)
    assert extracted.vehicles == []
    assert extracted.plate.normalized == "59X123456"
    assert extracted.vehicle_owner == "Lê Thị Hoa"


def test_a_plate_given_twice_is_asked_about_and_the_date_confirmed() -> None:
    body = EMAIL.replace("59X2-345.67", "59X1-234.56")
    twice = output()
    twice.vehicles[1].plate_text = "59X1-234.56"
    extracted = check(twice, body, TODAY)
    assert extracted.duplicate_plates == ["59X123456"]
    assert analysis.needs_asking(extracted, "new_space")
    assert replies.instruction_for("new_space", extracted) == replies.ASK_MISSING_DETAILS
    assert replies.questions(extracted, "new_space", "vi").split(replies.DETAIL_SEPARATOR) == [
        "Biển số 59X1-234.56 được ghi cho cả xe số 1 và 2. Quý khách vui lòng kiểm tra lại "
        "biển số của từng xe.",
        'Ngày bắt đầu gửi xe: BeBee hiểu "giữa tháng sau" là ngày 15/12/2026. Quý khách vui '
        "lòng xác nhận hoặc cho biết ngày cụ thể.",
    ]
    en = replies.questions(extracted, "new_space", "en").split(replies.DETAIL_SEPARATOR)
    assert en == [
        "Plate 59X1-234.56 is given for vehicles 1 and 2. Please check the plate of each vehicle.",
        'Start date: we understand "giữa tháng sau" as 15/12/2026. Please confirm this date or '
        "give the exact date.",
    ]


def test_an_exact_date_needs_no_confirmation() -> None:
    body = EMAIL.replace("giữa tháng sau", "15/12/2026")
    extracted = check(output(start_date_text="15/12/2026"), body, TODAY)
    assert not analysis.needs_asking(extracted, "new_space")
    assert replies.instruction_for("new_space", extracted) == replies.DEFAULT_INSTRUCTION


def test_a_reply_fills_the_vehicles_in_order() -> None:
    first = check(output(vehicles=[]), "Tôi muốn giữ 2 chiếc xe máy từ giữa tháng sau.", TODAY)
    reply_text = "Xe số 2: Yamaha Janus, biển số 59X2-345.67, chủ xe Phạm Văn Nam"
    reply = check(
        output(
            vehicle_counts=[],
            start_date_text=None,
            vehicles=[
                {
                    "vehicle_type": None,
                    "vehicle_owner_text": None,
                    "vehicle_model_text": None,
                    "plate_text": None,
                },
                {
                    "vehicle_type": None,
                    "vehicle_owner_text": "Phạm Văn Nam",
                    "vehicle_model_text": "Yamaha Janus",
                    "plate_text": "59X2-345.67",
                },
            ],
        ),
        reply_text,
        TODAY,
    )
    merged = merge(first, reply, "new_space", TODAY)
    assert [v.plate.normalized if v.plate else None for v in merged.vehicles] == [
        None,
        "59X234567",
    ]
    assert merged.vehicles[0].missing_fields == ["vehicle_owner", "plate", "vehicle_model"]
    assert merged.vehicles[1].missing_fields == []
    # The start date from the first email stays.
    assert merged.start_date.value == date(2026, 12, 15)


def test_for_vehicle_gives_one_vehicle_for_approval() -> None:
    extracted = check(output(), EMAIL, TODAY)
    second = analysis.for_vehicle(extracted, 1)
    assert second.plate.normalized == "59X234567"
    assert second.vehicle_model == "Yamaha Janus"
    assert second.vehicles == []
    with pytest.raises(ValueError):
        analysis.for_vehicle(extracted, 2)


def test_a_reading_already_past_is_not_meant() -> None:
    body = EMAIL.replace("giữa tháng sau", "01/12/2026")
    extracted = check(output(start_date_text="01/12/2026"), body, TODAY)
    start = extracted.start_date
    assert (start.value, start.ambiguous, start.source) == (date(2026, 12, 1), False, "text")


def test_a_date_that_reads_two_ways_is_asked_about() -> None:
    body = EMAIL.replace("giữa tháng sau", "03/04/2027")
    extracted = check(output(start_date_text="03/04/2027"), body, TODAY)
    assert extracted.start_date.ambiguous
    assert analysis.needs_asking(extracted, "new_space")
    vi = replies.questions(extracted, "new_space", "vi").split(replies.DETAIL_SEPARATOR)
    assert vi == [
        'Ngày bắt đầu gửi xe: "03/04/2027" có thể là ngày 3 tháng 4 năm 2027 hoặc ngày 4 '
        "tháng 3 năm 2027. Quý khách vui lòng cho biết đúng ngày nào (ví dụ: ngày 5 tháng 12 "
        "năm 2026)."
    ]
    en = replies.questions(extracted, "new_space", "en")
    assert en == (
        'Start date: "03/04/2027" could be 3 April 2027 or 4 March 2027. Please let us know '
        "which one (for example, 5 December 2026)."
    )


def test_one_confirmation_lists_every_vehicle() -> None:
    from deeco.modules.channels import templates

    spaces = [
        templates.ConfirmedSpace("scooter", "59X1-234.56", "S3-001", "B1", "C-101"),
        templates.ConfirmedSpace("scooter", "59X2-345.67", "S3-002", "B1", "C-102"),
    ]
    vi = templates.allocations_confirmation(
        "vi",
        subject="Đăng ký",
        request_number=44,
        spaces=spaces,
        start_date=date(2026, 12, 1),
        first_month="full",
    )
    assert "xác nhận 2 chỗ đậu xe" in vi.body
    assert "1. Xe 59X1-234.56 (xe máy): chỗ đậu S3-001 (khu B1), mã thẻ xe C-101" in vi.body
    assert "2. Xe 59X2-345.67 (xe máy): chỗ đậu S3-002 (khu B1), mã thẻ xe C-102" in vi.body
    assert "- Ngày bắt đầu: 01/12/2026" in vi.body
    en = templates.allocations_confirmation(
        "en",
        subject=None,
        request_number=44,
        spaces=spaces[:1],
        start_date=date(2026, 12, 1),
        first_month="full",
    )
    # One vehicle: the usual one-vehicle confirmation.
    assert "We confirm a scooter space for vehicle 59X1-234.56" in en.body
