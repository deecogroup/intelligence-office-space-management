"""US-04 (#45): reply in the customer's language, and let staff switch it."""

import base64
import email
import uuid
from collections.abc import Iterator
from datetime import date, timedelta
from email import policy

import pytest
from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from deeco.core.config import Settings
from deeco.core.exceptions import BusinessRuleError
from deeco.modules.channels import drafting, labelling, llm, replies, service, statuses
from deeco.modules.channels.adapters.gmail import build_reply_raw
from deeco.modules.channels.mock_llm import FixedTransport, MockTransport
from deeco.modules.channels.models import LlmCall, ReplyDraft, RequestAiResult
from deeco.modules.channels.schemas import ChannelMessage
from deeco.modules.parking.schemas import SpaceUse

from .conftest import T0

SETTINGS = Settings(_env_file=None, anthropic_api_key="test-key")

VI_EMAIL = (
    "Chào BQL, mình muốn đăng ký chỗ gửi xe máy Honda Vision biển số 59X1-123.45 từ ngày "
    "15/12/2026, chủ xe Nguyễn Văn An, email chủ xe an.nguyen@tenant-co.example."
)
EN_EMAIL = (
    "Hello, I would like a scooter space for my Honda Vision, plate 59X1-123.45, from "
    "15/12/2026. Owner: Nguyễn Văn An."
)
FR_EMAIL = (
    "Bonjour, je voudrais une place pour mon scooter Honda Vision 59X1-123.45 à partir du "
    "15/12/2026. Propriétaire : Nguyễn Văn An."
)

VI_DRAFT = (
    "Kính gửi Quý khách,\n\nChúng tôi đã nhận được yêu cầu đăng ký chỗ "
    "{{vehicle_type}} cho xe biển số {{plate}} từ ngày {{start_date}}.\n\n{{free_spaces}}\n\n"
    "Bộ phận quản lý bãi xe sẽ kiểm tra và phản hồi sớm.\n\nTrân trọng,\nBan quản lý bãi xe BeBee"
)
EN_DRAFT = (
    "Dear customer,\n\nThank you for your request: a {{vehicle_type}} space for "
    "plate {{plate}} from {{start_date}}.\n\n{{free_spaces}}\n\nBeBee staff will check it and "
    "reply soon.\n\nKind regards,\nBeBee Parking"
)


def analysed(language: str, **fields) -> dict:
    base = {
        "type": "new_space",
        "summary": "Đăng ký chỗ xe máy." if language == "vi" else "Asks for a scooter space.",
        "summary_en": "Scooter space from 15 December.",
        "language": language,
        "vehicle_type": "scooter",
        "vehicle_owner_text": "Nguyễn Văn An",
        "vehicle_model_text": "Honda Vision",
        "plate_text": "59X1-123.45",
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


def drafted(body: str) -> dict:
    return {"body": body}


@pytest.fixture
def wired(engine: Engine) -> Iterator[FixedTransport]:
    """Labelling and drafting subscribed to ingest, sharing one queue of answers."""
    transport = FixedTransport()
    stops = [
        labelling.register(engine, SETTINGS, transport=transport),
        drafting.register(engine, SETTINGS, transport=transport),
    ]
    yield transport
    for stop in stops:
        stop()


def ingest(session: Session, account, make_message, **fields) -> uuid.UUID:
    result = service.ingest(session, account, make_message(**fields))
    assert result.request_id is not None
    return result.request_id


def drafts(session: Session, request_id: uuid.UUID) -> list[ReplyDraft]:
    return list(
        session.scalars(
            select(ReplyDraft)
            .where(ReplyDraft.request_id == request_id)
            .order_by(ReplyDraft.created_at, ReplyDraft.id)
        )
    )


def draft_call(transport: FixedTransport, index: int = -1) -> str:
    calls = [c for c in transport.calls if c["tool_choice"]["name"] == "write_reply"]
    return calls[index]["messages"][0]["content"]


# The draft follows the customer's language


def test_vietnamese_email_gets_a_vietnamese_draft(
    session: Session, account, make_message, wired
) -> None:
    wired.items += [analysed("vi"), drafted(VI_DRAFT)]
    request_id = ingest(session, account, make_message, subject="Đăng ký", body_text=VI_EMAIL)
    read = service.get_request(session, account.tenant_id, request_id)
    assert read.status == statuses.AI_DRAFT_READY
    [draft] = read.drafts
    assert (draft.language, draft.detected_language, draft.language_note) == ("vi", "vi", None)
    assert (draft.status, draft.trigger, draft.instruction) == ("current", "auto", "acknowledge")
    assert draft.prompt_version == "draft_reply.v3"
    assert draft.subject == "Re: Đăng ký"
    # Values are filled in by code from data, Vietnamese names for the vehicle type.
    assert "yêu cầu đăng ký chỗ xe máy cho xe biển số 59X1-123.45 từ ngày 15/12/2026" in (
        draft.body or ""
    )
    assert "<language>vi</language>" in draft_call(wired)
    assert "Write the reply in Vietnamese" in draft_call(wired)


def test_english_email_gets_an_english_draft(
    session: Session, account, make_message, wired
) -> None:
    wired.items += [analysed("en"), drafted(EN_DRAFT)]
    request_id = ingest(session, account, make_message, subject="Scooter", body_text=EN_EMAIL)
    [draft] = service.get_request(session, account.tenant_id, request_id).drafts
    assert (draft.language, draft.language_note) == ("en", None)
    assert "a scooter space for plate 59X1-123.45 from 15/12/2026" in (draft.body or "")
    assert "<language>en</language>" in draft_call(wired)


def test_french_email_gets_an_english_draft_and_a_note_to_staff(
    session: Session, account, make_message, wired
) -> None:
    wired.items += [analysed("other"), drafted(EN_DRAFT)]
    request_id = ingest(session, account, make_message, subject="Place", body_text=FR_EMAIL)
    [draft] = service.get_request(session, account.tenant_id, request_id).drafts
    assert draft.language == "en"
    assert draft.detected_language == "other"
    assert draft.language_note == replies.NOTE_LANGUAGE_NOT_SUPPORTED


def test_mixed_language_email_is_drafted_in_the_language_labelling_found(
    session: Session, account, make_message, wired
) -> None:
    mixed = (
        "Hi BQL, mình cần đăng ký parking cho xe máy Honda Vision 59X1-123.45 từ 15/12/2026 "
        "nhé, chủ xe Nguyễn Văn An, thanks!"
    )
    wired.items += [analysed("vi"), drafted(VI_DRAFT)]
    request_id = ingest(session, account, make_message, subject="Parking", body_text=mixed)
    [draft] = service.get_request(session, account.tenant_id, request_id).drafts
    assert draft.language == "vi"


def test_a_thread_that_switches_language_uses_the_latest_customer_email(
    session: Session, account, wired
) -> None:
    first = ChannelMessage(
        channel="email",
        external_message_id="mix-1",
        external_thread_id="mix-thread",
        direction="in",
        sender_external_id="customer@tenant-co.example",
        received_at=T0,
        subject="Scooter space",
        body_text=EN_EMAIL,
    )
    wired.items += [analysed("en"), drafted(EN_DRAFT)]
    request_id = service.ingest(session, account, first).request_id
    assert request_id is not None
    assert service.get_request(session, account.tenant_id, request_id).language == "en"

    reply = first.model_copy(
        update={
            "external_message_id": "mix-2",
            "is_reply": True,
            "received_at": T0 + timedelta(hours=1),
            "subject": "Re: Scooter space",
            "body_text": "Cho mình hỏi khi nào có kết quả ạ?",
        }
    )
    wired.items.append(analysed("vi"))
    service.ingest(session, account, reply)
    session.expire_all()
    read = service.get_request(session, account.tenant_id, request_id)
    # Read again for its type; the type and status are not changed by the reply.
    assert (read.language, read.type) == ("vi", "new_space")
    assert read.ai_results[0].trigger == "reply"

    # Staff draft again: the new draft is in the latest email's language.
    transport = FixedTransport(drafted(VI_DRAFT))
    read = drafting.redraft(
        session,
        account.tenant_id,
        request_id,
        actor="staff-1",
        settings=SETTINGS,
        transport=transport,
    )
    assert [(d.language, d.status) for d in read.drafts] == [("vi", "current"), ("en", "replaced")]
    assert "<language>vi</language>" in transport.calls[0]["messages"][0]["content"]


def test_after_a_failed_draft_staff_draft_in_the_customers_language(
    session: Session, account, make_message, wired
) -> None:
    wired.items += [analysed("vi"), {"bad": 1}, {"bad": 1}]
    request_id = ingest(session, account, make_message, body_text=VI_EMAIL)
    assert [d.status for d in drafts(session, request_id)] == ["failed"]
    read = drafting.redraft(
        session,
        account.tenant_id,
        request_id,
        actor="staff-1",
        settings=SETTINGS,
        transport=FixedTransport(drafted(VI_DRAFT)),
    )
    assert [(d.language, d.trigger, d.status) for d in read.drafts] == [
        ("vi", "staff", "current"),
        ("vi", "auto", "failed"),
    ]


# Staff switch the language


def _drafted_vi(session: Session, account, make_message, wired) -> uuid.UUID:
    wired.items += [analysed("vi"), drafted(VI_DRAFT)]
    return ingest(session, account, make_message, body_text=VI_EMAIL)


def test_switch_to_english_regenerates_and_keeps_the_earlier_text(
    session: Session, account, make_message, wired
) -> None:
    request_id = _drafted_vi(session, account, make_message, wired)
    [vi_draft] = drafts(session, request_id)
    vi_text = vi_draft.body

    transport = FixedTransport(drafted(EN_DRAFT))
    read = drafting.switch_language(
        session,
        account.tenant_id,
        request_id,
        language="en",
        actor="staff-1",
        settings=SETTINGS,
        transport=transport,
    )
    newest, earlier = read.drafts
    assert (newest.status, newest.language, newest.trigger) == ("current", "en", "language_switch")
    assert newest.created_by == "staff-1"
    assert (newest.body or "").startswith("Dear Member of Tenant Co - Tenant Co,")
    assert (earlier.status, earlier.language, earlier.body) == ("replaced", "vi", vi_text)
    assert earlier.replaced_at is not None
    assert read.status == statuses.AI_DRAFT_READY
    assert "<language>en</language>" in transport.calls[0]["messages"][0]["content"]


def test_switch_back_to_vietnamese_keeps_both_earlier_drafts(
    session: Session, account, make_message, wired
) -> None:
    request_id = _drafted_vi(session, account, make_message, wired)
    for language, body in (("en", EN_DRAFT), ("vi", VI_DRAFT)):
        read = drafting.switch_language(
            session,
            account.tenant_id,
            request_id,
            language=language,
            actor="staff-1",
            settings=SETTINGS,
            transport=FixedTransport(drafted(body)),
        )
    assert [(d.language, d.status) for d in read.drafts] == [
        ("vi", "current"),
        ("en", "replaced"),
        ("vi", "replaced"),
    ]


def test_switch_to_the_same_language_is_refused(
    session: Session, account, make_message, wired
) -> None:
    request_id = _drafted_vi(session, account, make_message, wired)
    with pytest.raises(BusinessRuleError):
        drafting.switch_language(
            session,
            account.tenant_id,
            request_id,
            language="vi",
            actor="staff-1",
            settings=SETTINGS,
            transport=FixedTransport(),
        )


def test_a_failed_switch_keeps_the_current_draft(
    session: Session, account, make_message, wired
) -> None:
    request_id = _drafted_vi(session, account, make_message, wired)
    bad = drafted("Dear customer, your plate 59X1-123.45 is noted. BeBee Parking")
    read = drafting.switch_language(
        session,
        account.tenant_id,
        request_id,
        language="en",
        actor="staff-1",
        settings=SETTINGS,
        transport=FixedTransport(bad, bad),
    )
    newest, current = read.drafts
    assert (newest.status, newest.reason, newest.body) == ("failed", "ai_invalid", None)
    assert (current.status, current.language) == ("current", "vi")


def test_only_vietnamese_and_english_drafts() -> None:
    from pydantic import ValidationError

    from deeco.modules.channels.schemas import DraftLanguageInput

    with pytest.raises(ValidationError):
        DraftLanguageInput(language="fr")  # type: ignore[arg-type]


# Values are copied from data, never written by the AI


def test_the_ai_sees_placeholder_names_but_no_values_or_customer_details(
    session: Session, account, make_message, wired
) -> None:
    request_id = _drafted_vi(session, account, make_message, wired)
    prompt = draft_call(wired)
    assert "{{plate}}" in prompt and "{{start_date}}" in prompt
    assert "59X1" not in prompt and "15/12/2026" not in prompt
    assert "customer@tenant-co.example" not in prompt
    calls = session.scalars(select(LlmCall).where(LlmCall.request_id == request_id)).all()
    assert sorted(c.task for c in calls) == ["analyze_request", "draft_reply"]


def test_a_number_written_by_the_ai_is_retried_then_fails(
    session: Session, account, make_message, wired
) -> None:
    written = drafted("Kính gửi Quý khách, chỗ của Quý khách từ ngày 15/12/2026. Trân trọng")
    wired.items += [analysed("vi"), written, written]
    request_id = ingest(session, account, make_message, body_text=VI_EMAIL)
    [failed] = drafts(session, request_id)
    assert (failed.status, failed.reason, failed.error_type) == ("failed", "ai_invalid", "schema")
    read = service.get_request(session, account.tenant_id, request_id)
    # No draft: the request stays new for staff.
    assert read.status == statuses.NEW


def test_a_number_on_the_first_answer_is_fixed_on_the_retry(
    session: Session, account, make_message, wired
) -> None:
    wired.items += [analysed("vi"), drafted("Ngày 15/12 nhé."), drafted(VI_DRAFT)]
    request_id = ingest(session, account, make_message, body_text=VI_EMAIL)
    [draft] = drafts(session, request_id)
    assert draft.status == "current"


@pytest.mark.parametrize(
    "body",
    [
        "Dear customer, your notice {{notice_number}} is noted.",  # not offered: no value
        "Dear customer, {{price}} is due.",  # not a placeholder at all
        "Dear customer, {{plate} is noted.",  # broken
        "   ",
    ],
)
def test_draft_output_rejects_bad_placeholders(body: str) -> None:
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        replies.DraftOutput.model_validate(
            {"body": body}, context={"placeholders": ["plate", "vehicle_type"]}
        )


def test_ambiguous_dates_are_not_offered_to_the_model() -> None:
    from deeco.modules.channels.analysis import DateValue, Extracted

    extracted = Extracted(
        vehicle_type="car",
        plate=None,
        start_date=DateValue(
            text="03/04",
            value=None,
            source=None,
            ambiguous=True,
            candidates=[date(2027, 4, 3), date(2027, 3, 4)],
        ),
        end_date=None,
        notice_number=None,
        missing_fields=[],
        unclear=False,
        not_found=[],
    )
    assert replies.facts_for(extracted, "vi") == {"vehicle_type": "ô tô"}


def test_vnd_amounts_are_formatted_by_code() -> None:
    assert replies.format_vnd(1_200_000, "vi") == "1.200.000 đ"
    assert replies.format_vnd(1_200_000, "en") == "VND 1,200,000"
    with pytest.raises(TypeError):
        replies.format_vnd(1.5, "en")  # type: ignore[arg-type]


# No draft where the AI must not draft


def test_no_draft_for_a_request_that_is_not_labelled(
    session: Session, account, make_message, wired
) -> None:
    wired.items += [{"type": "not_a_type"}, {"type": "not_a_type"}]
    request_id = ingest(session, account, make_message, body_text=VI_EMAIL)
    assert drafts(session, request_id) == []
    with pytest.raises(BusinessRuleError):
        drafting.redraft(
            session,
            account.tenant_id,
            request_id,
            actor="staff-1",
            settings=SETTINGS,
            transport=FixedTransport(),
        )


def test_no_draft_for_an_unknown_sender(session: Session, account, make_message) -> None:
    request_id = ingest(session, account, make_message, body_text=VI_EMAIL)
    labelling.label_request(
        session,
        account.tenant_id,
        request_id,
        settings=SETTINGS,
        transport=FixedTransport(analysed("vi")),
    )
    service.set_request_status(
        session,
        account.tenant_id,
        request_id,
        statuses.UNKNOWN_SENDER,
        "system",
        status_reason="no_member_match",
    )
    session.commit()
    assert (
        drafting.draft_request(
            session, account.tenant_id, request_id, settings=SETTINGS, transport=FixedTransport()
        )
        is None
    )


def test_an_automatic_draft_runs_once(session: Session, account, make_message, wired) -> None:
    request_id = _drafted_vi(session, account, make_message, wired)
    again = drafting.draft_request(
        session, account.tenant_id, request_id, settings=SETTINGS, transport=FixedTransport()
    )
    assert again is None
    assert len(drafts(session, request_id)) == 1


def test_the_mock_drafts_in_both_languages(session: Session, account, make_message) -> None:
    request_id = ingest(session, account, make_message, body_text=VI_EMAIL)
    labelling.label_request(
        session, account.tenant_id, request_id, settings=SETTINGS, transport=MockTransport()
    )
    named = "Member of Tenant Co - Tenant Co,"
    for language, greeting in (("vi", f"Kính gửi {named}"), ("en", f"Dear {named}")):
        row = drafting.draft_request(
            session,
            account.tenant_id,
            request_id,
            settings=SETTINGS,
            language=language,
            trigger="staff",
            transport=MockTransport(),
        )
        assert row is not None and row.status == "current"
        assert greeting in (row.body or "") and "59X1-123.45" in (row.body or "")


def test_reply_reread_failure_keeps_the_language(session: Session, account, wired) -> None:
    first = ChannelMessage(
        channel="email",
        external_message_id="keep-1",
        external_thread_id="keep-thread",
        direction="in",
        sender_external_id="customer@tenant-co.example",
        received_at=T0,
        subject="Đăng ký",
        body_text=VI_EMAIL,
    )
    wired.items += [analysed("vi"), drafted(VI_DRAFT)]
    request_id = service.ingest(session, account, first).request_id
    wired.items += [{"bad": 1}, {"bad": 1}]
    service.ingest(
        session,
        account,
        first.model_copy(
            update={
                "external_message_id": "keep-2",
                "is_reply": True,
                "received_at": T0 + timedelta(hours=1),
                "body_text": "Thanks, any update?",
            }
        ),
    )
    session.expire_all()
    read = service.get_request(session, account.tenant_id, request_id)
    assert read.language == "vi"
    rows = session.scalars(
        select(RequestAiResult).where(RequestAiResult.request_id == request_id)
    ).all()
    assert sorted((r.trigger, r.status) for r in rows) == [("ingest", "ok"), ("reply", "invalid")]


# Fixed templates for the two automatic emails


def test_waitlist_email_in_both_languages_says_only_the_position() -> None:
    vi = service.waitlist_email("vi", position=3, vehicle_type="scooter")
    en = service.waitlist_email("en", position=3, vehicle_type="scooter")
    assert vi.language == "vi" and "vị trí số 3" in vi.body and "xe máy" in vi.body
    assert "số 3" in vi.subject
    assert en.language == "en" and "number 3" in en.body and "scooter" in en.body
    for rendered in (vi, en):
        # No date is promised: the only number is the position.
        assert [c for c in rendered.body if c.isdigit()] == ["3"]


def test_space_held_email_has_the_space_type_and_deadline_only() -> None:
    vi = service.space_held_email("vi", vehicle_type="car", hold_until=date(2026, 12, 3))
    en = service.space_held_email("en", vehicle_type="car", hold_until=date(2026, 12, 3))
    assert "ô tô" in vi.body and "03/12/2026" in vi.body
    assert "car space" in en.body and "03/12/2026" in en.body


def test_automatic_emails_in_another_language_are_english() -> None:
    assert service.reply_language("other") == "en"
    assert service.reply_language(None) == "en"
    assert service.waitlist_email("other", position=1, vehicle_type="car").language == "en"


def test_templates_reject_bad_values() -> None:
    with pytest.raises(ValueError):
        service.waitlist_email("vi", position=0, vehicle_type="car")
    with pytest.raises(ValueError):
        service.space_held_email("vi", vehicle_type="truck", hold_until=date(2026, 12, 3))


# Diacritics survive the Gmail send


def test_vietnamese_diacritics_survive_the_mime_message() -> None:
    # A decomposed accent (e + combining marks) is sent as one character.
    body = "Kính gửi Quý khách,\n\nChúng tôi đã nhận được yêu cầu.\n\nTrân trọng,\nBan quản lý"
    decomposed = "Đăng ký chỗ đậu xe"
    raw = build_reply_raw(
        sender="parking@bebee.example",
        to="customer@tenant-co.example",
        subject=f"Re: {decomposed}",
        body=body,
        in_reply_to="abc@mail.example",
        references=["root@mail.example"],
    )
    parsed = email.message_from_bytes(base64.urlsafe_b64decode(raw), policy=policy.default)
    assert parsed["Subject"] == "Re: Đăng ký chỗ đậu xe"
    plain = parsed.get_body(preferencelist=("plain",))
    assert plain.get_content_charset() == "utf-8"
    # CRLF on the wire, as SMTP requires.
    assert plain.get_content().replace("\r\n", "\n").rstrip("\n") == body
    assert "Trân trọng,<br>Ban quản lý" in parsed.get_body(preferencelist=("html",)).get_content()
    assert parsed["In-Reply-To"] == "<abc@mail.example>"
    assert parsed["References"] == "<root@mail.example> <abc@mail.example>"
    # Seven-bit on the wire: nothing is lost to a gateway that drops eight-bit text.
    assert all(b < 128 for b in base64.urlsafe_b64decode(raw))


def test_draft_reply_refuses_other_languages() -> None:
    view = replies.ReplyView(
        request_type="other", summary_en=None, missing_fields=[], placeholders=[]
    )
    with pytest.raises(ValueError):
        llm.draft_reply(
            None,
            llm.LlmContext(tenant_id=uuid.uuid4()),
            view,
            facts={},
            language="fr",  # type: ignore[arg-type]
            instruction="x",
            settings=SETTINGS,
            transport=FixedTransport(),
        )


def test_the_draft_input_hides_the_summary_numbers() -> None:
    # The model copied "3 motorbike spaces" from the summary, which validation refuses.
    view = replies.ReplyView(
        request_type="new_space",
        summary_en="Customer wants 3 motorbike spaces and 2 car spaces (plate 51B1-129.97).",
        missing_fields=["plate"],
        placeholders=["plate"],
    )
    prompt = llm.build_draft_input(view, "en", "Thank the customer.")
    assert "summary: Customer wants [number] motorbike spaces and [number] car spaces" in prompt
    assert "51B1" not in prompt and " 3 " not in prompt


def _extracted(**fields):
    from deeco.modules.channels.analysis import Extracted

    base = {
        "vehicle_type": None,
        "plate": None,
        "start_date": None,
        "end_date": None,
        "notice_number": None,
        "missing_fields": [],
        "unclear": False,
        "not_found": [],
    }
    return Extracted.model_validate({**base, **fields})


def test_spaces_asked_is_one_several_or_unknown() -> None:
    # DC-71: code tells the model "space" or "spaces"; it never counts itself.
    assert replies.spaces_asked(None) == "unknown"
    assert replies.spaces_asked(_extracted()) == "unknown"
    assert replies.spaces_asked(_extracted(vehicle_type="car")) == "one"
    counts = [{"vehicle_type": "scooter", "count": 2, "text": "2 xe máy"}]
    assert replies.spaces_asked(_extracted(vehicle_counts=counts)) == "several"
    one_each = [
        {"vehicle_type": "car", "count": 1, "text": "1 car"},
        {"vehicle_type": "scooter", "count": 1, "text": "1 scooter"},
    ]
    assert replies.spaces_asked(_extracted(vehicle_counts=one_each)) == "several"
    # Several vehicles listed, none with a type yet.
    assert replies.spaces_asked(_extracted(vehicles=[{}, {}])) == "several"


def test_the_draft_input_says_how_many_spaces_were_asked_for() -> None:
    view = replies.view_for(
        "new_space",
        None,
        _extracted(vehicle_counts=[{"vehicle_type": "car", "count": 2, "text": "2 cars"}]),
        {},
    )
    assert view.spaces_asked == "several"
    prompt = llm.build_draft_input(view, "en", "Thank the customer.")
    assert "spaces asked for: several\n</request>" in prompt


def test_draft_output_rejects_the_hidden_number_mark() -> None:
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        replies.DraftOutput.model_validate(
            {"body": "Dear customer, we noted your [number] motorbike spaces."},
            context={"placeholders": [], "required": []},
        )


@pytest.mark.parametrize(
    ("found", "language", "start", "text"),
    [
        (
            [("car", 1, 4)],
            "en",
            date(2026, 12, 15),
            "**We currently have a car parking space available from 15/12/2026.**",
        ),
        ([("car", 1, 0)], "en", None, "**We currently have no car parking space available.**"),
        (
            [("scooter", 3, 5), ("car", 2, 1)],
            "en",
            None,
            "**We currently have parking spaces available for the 3 scooters.** **We currently "
            "have only 1 car parking space available, which is not enough for the 2 cars you "
            "requested.**",
        ),
        ([("car", 2, 0)], "en", None, "**We currently have no car parking spaces available.**"),
        (
            [("scooter", 3, 5), ("car", 2, 1)],
            "vi",
            date(2026, 12, 15),
            "**Hiện tại, bãi xe còn đủ 3 chỗ trống dành cho xe máy từ ngày 15/12/2026.** "
            "**Hiện tại, bãi xe chỉ còn 1 chỗ trống dành cho ô tô, chưa đáp ứng đủ 2 chỗ theo "
            "yêu cầu của Quý khách.**",
        ),
        (
            [("car", 1, 0)],
            "vi",
            None,
            "**Hiện tại, bãi xe không còn chỗ trống dành cho ô tô.**",
        ),
    ],
)
def test_the_free_space_sentence_says_enough_or_not_per_type(found, language, start, text):
    sentence = replies.availability_sentence(found, start, language)
    assert sentence.startswith(text + " ")
    # Never a promise: staff confirm (a plain note after the bold answer).
    assert sentence.endswith(
        "** Việc bố trí chỗ đỗ sẽ được Ban quản lý xác nhận sau khi xem xét và phê duyệt yêu cầu."
        if language == "vi"
        else "** Please note that all parking requests are subject to confirmation by BeBee staff."
    )


@pytest.mark.parametrize(
    ("found", "language", "text"),
    [
        (
            [("car", 1, 10, SpaceUse(limit=1, used=1, day=date(2026, 12, 1)))],
            "en",
            "**Under your company's lease, 1 car space is included and 1 is currently in use, so "
            "we are unable to register an additional car space at this time.**",
        ),
        (
            [("car", 1, 10, SpaceUse(limit=1, used=1, day=date(2026, 12, 1)))],
            "vi",
            "**Theo hợp đồng thuê, công ty Quý khách được sử dụng 1 chỗ ô tô và hiện đã sử dụng "
            "1 chỗ, vì vậy BeBee chưa thể đăng ký thêm chỗ ô tô cho Quý khách.**",
        ),
        (
            [("car", 3, 10, SpaceUse(limit=3, used=1, day=date(2026, 12, 1)))],
            "en",
            "**Under your company's lease, 3 car spaces are included and 1 is currently in use, "
            "so we can register only 2 more, which is not enough for the 3 cars you requested.**",
        ),
        (
            [("car", 3, 10, SpaceUse(limit=3, used=1, day=date(2026, 12, 1)))],
            "vi",
            "**Theo hợp đồng thuê, công ty Quý khách được sử dụng 3 chỗ ô tô và hiện đã sử dụng "
            "1 chỗ, vì vậy BeBee chỉ có thể đăng ký thêm 2 chỗ, chưa đáp ứng đủ 3 chỗ theo yêu "
            "cầu của Quý khách.**",
        ),
    ],
)
def test_a_full_lease_is_told_instead_of_the_free_spaces(found, language, text) -> None:
    sentence = replies.availability_sentence(found, None, language)
    assert sentence.startswith(text + " ")
    # The building's free spaces are not offered when the lease has no room.
    assert "10" not in sentence and "available" not in sentence
    assert "free" not in sentence and "còn chỗ trống" not in sentence


def test_a_lease_with_room_still_says_there_is_a_free_space() -> None:
    use = SpaceUse(limit=3, used=1, day=date(2026, 12, 1))
    sentence = replies.availability_sentence([("car", 1, 4, use)], None, "en")
    assert sentence.startswith("**We currently have a car parking space available.**")


def test_the_free_space_paragraph_comes_before_the_missing_details() -> None:
    from pydantic import ValidationError

    context = {
        "placeholders": ["free_spaces", "missing_details"],
        "required": replies.required_placeholders("ask_missing_details", free_spaces=True),
    }
    ok = "Thank you.\n\n{{free_spaces}}\n\nPlease send:\n{{missing_details}}"
    assert replies.DraftOutput.model_validate({"body": ok}, context=context).body == ok
    for body in (
        "Thank you. Please send:\n{{missing_details}}\n\n{{free_spaces}}",
        "Thank you.\n\n{{free_spaces}}\n\nPlease send:\n{{missing_details}}\n\n{{free_spaces}}",
        "Thank you. Please send:\n{{missing_details}}",
    ):
        with pytest.raises(ValidationError):
            replies.DraftOutput.model_validate({"body": body}, context=context)


def test_the_task_tells_the_model_where_the_free_space_paragraph_goes() -> None:
    assert replies.task_for("acknowledge", free_spaces=False) == replies.INSTRUCTIONS["acknowledge"]
    task = replies.task_for("ask_missing_details", free_spaces=True)
    assert task.endswith(replies.FREE_SPACES_TASK)
    assert "{{free_spaces}}" in task and "before {{missing_details}}" in task
    # The follow-up ask has no sentence confirming what was asked: the paragraph goes after
    # its opening sentence (the thanks), or the model left it out and the draft failed.
    follow_up = replies.task_for("ask_remaining_details", free_spaces=True)
    assert "opening sentence (the thanks" in follow_up
