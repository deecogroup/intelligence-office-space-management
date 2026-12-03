"""Several vehicles in one request, a plate given twice, and a start date read from a part
of a month (DC-41)."""

from datetime import date

import pytest

from deeco.modules.channels import analysis, replies
from deeco.modules.channels.analysis import AnalyzeOutput, check, merge, parse_date_text

TODAY = date(2026, 11, 28)

EMAIL = (
    "Toi muốn giữ 2 chiếc xe máy:\n"
    "- Honda Lead (59X1-234.56) | Lê Thị Hoa | hoa@acme.vn\n"
    "- Yamaha Janus (59X2-345.67) | Phạm Văn Nam | nam@acme.vn\n\n"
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
                "owner_email_text": "hoa@acme.vn",
                "vehicle_model_text": "Honda Lead",
                "plate_text": "59X1-234.56",
            },
            {
                "vehicle_type": None,
                "vehicle_owner_text": "Phạm Văn Nam",
                "owner_email_text": "nam@acme.vn",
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
        ["vehicle_owner", "owner_email", "plate", "vehicle_model"]
    ] * 2
    text = replies.questions(extracted, "new_space", "vi")
    assert text.split(replies.DETAIL_SEPARATOR) == [
        "Xe số 1: Chủ xe; Email chủ xe; Biển số xe; Hãng và dòng xe",
        "Xe số 2: Chủ xe; Email chủ xe; Biển số xe; Hãng và dòng xe",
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
    reply_text = (
        "Xe số 2: Yamaha Janus, biển số 59X2-345.67, chủ xe Phạm Văn Nam, email nam@acme.vn"
    )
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
                    "owner_email_text": "nam@acme.vn",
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
    assert merged.vehicles[0].missing_fields == [
        "vehicle_owner",
        "owner_email",
        "plate",
        "vehicle_model",
    ]
    assert merged.vehicles[1].missing_fields == []
    # The start date from the first email stays.
    assert merged.start_date.value == date(2026, 12, 15)


def test_a_reply_about_the_scooters_only_keeps_the_car_and_asks_for_it() -> None:
    # Staging, 2 Dec 2026: "1 car and 5 motorbikes", then a reply numbering the motorbikes
    # 1 to 5. The car was dropped (counts replaced, vehicle 1 overwritten by a scooter).
    first = check(
        output(
            vehicle_type=None,
            start_date_text=None,
            vehicles=[],
            vehicle_counts=[
                {"vehicle_type": "car", "count": 1, "count_text": "1 car"},
                {"vehicle_type": "scooter", "count": 5, "count_text": "5 motorbikes"},
            ],
        ),
        "I want to book parking for 1 car and 5 motorbikes.",
        TODAY,
    )
    assert [v.vehicle_type for v in first.vehicles] == ["car"] + ["scooter"] * 5
    plates = ["59-F1 102.34", "59-F1 215.67", "59-F1 328.90", "59-F1 431.12", "59-F1 544.35"]
    reply_text = "Here are the 5 motorbikes:\n" + "\n".join(
        f"Vehicle {i} Owner {i} owner{i}@acme.vn {plate} Honda Vision"
        for i, plate in enumerate(plates, start=1)
    )
    reply = check(
        output(
            start_date_text=None,
            vehicle_counts=[{"vehicle_type": "scooter", "count": 5, "count_text": "5 motorbikes"}],
            vehicles=[
                {
                    "vehicle_type": "scooter",
                    "vehicle_owner_text": f"Owner {i}",
                    "owner_email_text": f"owner{i}@acme.vn",
                    "vehicle_model_text": "Honda Vision",
                    "plate_text": plate,
                }
                for i, plate in enumerate(plates, start=1)
            ],
        ),
        reply_text,
        TODAY,
    )
    merged = merge(first, reply, "new_space", TODAY)
    assert [(c.vehicle_type, c.count) for c in merged.vehicle_counts] == [
        ("car", 1),
        ("scooter", 5),
    ]
    assert [v.vehicle_type for v in merged.vehicles] == ["car"] + ["scooter"] * 5
    assert merged.vehicles[0].missing_fields == [
        "vehicle_owner",
        "owner_email",
        "plate",
        "vehicle_model",
    ]
    assert all(v.missing_fields == [] for v in merged.vehicles[1:])
    assert analysis.needs_asking(merged, "new_space")
    asked = replies.questions(merged, "new_space", "en").split(replies.DETAIL_SEPARATOR)
    # The customer confirms the number of vehicles; only the car is still asked about.
    assert asked[:2] == [
        "Number of vehicles: your request was for 1 car and 5 scooters, but your reply gives "
        "details for 5 scooters. Please confirm how many vehicles of each type you need.",
        "Vehicle 1 (car): Vehicle owner; Owner's email; Licence plate; Brand and model",
    ]
    assert not any(line.startswith("Vehicle 2") for line in asked)
    # A later reply that gives the car clears the check.
    car_text = "The car: Owner Six six@acme.vn 51A-123.45 Toyota Vios"
    car_reply = check(
        output(
            start_date_text=None,
            vehicle_type="car",
            vehicle_counts=[],
            vehicles=[
                {
                    "vehicle_type": "car",
                    "vehicle_owner_text": "Owner Six",
                    "owner_email_text": "six@acme.vn",
                    "vehicle_model_text": "Toyota Vios",
                    "plate_text": "51A-123.45",
                },
            ],
        ),
        car_text,
        TODAY,
    )
    done = merge(merged, car_reply, "new_space", TODAY)
    assert done.count_check is None
    assert done.vehicles[0].plate.normalized == "51A12345"
    # Every vehicle is complete; only the start date (never given here) is still asked.
    assert all(v.missing_fields == [] for v in done.vehicles)
    assert analysis.missing_required(done, "new_space") == ["start_date"]
    # A reply about something else (the start date) keeps the question.
    date_reply = check(
        output(start_date_text="15/12/2026", vehicle_counts=[], vehicles=[], vehicle_type=None),
        "Start from 15/12/2026.",
        TODAY,
    )
    assert merge(merged, date_reply, "new_space", TODAY).count_check == merged.count_check
    # Before the reply, the first email's ask names each vehicle's type.
    first_ask = replies.questions(first, "new_space", "vi").split(replies.DETAIL_SEPARATOR)
    assert first_ask[:2] == [
        "Xe số 1 (ô tô): Chủ xe; Email chủ xe; Biển số xe; Hãng và dòng xe",
        "Xe số 2 (xe máy): Chủ xe; Email chủ xe; Biển số xe; Hãng và dòng xe",
    ]


def test_a_reply_that_matches_the_request_asks_no_count() -> None:
    first = check(output(vehicles=[]), "Tôi muốn giữ 2 chiếc xe máy từ giữa tháng sau.", TODAY)
    reply = check(output(start_date_text=None), EMAIL, TODAY)
    merged = merge(first, reply, "new_space", TODAY)
    assert merged.count_check is None
    assert "Number of vehicles" not in replies.questions(merged, "new_space", "en")


def test_a_reply_with_more_vehicles_than_asked_asks_for_the_number() -> None:
    first = check(output(vehicles=[]), "Tôi muốn giữ 2 chiếc xe máy từ giữa tháng sau.", TODAY)
    body = EMAIL.replace("2 chiếc xe máy", "3 chiếc xe máy")
    reply = check(
        output(
            start_date_text=None,
            vehicle_counts=[
                {"vehicle_type": "scooter", "count": 3, "count_text": "3 chiếc xe máy"}
            ],
        ),
        body,
        TODAY,
    )
    merged = merge(first, reply, "new_space", TODAY)
    assert merged.count_check is not None
    assert (merged.count_check.asked, merged.count_check.given) == (
        [("scooter", 2)],
        [("scooter", 3)],
    )
    assert replies.questions(merged, "new_space", "vi").startswith(
        "Số lượng xe: yêu cầu của Quý khách là 2 xe máy, nhưng email trả lời có thông tin cho "
        "3 xe máy."
    )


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
    # The customer confirms the date's format; the two readings are not spelled out.
    assert vi == [
        'Ngày bắt đầu gửi xe: Quý khách vui lòng xác nhận lại ngày "03/04/2027" theo định '
        "dạng ngày/tháng/năm."
    ]
    en = replies.questions(extracted, "new_space", "en")
    assert en == (
        'Start date: please confirm the date "03/04/2027" in the format day/month/year '
        "(dd/mm/yyyy)."
    )


def test_after_asking_for_dd_mm_yyyy_the_reply_is_read_day_first() -> None:
    first = check(output(start_date_text=None), EMAIL.replace("Cả 2 xe", "Xe"), TODAY)
    assert first.start_date is None
    # The ask said dd/mm/yyyy, so "03/04/2027" in the reply is 3 April 2027.
    reply = check(output(start_date_text="03/04/2027"), "Ngày bắt đầu 03/04/2027", TODAY)
    assert reply.start_date.ambiguous
    merged = merge(first, reply, "new_space", TODAY)
    start = merged.start_date
    assert (start.value, start.ambiguous, start.problem) == (date(2027, 4, 3), False, None)
    assert analysis.ambiguous_start(merged) is None
    assert "Start date" not in replies.questions(merged, "new_space", "en")


def test_a_date_that_does_not_exist_is_asked_again() -> None:
    body = EMAIL.replace("giữa tháng sau", "31/02/2027")
    extracted = check(output(start_date_text="31/02/2027"), body, TODAY)
    assert extracted.start_date.problem == "invalid"
    assert "start_date" not in extracted.missing_fields
    assert analysis.needs_asking(extracted, "new_space")
    assert replies.questions(extracted, "new_space", "en") == (
        'Start date: "31/02/2027" is not a valid date. Please send the start date in the '
        "format day/month/year (dd/mm/yyyy)."
    )


def test_a_past_date_is_told_to_the_customer() -> None:
    # Staging, 2 Dec 2026: "01/12/2026" reads 1 December or 12 January, both past.
    today = date(2026, 12, 2)
    body = EMAIL.replace("giữa tháng sau", "01/12/2026")
    extracted = check(output(start_date_text="01/12/2026"), body, today)
    start = extracted.start_date
    assert (start.value, start.ambiguous, start.problem) == (date(2026, 12, 1), False, "past")
    assert analysis.needs_asking(extracted, "new_space")
    vi = replies.questions(extracted, "new_space", "vi")
    assert vi == (
        "Ngày bắt đầu gửi xe: ngày 01/12/2026 đã qua. Quý khách vui lòng gửi ngày bắt đầu mới "
        "theo định dạng ngày/tháng/năm."
    )
    # The thanks never repeat the past date as the start.
    assert "start_date" not in replies.facts_for(extracted, "vi")
    # A past date that reads one way only ("20/11/2026") is told the same way.
    one_way = check(
        output(start_date_text="20/11/2026"), EMAIL.replace("giữa tháng sau", "20/11/2026"), today
    )
    assert one_way.start_date.problem == "past"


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


def test_the_confirmation_names_each_vehicles_owner() -> None:
    from deeco.modules.channels import templates

    hoa = templates.owner_text("Lê Thị Hoa", "hoa@acme.vn")
    assert hoa == "Lê Thị Hoa (hoa@acme.vn)"
    assert templates.owner_text("Lê Thị Hoa", None) == "Lê Thị Hoa"
    assert templates.owner_text(None, None) is None
    spaces = [
        templates.ConfirmedSpace("scooter", "59X1-234.56", "S3-001", "B1", "C-101", hoa),
        templates.ConfirmedSpace("scooter", "59X2-345.67", "S3-002", "B1", "C-102", "Nam"),
    ]
    common = {"subject": None, "request_number": 44, "start_date": date(2026, 12, 1)}
    vi = templates.allocations_confirmation("vi", spaces=spaces, first_month="full", **common)
    assert "mã thẻ xe C-101, chủ xe Lê Thị Hoa (hoa@acme.vn)" in vi.body
    en = templates.allocations_confirmation("en", spaces=spaces, first_month="full", **common)
    assert "parking card C-102, owner Nam" in en.body
    one_vi = templates.allocations_confirmation(
        "vi", spaces=spaces[:1], first_month="full", **common
    )
    assert "- Chủ xe: Lê Thị Hoa (hoa@acme.vn)\n- Chỗ đậu: S3-001" in one_vi.body
    one_en = templates.allocations_confirmation(
        "en", spaces=spaces[:1], first_month="full", **common
    )
    assert "- Vehicle owner: Lê Thị Hoa (hoa@acme.vn)\n- Space: S3-001" in one_en.body
