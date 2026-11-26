"""Details to confirm: code checks what the customer wrote (the plate against the Vietnamese
format, the brand against a list, dates that read both ways) and the draft asks the customer
to check what looks wrong. The AI only places the list; code writes it, in both languages.
A value the customer kept after being asked is never asked about again."""

import pytest
from sqlalchemy.orm import Session

from deeco.modules.channels import drafting, replies, service, statuses, vehicles
from deeco.modules.channels.analysis import check, merge
from deeco.modules.channels.replies import DraftOutput

# Shared helpers and fixtures of the US-06 tests (same email flow).
from . import test_missing_details as us06
from .test_missing_details import (
    ACK,
    TODAY,
    analysed,
    current_draft,
    draft_call,
    first_message,
    ingest,
    output,
    reply_to,
)

wired = us06.wired
parking = us06.parking

GOOD = dict(plate_text="51A-123.45", vehicle_model_text="Toyota Vios")
EMAIL = "Car space for my Toyata Vioz, plate 51-ABC-1, owner Jane Doe, from 15/12/2026."
SOURCE = EMAIL + " Toyota Vios 51A-123.45 03/04/2027"

CONFIRM = (
    "Dear customer,\n\nThank you for request {{request_number}}. Some details need checking "
    "before we go on. Please check them and reply to this email:\n{{details_to_confirm}}"
    "\n\nKind regards,\nBeBee Parking"
)


def extracted(**fields):
    return check(output(**fields), SOURCE, TODAY)


# The brand list


@pytest.mark.parametrize(
    "text",
    [
        "Toyota Vios",
        "toyota",
        "xe Honda Lead",
        "SH 125i",
        "Vision",
        "Mercedes-Benz C200",
        "Land Rover Defender",
        "VinFast VF8",
        "Mazda 3",
        "Mazda3",
        "Hyundai Grand i10",
        "Xe máy Yamaha Exciter",
    ],
)
def test_known_brands_and_models_are_recognised(text: str) -> None:
    assert vehicles.brand_recognised(text)


@pytest.mark.parametrize("text", ["Toyata", "Huyndai Acent", "Xyz 3000"])
def test_misspelt_or_unknown_brands_are_not(text: str) -> None:
    assert not vehicles.brand_recognised(text)


# What is flagged


def test_good_details_need_no_check() -> None:
    assert extracted(**GOOD).to_confirm == []


def test_a_plate_outside_the_format_and_an_unknown_brand_are_flagged() -> None:
    found = extracted(plate_text="51-ABC-1", vehicle_model_text="Toyata Vioz")
    assert found.plate is not None and not found.plate.verified
    assert found.to_confirm == ["plate", "vehicle_model"]
    assert found.missing_fields == []


def test_a_date_that_reads_both_ways_is_flagged() -> None:
    found = extracted(**GOOD, start_date_text="03/04/2027")
    assert found.start_date is not None and found.start_date.ambiguous
    assert found.to_confirm == ["start_date"]


def test_only_details_the_type_uses_are_flagged() -> None:
    # A plate in a fee dispute is not asked about.
    found = extracted(type="fee_dispute", plate_text="51-ABC-1", notice_number=None)
    assert found.plate is not None and not found.plate.verified
    assert found.to_confirm == []


def test_a_value_kept_after_the_question_is_not_asked_again() -> None:
    first = extracted(plate_text="51-ABC-1", vehicle_model_text="Toyota Vios")
    assert first.to_confirm == ["plate"]
    # The customer answers without changing the plate: it stands.
    reply = extracted(plate_text=None, vehicle_model_text=None, vehicle_owner_text=None)
    after = merge(first, reply, "new_space", TODAY)
    assert after.to_confirm == []
    assert after.confirm_asked == {"plate": "51ABC1"}
    # And on any later reply too.
    assert merge(after, reply, "new_space", TODAY).to_confirm == []


def test_a_new_doubtful_value_is_asked_about() -> None:
    first = extracted(plate_text="51-ABC-1", vehicle_model_text="Toyota Vios")
    reply = extracted(plate_text="51A-123.45", vehicle_model_text="Toyata Vioz")
    after = merge(first, reply, "new_space", TODAY)
    assert after.to_confirm == ["vehicle_model"]


# The list code writes


def test_the_list_names_each_value_in_both_languages() -> None:
    found = extracted(
        plate_text="51-ABC-1", vehicle_model_text="Toyata Vioz", start_date_text="03/04/2027"
    )
    english = replies.details_to_confirm(found, "en")
    assert english.splitlines() == [
        '- Licence plate "51-ABC-1": this does not look like a Vietnamese plate number. '
        "Please check it.",
        '- Brand and model "Toyata Vioz": we do not recognise this brand. '
        "Please check the spelling.",
        '- Start date "03/04/2027": this can be read as 3 April 2027 or 4 March 2027. '
        "Please confirm the date.",
    ]
    vietnamese = replies.details_to_confirm(found, "vi")
    assert 'Biển số "51-ABC-1"' in vietnamese
    assert "ngày 3 tháng 4 năm 2027 hoặc ngày 4 tháng 3 năm 2027" in vietnamese
    assert len(vietnamese.splitlines()) == 3


def test_the_instruction_follows_what_needs_checking() -> None:
    doubtful = extracted(plate_text="51-ABC-1", vehicle_model_text="Toyota Vios")
    assert replies.instruction_for("new_space", doubtful) == "ask_to_confirm_details"
    assert replies.confirms("ask_to_confirm_details", doubtful)
    assert replies.required_placeholders("ask_to_confirm_details", True) == ["details_to_confirm"]
    # Missing details first; the check rides along on the same email.
    both = extracted(plate_text="51-ABC-1", vehicle_model_text=None)
    assert replies.instruction_for("new_space", both) == "ask_missing_details"
    assert replies.confirms("ask_missing_details", both)
    assert "{{details_to_confirm}}" in replies.instruction_text("ask_missing_details", True)
    assert replies.required_placeholders("ask_missing_details", True) == [
        "missing_details",
        "details_to_confirm",
    ]
    assert replies.instruction_for("new_space", extracted(**GOOD)) == "acknowledge"


def test_a_draft_without_the_list_fails_validation() -> None:
    context = {"placeholders": ["details_to_confirm"], "required": ["details_to_confirm"]}
    with pytest.raises(ValueError, match="missing placeholders"):
        DraftOutput.model_validate({"body": "Dear customer, please check."}, context=context)


# End to end: the draft, sending it, the reply


def test_the_draft_asks_to_check_the_plate_and_brand(
    session: Session, account, wired, parking
) -> None:
    wired.items += [
        analysed(plate_text="51-ABC-1", vehicle_model_text="Toyata Vioz"),
        {"body": CONFIRM},
    ]
    request_id = ingest(session, account, first_message("confirm", EMAIL))

    read = service.get_request(session, account.tenant_id, request_id)
    assert read.extracted is not None and read.extracted.to_confirm == ["plate", "vehicle_model"]
    draft = current_draft(read)
    assert draft.instruction == "ask_to_confirm_details"
    sent_to_model = draft_call(wired)
    assert "details to check: plate, vehicle_model" in sent_to_model
    # The model gets the placeholder name, never the values.
    assert "51-ABC-1" not in sent_to_model and "Toyata" not in sent_to_model
    body = draft.body or ""
    assert '- Licence plate "51-ABC-1"' in body
    assert '- Brand and model "Toyata Vioz"' in body

    # Sending it waits for the customer, and the kept answer is not asked about again.
    drafting.mark_details_requested(session, account.tenant_id, request_id, actor="staff-1")
    assert service.get_request(session, account.tenant_id, request_id).status == (
        statuses.NEEDS_INFO
    )
    wired.items += [
        analysed(plate_text=None, vehicle_model_text=None, vehicle_owner_text=None),
        {"body": ACK},
    ]
    first = first_message("confirm", EMAIL)
    service.ingest(session, account, reply_to(first, 1, "Yes, those are right."))
    read = service.get_request(session, account.tenant_id, request_id)
    assert read.extracted is not None and read.extracted.to_confirm == []
    assert (current_draft(read).trigger, current_draft(read).instruction) == (
        "reply",
        "acknowledge",
    )


def test_details_stored_before_this_change_still_read() -> None:
    from deeco.modules.channels.analysis import Extracted

    old = Extracted.model_validate(
        {
            "vehicle_type": "car",
            "plate": None,
            "start_date": None,
            "end_date": None,
            "notice_number": None,
            "missing_fields": [],
            "unclear": False,
            "not_found": [],
        }
    )
    assert (old.to_confirm, old.confirm_asked) == ([], {})
    assert replies.details_to_confirm(old, "en") == ""
