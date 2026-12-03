"""US-03 (#44): label the request type, store the AI result, relabel and export."""

import uuid
from collections.abc import Iterator

import anthropic
import httpx2
import pytest
from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from deeco.core.config import Settings
from deeco.core.exceptions import BusinessRuleError
from deeco.modules.channels import events, labelling, service, statuses
from deeco.modules.channels.mock_llm import FixedTransport
from deeco.modules.channels.models import LabelCorrection, LlmCall, RequestAiResult

SETTINGS = Settings(_env_file=None, anthropic_api_key="test-key")
_HTTP = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
TIMEOUT = anthropic.APITimeoutError(request=_HTTP)

SCOOTER = "Hello, I would like a parking space for my scooter, plate 59X1-123.45, from 15/12/2026."


def answer(**fields) -> dict:
    base = {
        "type": "new_space",
        "summary": "Asks for a scooter space from 15 December.",
        "summary_en": "Scooter space from 15 December.",
        "language": "en",
        "vehicle_type": "scooter",
        "plate_text": "59X1-123.45",
        "start_date_text": "15/12/2026",
        "end_date_text": None,
        "relative_start_date": None,
        "relative_end_date": None,
        "notice_number": None,
        "missing_fields": [],
        "unclear": False,
    }
    return {**base, **fields}


WEATHER = answer(
    type="other",
    summary="Talks about the weather.",
    summary_en="About the weather, not parking.",
    vehicle_type=None,
    plate_text=None,
    start_date_text=None,
)


@pytest.fixture
def seen() -> Iterator[list]:
    got: list = []
    kinds = (events.RequestLabelled, events.RequestNotLabelled, events.RequestRelabelled)
    for kind in kinds:
        events.subscribe(kind, got.append)
    yield got
    for kind in kinds:
        events.unsubscribe(kind, got.append)


@pytest.fixture
def wired(engine: Engine) -> Iterator[list]:
    """Labelling subscribed to ingest, with the answers queued in the returned list."""
    transport = FixedTransport()
    unsubscribe = labelling.register(engine, SETTINGS, transport=transport)
    yield transport.items
    unsubscribe()


def ingest(session: Session, account, make_message, **fields) -> uuid.UUID:
    result = service.ingest(session, account, make_message(**fields))
    assert result.request_id is not None
    return result.request_id


def results(session: Session, request_id: uuid.UUID) -> list[RequestAiResult]:
    return list(
        session.scalars(select(RequestAiResult).where(RequestAiResult.request_id == request_id))
    )


# Labelling after ingest


def test_english_scooter_email_is_labelled_new_space(
    session: Session, account, make_message, wired, seen
) -> None:
    wired.append(answer())
    request_id = ingest(session, account, make_message, subject="Scooter", body_text=SCOOTER)
    read = service.get_request(session, account.tenant_id, request_id)
    assert (read.type, read.type_source, read.language) == ("new_space", "ai", "en")
    assert read.status == statuses.NEW
    assert read.extracted is not None
    assert read.extracted.vehicle_type == "scooter"
    assert read.extracted.plate is not None and read.extracted.plate.normalized == "59X112345"
    assert read.extracted.start_date is not None
    assert read.extracted.start_date.value.isoformat() == "2026-12-15"
    assert read.summary_en == "Scooter space from 15 December."
    [event] = seen
    assert isinstance(event, events.RequestLabelled) and event.type == "new_space"


def test_ai_result_is_stored_per_message_with_model_and_version(
    session: Session, account, make_message, wired
) -> None:
    wired.append(answer())
    request_id = ingest(session, account, make_message, body_text=SCOOTER)
    [row] = results(session, request_id)
    read = service.get_request(session, account.tenant_id, request_id)
    assert row.message_id == read.messages[0].id
    assert (row.status, row.trigger, row.type) == ("ok", "ingest", "new_space")
    assert row.prompt_version == "analyze_request.v5"
    assert row.model
    # The model's own answer, before the checks, and the checked details.
    assert row.output["plate_text"] == "59X1-123.45"
    assert row.extracted["plate"]["normalized"] == "59X112345"
    assert [r.id for r in read.ai_results] == [row.id]
    [call] = session.scalars(select(LlmCall).where(LlmCall.request_id == request_id))
    assert call.status == "ok"


def test_email_about_the_weather_is_other_and_the_request_exists(
    session: Session, account, make_message, wired
) -> None:
    wired.append(WEATHER)
    request_id = ingest(session, account, make_message, body_text="Heavy rain today, stay safe!")
    read = service.get_request(session, account.tenant_id, request_id)
    assert read.type == "other" and read.status == statuses.NEW
    assert read.extracted is not None and read.extracted.missing_fields == []


def test_invalid_type_is_not_labelled_and_nothing_downstream_starts(
    session: Session, account, make_message, wired, seen
) -> None:
    wired.extend([answer(type="parking_please"), answer(type="parking_please")])
    request_id = ingest(session, account, make_message, body_text=SCOOTER)
    read = service.get_request(session, account.tenant_id, request_id)
    assert (read.status, read.status_reason, read.type) == (
        statuses.NOT_LABELLED,
        statuses.REASON_AI_INVALID,
        None,
    )
    assert read.extracted is None
    assert [type(e) for e in seen] == [events.RequestNotLabelled]
    [row] = results(session, request_id)
    assert (row.status, row.reason, row.error_type) == ("invalid", "ai_invalid", "schema")


def test_timeout_is_not_labelled_with_ai_timeout(
    session: Session, account, make_message, wired, seen, monkeypatch
) -> None:
    monkeypatch.setattr("deeco.modules.channels.llm.time.sleep", lambda s: None)
    wired.extend([TIMEOUT, TIMEOUT, TIMEOUT])
    request_id = ingest(session, account, make_message, body_text=SCOOTER)
    read = service.get_request(session, account.tenant_id, request_id)
    assert (read.status, read.status_reason) == (statuses.NOT_LABELLED, statuses.REASON_AI_TIMEOUT)
    assert seen[0].reason == "ai_timeout"
    [row] = results(session, request_id)
    assert (row.status, row.error_type) == ("error", "timeout")


def test_email_without_text_is_not_sent_to_the_ai(
    session: Session, account, make_message, wired
) -> None:
    request_id = ingest(session, account, make_message, body_text="")
    read = service.get_request(session, account.tenant_id, request_id)
    assert read.status == statuses.NO_TEXT and read.type is None
    assert results(session, request_id) == []


def test_a_failing_label_never_blocks_ingest(session: Session, account, make_message) -> None:
    # Missing key: llm.py gives up at once; the request is stored and waits for staff.
    unsubscribe = labelling.register(session.get_bind(), Settings(_env_file=None))
    try:
        request_id = ingest(session, account, make_message, body_text=SCOOTER)
    finally:
        unsubscribe()
    read = service.get_request(session, account.tenant_id, request_id)
    assert read.status == statuses.NOT_LABELLED


def test_labelling_uses_the_latest_customer_message_and_the_thread(
    session: Session, account
) -> None:
    from deeco.modules.channels.schemas import ChannelMessage

    from .conftest import T0

    first = ChannelMessage(
        channel="email",
        external_message_id="lab-1",
        external_thread_id="lab-thread",
        direction="in",
        sender_external_id="customer@tenant-co.example",
        received_at=T0,
        subject="Đăng ký chỗ xe máy",
        body_text="Đăng ký chỗ xe máy từ ngày 18/12/2026 giúp mình.",
    )
    request_id = service.ingest(session, account, first).request_id
    reply = first.model_copy(
        update={
            "external_message_id": "lab-2",
            "is_reply": True,
            "received_at": T0.replace(hour=9),
            "body_text": "Biển số là 59-X1 987.65 nhé.",
        }
    )
    service.ingest(session, account, reply)
    transport = FixedTransport(
        answer(language="vi", plate_text="59-X1 987.65", start_date_text="18/12/2026")
    )
    outcome = labelling.label_request(
        session, account.tenant_id, request_id, settings=SETTINGS, transport=transport
    )
    assert outcome == "labelled"
    content = transport.calls[0]["messages"][0]["content"]
    assert "59-X1 987.65" in content.split("<email>")[1]
    assert "18/12/2026" in content.split("<thread>")[1].split("</thread>")[0]
    read = service.get_request(session, account.tenant_id, request_id)
    assert read.extracted.plate.normalized == "59X198765"
    assert read.extracted.start_date.value.isoformat() == "2026-12-18"


def test_labelling_twice_is_skipped(session: Session, account, make_message, wired) -> None:
    wired.append(answer())
    request_id = ingest(session, account, make_message, body_text=SCOOTER)
    again = labelling.label_request(
        session, account.tenant_id, request_id, settings=SETTINGS, transport=FixedTransport()
    )
    assert again == "skipped"
    assert len(results(session, request_id)) == 1


# Retry


def test_staff_retry_labels_a_not_labelled_request(
    session: Session, account, make_message, wired, seen
) -> None:
    wired.extend([answer(type="x"), answer(type="x")])
    request_id = ingest(session, account, make_message, body_text=SCOOTER)
    read = labelling.retry_labelling(
        session,
        account.tenant_id,
        request_id,
        actor="staff-1",
        settings=SETTINGS,
        transport=FixedTransport(answer()),
    )
    assert (read.status, read.type) == (statuses.NEW, "new_space")
    assert read.history[-1].reason == statuses.REASON_LABEL_RETRIED
    assert [r.trigger for r in read.ai_results] == ["retry", "ingest"]
    assert isinstance(seen[-1], events.RequestLabelled)


def test_retry_only_for_not_labelled(session: Session, account, make_message, wired) -> None:
    wired.append(answer())
    request_id = ingest(session, account, make_message, body_text=SCOOTER)
    with pytest.raises(BusinessRuleError):
        labelling.retry_labelling(
            session, account.tenant_id, request_id, actor="staff-1", settings=SETTINGS
        )


# Relabel


def _relabel(session, account, request_id, to_type="fee_dispute", transport=None, **kwargs):
    return labelling.relabel_request(
        session,
        account.tenant_id,
        request_id,
        to_type=to_type,
        reason=kwargs.pop("reason", "Customer disputes the November notice."),
        actor="staff-1",
        settings=SETTINGS,
        transport=transport or FixedTransport(answer()),
        **kwargs,
    )


def test_relabel_is_logged_keeps_the_old_label_and_reextracts(
    session: Session, account, make_message, wired, seen
) -> None:
    body = "Notice TB-2026-0042 charges my scooter twice. Plate 59X1-123.45."
    wired.append(answer(start_date_text=None))
    request_id = ingest(session, account, make_message, body_text=body)
    transport = FixedTransport(
        answer(type="new_space", start_date_text=None, notice_number="TB-2026-0042")
    )
    read = _relabel(session, account, request_id, transport=transport)

    assert (read.type, read.type_source) == ("fee_dispute", "staff")
    [correction] = read.corrections
    assert (correction.from_type, correction.from_source, correction.to_type) == (
        "new_space",
        "ai",
        "fee_dispute",
    )
    assert correction.created_by == "staff-1"
    # Extraction ran again for the new type; the model's own label is ignored.
    assert "set its type to fee_dispute" in transport.calls[0]["messages"][0]["content"]
    assert read.extracted.notice_number == "TB-2026-0042"
    assert read.extracted.missing_fields == []
    assert [r.trigger for r in read.ai_results] == ["relabel", "ingest"]
    # The run is stored under the staff type; the model's own answer is kept as returned.
    assert read.ai_results[0].type == "fee_dispute"
    assert session.get(RequestAiResult, read.ai_results[0].id).output["type"] == "new_space"
    assert isinstance(seen[-1], events.RequestRelabelled)
    row = session.get(LabelCorrection, correction.id)
    assert row.ai_result_id == read.ai_results[1].id


def test_relabel_keeps_the_label_when_reextraction_fails(
    session: Session, account, make_message, wired, monkeypatch
) -> None:
    monkeypatch.setattr("deeco.modules.channels.llm.time.sleep", lambda s: None)
    wired.append(answer(start_date_text=None))
    request_id = ingest(session, account, make_message, body_text=SCOOTER)
    read = _relabel(
        session, account, request_id, transport=FixedTransport(TIMEOUT, TIMEOUT, TIMEOUT)
    )
    assert read.type == "fee_dispute" and read.status == statuses.NEW
    # Details found before stay; missing fields follow the new type.
    assert read.extracted.plate.normalized == "59X112345"
    assert read.extracted.missing_fields == ["notice_number"]
    assert read.ai_results[0].status == "error"


def test_staff_set_the_type_of_a_not_labelled_request(
    session: Session, account, make_message, wired
) -> None:
    wired.extend([answer(type="x"), answer(type="x")])
    request_id = ingest(session, account, make_message, body_text=SCOOTER)
    read = _relabel(
        session, account, request_id, to_type="new_space", transport=FixedTransport(answer())
    )
    assert (read.status, read.type, read.type_source) == (statuses.NEW, "new_space", "staff")
    assert read.history[-1].reason == statuses.REASON_STAFF_LABELLED
    [correction] = read.corrections
    assert correction.from_type is None


def test_relabel_rules(session: Session, account, make_message, wired) -> None:
    wired.append(answer())
    request_id = ingest(session, account, make_message, body_text=SCOOTER)
    with pytest.raises(BusinessRuleError):
        _relabel(session, account, request_id, to_type="new_space")
    with pytest.raises(BusinessRuleError):
        _relabel(session, account, request_id, reason="  ")
    with pytest.raises(BusinessRuleError):
        _relabel(session, account, request_id, to_type="parking")


# Export to the AI test set


def test_relabel_appears_in_the_test_set_export(
    session: Session, account, make_message, wired
) -> None:
    import importlib.util
    from pathlib import Path

    wired.append(answer(start_date_text=None))
    body = "Notice TB-2026-0042 charges my scooter twice. Plate 59X1-123.45."
    request_id = ingest(session, account, make_message, subject="Fee", body_text=body)
    _relabel(
        session,
        account,
        request_id,
        to_type="fee_dispute",
        transport=FixedTransport(answer(start_date_text=None, notice_number="TB-2026-0042")),
    )
    read = service.get_request(session, account.tenant_id, request_id)

    [case] = labelling.export_label_corrections(session, account.tenant_id)
    assert case["id"] == f"staff-correction-{read.request_number}"
    assert case["source"] == "staff_correction"
    assert case["body"] == body and case["subject"] == "Fee"
    assert case["expected"]["type"] == "fee_dispute"
    assert case["expected"]["notice_number"] == "TB-2026-0042"
    assert case["expected"]["plate"] == "59X112345"
    assert "Customer disputes" in case["notes"]
    assert "Mask" in case["review"]

    path = Path(__file__).parents[2] / "ai" / "run.py"
    spec = importlib.util.spec_from_file_location("ai_run_for_export", path)
    runner = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(runner)
    # The exported case is in the test set format and passes once masked.
    assert runner.validate_case(case) == []


def test_export_has_one_case_per_request_with_the_latest_label(
    session: Session, account, make_message, wired
) -> None:
    wired.append(answer())
    request_id = ingest(session, account, make_message, body_text=SCOOTER)
    _relabel(
        session, account, request_id, to_type="fee_dispute", transport=FixedTransport(answer())
    )
    _relabel(
        session,
        account,
        request_id,
        to_type="adjust_space",
        reason="Wrong again.",
        transport=FixedTransport(answer()),
    )
    [case] = labelling.export_label_corrections(session, account.tenant_id)
    assert case["expected"]["type"] == "adjust_space"
    read = service.get_request(session, account.tenant_id, request_id)
    assert [c.to_type for c in read.corrections] == ["fee_dispute", "adjust_space"]
