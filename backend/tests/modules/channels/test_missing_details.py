"""US-06 (#47): ask for missing details.

The question names exactly the template details that are missing (vehicle owner, plate,
brand and model, car or scooter, start date), in one email; code writes the list. Staff send
it and the request shows Needs info; the customer's reply fills the details and the flow
goes on, with a shorter follow-up while anything is still missing.
"""

import uuid
from collections.abc import Iterator
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from deeco.core.config import Settings
from deeco.core.exceptions import BusinessRuleError
from deeco.core.tenancy import set_tenant
from deeco.modules.channels import availability, drafting, labelling, replies, service, statuses
from deeco.modules.channels.analysis import (
    AnalyzeOutput,
    Extracted,
    check,
    merge,
    missing_required,
)
from deeco.modules.channels.mock_llm import FixedTransport
from deeco.modules.channels.replies import DraftOutput
from deeco.modules.channels.schemas import ChannelMessage
from deeco.modules.parking.schemas import Availability, VehicleType

from .conftest import CUSTOMER, T0

SETTINGS = Settings(_env_file=None, anthropic_api_key="test-key")
# T0 is 23 Nov 2026 in Vietnam.
TODAY = date(2026, 11, 23)

NO_PLATE_EMAIL = (
    "Hello, please register a car space for my Toyota Vios from 15/12/2026. Owner: Jane Doe. "
    "I will send the plate later."
)
TWO_MISSING_EMAIL = "Hello, please register a car space for my Toyota Vios from 15/12/2026."

ASK = (
    "Dear customer,\n\nThank you for your request.\n\n{{free_spaces}}\n\nTo go "
    "on, please reply to this email with:\n{{missing_details}}\n\nKind regards,\nBeBee Parking"
)
FOLLOW_UP = (
    "Dear customer,\n\nThank you for the details.\n\n{{free_spaces}}\n\nBeBee still needs:\n"
    "{{missing_details}}\n\nKind regards,\nBeBee Parking"
)
ACK = (
    "Dear customer,\n\nThank you for your request.\n\n{{free_spaces}}\n\nBeBee "
    "staff will check it and reply soon.\n\nKind regards,\nBeBee Parking"
)


def analysed(**fields) -> dict:
    base = {
        "type": "new_space",
        "summary": "Asks for a car space.",
        "summary_en": "Car space from 15 December.",
        "language": "en",
        "vehicle_type": "car",
        "vehicle_owner_text": "Jane Doe",
        "vehicle_model_text": "Toyota Vios",
        "plate_text": None,
        "start_date_text": "15/12/2026",
        "end_date_text": None,
        "relative_start_date": None,
        "relative_end_date": None,
        "notice_number": None,
        "missing_fields": [],
        "unclear": False,
        # "my Toyota Vios": the sender's own vehicle, so no owner's email is asked for.
        "owner_is_sender": True,
    }
    return {**base, **fields}


def output(**fields) -> AnalyzeOutput:
    return AnalyzeOutput.model_validate(analysed(**fields))


class FakeParking:
    def __init__(self) -> None:
        self.calls: list[tuple[VehicleType, date]] = []

    def __call__(self, session, tenant_id, vehicle_type, start_date, **kw) -> Availability:
        from datetime import UTC, datetime

        self.calls.append((vehicle_type, start_date))
        return Availability(
            vehicle_type=vehicle_type,
            start_date=start_date,
            free_count=1,
            candidates=[],
            checked_at=datetime.now(UTC),
        )


@pytest.fixture
def wired(engine: Engine) -> Iterator[FixedTransport]:
    """Labelling, drafting and the free-space check subscribed, as in the worker."""
    transport = FixedTransport()
    stops = [
        labelling.register(engine, SETTINGS, transport=transport),
        drafting.register(engine, SETTINGS, transport=transport),
        availability.register(engine),
    ]
    yield transport
    for stop in stops:
        stop()


@pytest.fixture
def parking(monkeypatch: pytest.MonkeyPatch) -> FakeParking:
    fake = FakeParking()
    monkeypatch.setattr(availability.parking, "check_availability", fake)
    return fake


def first_message(n: str, body: str) -> ChannelMessage:
    return ChannelMessage(
        channel="email",
        external_message_id=f"{n}-1",
        external_thread_id=f"{n}-thread",
        direction="in",
        sender_external_id="customer@tenant-co.example",
        received_at=T0,
        subject="Parking space",
        body_text=body,
    )


def reply_to(first: ChannelMessage, n: int, body: str) -> ChannelMessage:
    return first.model_copy(
        update={
            "external_message_id": f"{first.external_message_id}-r{n}",
            "is_reply": True,
            "received_at": T0 + timedelta(hours=n),
            "subject": "Re: Parking space",
            "body_text": body,
        }
    )


def ingest(session: Session, account, message: ChannelMessage) -> uuid.UUID:
    request_id = service.ingest(session, account, message).request_id
    assert request_id is not None
    return request_id


def current_draft(read):
    return next(d for d in read.drafts if d.status == "current")


def draft_call(transport: FixedTransport) -> str:
    calls = [c for c in transport.calls if c["tool_choice"]["name"] == "write_reply"]
    return calls[-1]["messages"][0]["content"]


# Required fields and the checks


def test_owner_and_model_are_kept_only_when_the_email_has_them() -> None:
    text = "Car space for my Toyota Vios, plate 51A-123.45, owner Jane Doe, from 15/12/2026."
    found = check(output(plate_text="51A-123.45"), text, TODAY)
    assert (found.vehicle_owner, found.vehicle_model) == ("Jane Doe", "Toyota Vios")
    assert found.missing_fields == []

    invented = check(
        output(plate_text="51A-123.45", owner_is_sender=False),
        "Car space, plate 51A-123.45, from 15/12/2026.",
        TODAY,
    )
    assert (invented.vehicle_owner, invented.vehicle_model) == (None, None)
    assert invented.not_found == ["vehicle_owner", "vehicle_model"]
    assert invented.missing_fields == ["vehicle_owner", "owner_email", "vehicle_model"]


def test_the_owners_email_is_kept_only_when_the_email_has_it() -> None:
    text = "Car space for Jane Doe's Toyota Vios 51A-123.45 from 15/12/2026. Email: Jane@Acme.vn"
    found = check(
        output(plate_text="51A-123.45", owner_is_sender=False, owner_email_text="Jane@Acme.vn"),
        text,
        TODAY,
    )
    assert found.owner_email == "jane@acme.vn"
    assert found.missing_fields == []

    for wrong in ("jane@other.vn", "Jane Doe"):
        invented = check(
            output(plate_text="51A-123.45", owner_is_sender=False, owner_email_text=wrong),
            text,
            TODAY,
        )
        assert invented.owner_email is None
        assert "owner_email" in invented.not_found
        assert invented.missing_fields == ["owner_email"]


def test_the_sender_is_the_owner_only_when_the_email_says_so() -> None:
    text = "Car space for Jane Doe, Toyota Vios 51A-123.45, from 15/12/2026."
    for_someone = check(output(plate_text="51A-123.45", owner_is_sender=False), text, TODAY)
    assert for_someone.missing_fields == ["owner_email"]
    # "For me": neither the owner's name nor the email is asked for.
    mine = check(
        output(plate_text="51A-123.45", vehicle_owner_text=None, owner_is_sender=True),
        "Please register my Toyota Vios 51A-123.45 for me from 15/12/2026.",
        TODAY,
    )
    assert mine.owner_is_sender is True
    assert mine.missing_fields == []


def test_the_question_names_the_owner_whose_email_is_missing() -> None:
    named = check(
        output(plate_text="51A-123.45", owner_is_sender=False),
        NO_PLATE_EMAIL + " 51A-123.45",
        TODAY,
    )
    assert named.missing_fields == ["owner_email"]
    assert replies.questions(named, "new_space", "en") == (
        "Owner's email: The email address of Jane Doe, the vehicle owner"
    )
    assert replies.questions(named, "new_space", "vi") == (
        "Email chủ xe: Vui lòng cung cấp địa chỉ email của chủ xe Jane Doe."
    )
    # No name either: both are asked for, the usual way.
    nobody = check(
        output(plate_text="51A-123.45", vehicle_owner_text=None, owner_is_sender=False),
        "Car space for a Toyota Vios 51A-123.45 from 15/12/2026.",
        TODAY,
    )
    assert replies.questions(nobody, "new_space", "en").split("\n\n")[1] == (
        replies.detail_line("owner_email", "en")
    )


def test_a_reply_gives_the_owners_email() -> None:
    first = check(output(plate_text="51A-123.45", owner_is_sender=False), NO_PLATE_EMAIL, TODAY)
    assert "owner_email" in first.missing_fields
    reply = check(
        output(
            vehicle_owner_text=None,
            vehicle_model_text=None,
            start_date_text=None,
            owner_is_sender=False,
            owner_email_text="jane@acme.vn",
        ),
        "The owner's email is jane@acme.vn.",
        TODAY,
    )
    merged = merge(first, reply, "new_space", TODAY)
    assert merged.owner_email == "jane@acme.vn"
    assert merged.vehicle_owner == "Jane Doe"
    assert "owner_email" not in merged.missing_fields


def test_new_space_email_without_a_plate_misses_the_plate_only() -> None:
    result = check(output(), NO_PLATE_EMAIL, TODAY)
    assert result.missing_fields == ["plate"]
    assert missing_required(result, "new_space") == ["plate"]


def test_missing_fields_follow_the_template_order() -> None:
    result = check(
        output(vehicle_type=None, vehicle_owner_text=None, owner_is_sender=False), "a space", TODAY
    )
    assert result.missing_fields == [
        "vehicle_owner",
        "owner_email",
        "plate",
        "vehicle_model",
        "vehicle_type",
        "start_date",
    ]


def test_the_question_never_asks_for_more_than_the_type_needs() -> None:
    # The model listed an end date for a New space request; the template does not ask it.
    result = check(output(missing_fields=["end_date"]), NO_PLATE_EMAIL, TODAY)
    assert result.missing_fields == ["plate"]
    assert missing_required(result, "new_space") == ["plate"]
    assert missing_required(None, "change_vehicle") == ["plate", "vehicle_model", "start_date"]
    assert missing_required(None, "other") == []


@pytest.mark.parametrize(
    ("start", "warned"),
    [
        ("23/11/2026", True),  # today
        ("24/11/2026", True),  # tomorrow: no full day to register the card
        ("25/11/2026", False),
    ],
)
def test_a_start_date_without_a_days_notice_is_flagged_not_moved(start: str, warned: bool) -> None:
    text = NO_PLATE_EMAIL.replace("15/12/2026", start)
    result = check(output(start_date_text=start), text, TODAY)
    assert result.start_date_too_soon is warned
    assert result.start_date is not None
    assert result.start_date.value == date(2026, int(start[3:5]), int(start[:2]))


def test_the_notice_flag_is_for_registrations_only() -> None:
    text = "Please cancel my space from 24/11/2026."
    result = check(output(type="cancel_space", end_date_text="24/11/2026"), text, TODAY)
    assert result.start_date_too_soon is False


def test_a_reply_fills_details_and_keeps_what_earlier_emails_gave() -> None:
    first = check(output(), NO_PLATE_EMAIL, TODAY)
    reply = check(
        output(vehicle_owner_text=None, vehicle_model_text=None, plate_text="51A-123.45"),
        "The plate is 51A-123.45.",
        TODAY,
    )
    merged = merge(first, reply, "new_space", TODAY)
    assert merged.plate is not None and merged.plate.normalized == "51A12345"
    assert (merged.vehicle_owner, merged.vehicle_model) == ("Jane Doe", "Toyota Vios")
    assert merged.start_date is not None and merged.start_date.value == date(2026, 12, 15)
    assert merged.missing_fields == []


def test_a_reply_that_gives_a_value_again_replaces_it() -> None:
    first = check(output(), NO_PLATE_EMAIL, TODAY)
    reply = check(output(vehicle_owner_text="John Doe"), "Sorry, the owner is John Doe.", TODAY)
    assert merge(first, reply, "new_space", TODAY).vehicle_owner == "John Doe"


def test_details_stored_before_us06_still_read() -> None:
    old = {
        "vehicle_type": "car",
        "plate": None,
        "start_date": None,
        "end_date": None,
        "notice_number": None,
        "missing_fields": ["plate", "start_date"],
        "unclear": False,
        "not_found": [],
    }
    extracted = Extracted.model_validate(old)
    assert (extracted.vehicle_owner, extracted.vehicle_model) == (None, None)
    assert extracted.start_date_too_soon is False


# The question


def test_missing_details_are_written_by_code_in_both_languages() -> None:
    fields = ["vehicle_owner", "plate", "vehicle_model", "vehicle_type", "start_date"]
    # "Label: what to send", an empty line between the lines, no list marks.
    assert replies.missing_details(fields, "en").split("\n\n") == [
        "Vehicle owner: The name under which the vehicle is registered",
        "Licence plate: The plate number as shown on the vehicle registration",
        "Brand and model: The make and model of the vehicle (for example, Honda Lead)",
        "Vehicle type: Car or scooter",
        "Start date: Your requested start date (dd/mm/yyyy)",
    ]
    assert replies.missing_details(fields, "vi").split("\n\n") == [
        "Chủ xe: Vui lòng cung cấp họ tên người đứng tên đăng ký xe.",
        "Biển số xe: Vui lòng cung cấp biển số theo giấy đăng ký xe.",
        "Hãng và dòng xe: Vui lòng cho biết hãng và dòng xe (ví dụ: Honda Lead).",
        "Loại phương tiện: Vui lòng cho biết xe là ô tô (xe 4 bánh) hay xe máy (xe 2 bánh).",
        "Ngày bắt đầu gửi xe: Vui lòng cung cấp ngày cụ thể theo định dạng ngày/tháng/năm.",
    ]


def test_every_field_has_a_name_in_both_languages() -> None:
    from deeco.modules.channels.analysis import FIELDS

    for field in FIELDS:
        assert set(replies.MISSING_DETAIL_NAMES[field]) == {"en", "vi"}
        assert set(replies.MISSING_DETAIL_HINTS[field]) == {"en", "vi"}


def test_the_instruction_follows_what_is_missing() -> None:
    complete = check(output(plate_text="51A-123.45"), NO_PLATE_EMAIL + " 51A-123.45", TODAY)
    no_plate = check(output(), NO_PLATE_EMAIL, TODAY)
    assert replies.instruction_for("new_space", complete) == "acknowledge"
    assert replies.instruction_for("new_space", no_plate) == "ask_missing_details"
    assert (
        replies.instruction_for("new_space", no_plate, asked_before=True) == "ask_remaining_details"
    )
    assert replies.instruction_for("other", None) == "acknowledge"


def test_a_question_without_the_list_fails_validation() -> None:
    context = {
        "placeholders": ["plate", "missing_details"],
        "required": ["missing_details"],
    }
    with pytest.raises(ValidationError, match="missing placeholders"):
        DraftOutput.model_validate({"body": "Please send your plate."}, context=context)
    ok = DraftOutput.model_validate({"body": "Please send:\n{{missing_details}}"}, context=context)
    assert "{{missing_details}}" in ok.body


# The flow


def test_new_space_without_a_plate_gets_a_draft_asking_for_the_plate_only(
    session: Session, account, wired, parking
) -> None:
    wired.items += [analysed(), {"body": ASK}]
    request_id = ingest(session, account, first_message("plate", NO_PLATE_EMAIL))

    read = service.get_request(session, account.tenant_id, request_id)
    assert read.status == statuses.AI_DRAFT_READY
    assert read.details_required == [
        "vehicle_owner",
        "owner_email",
        "plate",
        "vehicle_model",
        "vehicle_type",
        "start_date",
    ]
    assert read.details_missing == ["plate"]
    draft = current_draft(read)
    assert draft.instruction == "ask_missing_details"
    assert "missing details: plate" in draft_call(wired)
    # The model sees the placeholder name, never the list or a value.
    assert "{{missing_details}}" in draft_call(wired)
    assert "Jane Doe" not in draft_call(wired)
    body = draft.body or ""
    # The plate line only, between the question and the sign-off.
    plate = "Licence plate: The plate number as shown on the vehicle registration"
    assert f"reply to this email with:\n{plate}\n\nKind regards" in body


def test_a_vietnamese_question_lists_the_details_in_vietnamese(
    session: Session, account, wired, parking
) -> None:
    body = "Đăng ký chỗ ô tô từ ngày 15/12/2026."
    vi_ask = (
        "Kính gửi Quý khách,\n\n{{free_spaces}}\n\nXin Quý khách vui lòng phản hồi với thông tin "
        "sau:\n"
        "{{missing_details}}\n\nTrân trọng,\nBan quản lý bãi xe BeBee"
    )
    wired.items += [
        analysed(
            language="vi", vehicle_owner_text=None, vehicle_model_text=None, owner_is_sender=False
        ),
        {"body": vi_ask},
    ]
    request_id = ingest(session, account, first_message("vi", body))
    draft = current_draft(service.get_request(session, account.tenant_id, request_id))
    assert draft.language == "vi"
    assert (
        "Chủ xe: Vui lòng cung cấp họ tên người đứng tên đăng ký xe.\n\n"
        "Email chủ xe: Vui lòng cung cấp địa chỉ email của chủ xe (nếu là xe của Quý khách, "
        "vui lòng cho chúng tôi biết).\n\n"
        "Biển số xe: Vui lòng cung cấp biển số theo giấy đăng ký xe.\n\n"
        "Hãng và dòng xe: Vui lòng cho biết hãng và dòng xe (ví dụ: Honda Lead)."
    ) in (draft.body or "")


def test_staff_send_the_question_and_the_request_shows_needs_info(
    session: Session, account, wired, parking
) -> None:
    wired.items += [analysed(), {"body": ASK}]
    request_id = ingest(session, account, first_message("send", NO_PLATE_EMAIL))

    read = drafting.mark_details_requested(session, account.tenant_id, request_id, actor="staff-1")
    assert read.status == statuses.NEEDS_INFO
    assert read.status_group == statuses.GROUP_WAITING_ON_CUSTOMER
    last = read.history[-1]
    assert (last.to_status, last.reason) == (statuses.NEEDS_INFO, "details_requested")
    with pytest.raises(BusinessRuleError):
        drafting.mark_details_requested(session, account.tenant_id, request_id, actor="staff-1")


def test_a_draft_that_asks_nothing_cannot_put_the_request_in_needs_info(
    session: Session, account, wired, parking
) -> None:
    email = NO_PLATE_EMAIL.replace("I will send the plate later.", "Plate 51A-123.45.")
    wired.items += [analysed(plate_text="51A-123.45"), {"body": ACK}]
    request_id = ingest(session, account, first_message("nothing", email))
    with pytest.raises(BusinessRuleError, match="does not ask"):
        drafting.mark_details_requested(session, account.tenant_id, request_id, actor="staff-1")


def test_the_reply_with_the_plate_moves_on_to_the_availability_check(
    session: Session, account, wired, parking
) -> None:
    first = first_message("filled", NO_PLATE_EMAIL)
    wired.items += [analysed(), {"body": ASK}]
    request_id = ingest(session, account, first)
    drafting.mark_details_requested(session, account.tenant_id, request_id, actor="staff-1")
    checks_before = len(parking.calls)

    # The reply gives only the plate; the rest comes from the first email.
    wired.items += [
        analysed(vehicle_owner_text=None, vehicle_model_text=None, plate_text="51A-123.45"),
        {"body": ACK},
    ]
    service.ingest(session, account, reply_to(first, 1, "The plate is 51A-123.45."))

    read = service.get_request(session, account.tenant_id, request_id)
    assert read.details_missing == []
    assert read.extracted is not None
    assert read.extracted.plate is not None and read.extracted.plate.normalized == "51A12345"
    assert (read.extracted.vehicle_owner, read.extracted.vehicle_model) == (
        "Jane Doe",
        "Toyota Vios",
    )
    # Back with staff, with the next draft ready, and the free-space check ran again.
    assert read.status == statuses.AI_DRAFT_READY
    draft = current_draft(read)
    assert (draft.trigger, draft.instruction) == ("reply", "acknowledge")
    # The stored check, and the new draft's own look at free spaces.
    assert len(parking.calls) == checks_before + 2
    assert read.availability is not None and read.availability.trigger == "details_updated"


def test_a_reply_that_answers_one_of_two_gets_a_shorter_follow_up(
    session: Session, account, wired, parking
) -> None:
    first = first_message("partial", TWO_MISSING_EMAIL)
    # Not the sender's own vehicle, and no owner named: the owner and their email are asked.
    wired.items += [analysed(vehicle_owner_text=None, owner_is_sender=False), {"body": ASK}]
    request_id = ingest(session, account, first)
    read = service.get_request(session, account.tenant_id, request_id)
    assert read.details_missing == ["vehicle_owner", "owner_email", "plate"]
    both = replies.missing_details(["vehicle_owner", "owner_email", "plate"], "en")
    assert f"reply to this email with:\n{both}\n\nKind regards" in (current_draft(read).body or "")
    drafting.mark_details_requested(session, account.tenant_id, request_id, actor="staff-1")

    wired.items += [
        analysed(vehicle_model_text=None, plate_text="51A-123.45", owner_is_sender=False),
        {"body": FOLLOW_UP},
    ]
    service.ingest(session, account, reply_to(first, 1, "Plate 51A-123.45."))

    read = service.get_request(session, account.tenant_id, request_id)
    # Still missing details: the follow-up asks only for those.
    assert read.details_missing == ["vehicle_owner", "owner_email"]
    draft = current_draft(read)
    assert (draft.trigger, draft.instruction) == ("reply", "ask_remaining_details")
    assert "still needs" in draft_call(wired)
    body = draft.body or ""
    owner = replies.missing_details(["vehicle_owner", "owner_email"], "en")
    assert f"BeBee still needs:\n{owner}\n\nKind regards" in body
    # Staff send the follow-up: the request waits in Needs info again.
    read = drafting.mark_details_requested(session, account.tenant_id, request_id, actor="staff-1")
    assert read.status == statuses.NEEDS_INFO


def test_a_language_switch_after_the_reply_does_not_ask_again(
    session: Session, account, wired, parking
) -> None:
    first = first_message("switch", NO_PLATE_EMAIL)
    wired.items += [analysed(), {"body": ASK}]
    request_id = ingest(session, account, first)
    # The customer sends the plate before staff send the question.
    wired.items += [analysed(plate_text="51A-123.45"), {"body": ACK}]
    service.ingest(session, account, reply_to(first, 1, "Plate 51A-123.45, Toyota Vios."))

    vi_ack = (
        "Kính gửi Quý khách,\n\n{{free_spaces}}\n\nBộ phận quản lý bãi xe sẽ kiểm tra và phản "
        "hồi sớm."
        "\n\nTrân trọng,\nBan quản lý bãi xe BeBee"
    )
    wired.items += [{"body": vi_ack}]
    read = drafting.switch_language(
        session,
        account.tenant_id,
        request_id,
        language="vi",
        actor="staff-1",
        settings=SETTINGS,
        transport=wired,
    )
    assert current_draft(read).instruction == "acknowledge"


def test_a_start_date_of_tomorrow_shows_staff_a_warning(
    session: Session, account, wired, parking
) -> None:
    email = NO_PLATE_EMAIL.replace("15/12/2026", "24/11/2026")
    wired.items += [analysed(start_date_text="24/11/2026"), {"body": ASK}]
    request_id = ingest(session, account, first_message("soon", email))
    read = service.get_request(session, account.tenant_id, request_id)
    assert read.extracted is not None and read.extracted.start_date_too_soon
    # Not moved: the date is the customer's.
    assert read.extracted.start_date is not None
    assert read.extracted.start_date.value == date(2026, 11, 24)


# API


def test_details_requested_through_the_api(client: TestClient, add_member) -> None:
    tenant_id = uuid.uuid4()
    with Session(client.app.state.engine) as session:
        set_tenant(session, tenant_id)
        account = service.create_channel_account(
            session,
            tenant_id,
            channel="email",
            external_id=f"parking-{tenant_id.hex[:6]}@bebee.example",
            display_name="Parking",
            secret_ref=None,
            actor="system",
        )
        add_member(session, tenant_id, "Tenant Co", CUSTOMER)
        request_id = ingest(session, account, first_message("api", NO_PLATE_EMAIL))
        labelling.label_request(
            session,
            tenant_id,
            request_id,
            settings=SETTINGS,
            transport=FixedTransport(analysed()),
        )
        drafting.draft_request(
            session,
            tenant_id,
            request_id,
            settings=SETTINGS,
            transport=FixedTransport({"body": ASK}),
        )
    headers = {"X-Tenant-Id": str(tenant_id)}
    url = f"/api/v1/requests/{request_id}/details-requested"

    response = client.post(url, headers=headers)
    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["status"], body["details_missing"]) == ("needs_info", ["plate"])
    # Already waiting: refused.
    assert client.post(url, headers=headers).status_code == 422


def test_a_corrected_plate_does_not_keep_the_earlier_brand_and_model() -> None:
    """DC-84: the model may have come from Directory for the first plate; a reply with
    another plate and no model asks for the model again. The same plate written another
    way keeps it."""
    first = check(
        output(plate_text="51A-999.01", vehicle_model_text="Hyundai Accent"),
        "Change to 51A-999.01, a Hyundai Accent.",
        TODAY,
    )
    corrected = check(output(plate_text="51A-999.10"), "Sorry, the plate is 51A-999.10.", TODAY)
    merged = merge(first, corrected, "change_vehicle", TODAY)
    assert merged.plate is not None and merged.plate.normalized == "51A99910"
    assert merged.vehicle_model is None
    assert "vehicle_model" in missing_required(merged, "change_vehicle")
    again = check(output(plate_text="51A 999 01"), "The plate is 51A 999 01.", TODAY)
    assert merge(first, again, "change_vehicle", TODAY).vehicle_model == "Hyundai Accent"
