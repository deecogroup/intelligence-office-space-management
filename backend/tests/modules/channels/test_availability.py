"""US-05 (#46): check for a free space first.

Parking's own tests cover which spaces count as free (bounded and later allocations,
disabled spaces, inactive zones). These tests cover the Channels side: when the check
runs, what is stored on the request, and the question when the vehicle type is missing.
"""

import uuid
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from deeco.core.config import Settings
from deeco.core.exceptions import BusinessRuleError
from deeco.modules.channels import availability, drafting, events, labelling, service
from deeco.modules.channels.mock_llm import FixedTransport
from deeco.modules.channels.models import RequestAvailabilityCheck
from deeco.modules.channels.schemas import ChannelMessage
from deeco.modules.parking.schemas import Availability, SpaceCandidate, VehicleType

from .conftest import T0

SETTINGS = Settings(_env_file=None, anthropic_api_key="test-key")

CAR_EMAIL = (
    "Hello, I would like a car space for my Toyota Vios, plate 51A-123.45, from 15/12/2026. "
    "Owner: Jane Doe."
)
NO_TYPE_EMAIL = (
    "Hello, I would like a parking space for my Toyota Vios, plate 51A-123.45, from "
    "15/12/2026. Owner: Jane Doe."
)

ACK = (
    "Dear customer,\n\nThank you for request {{request_number}}. BeBee staff will check it "
    "and reply soon.\n\nKind regards,\nBeBee Parking"
)
# US-06: the question carries the list code writes of what is missing.
ASK = (
    "Dear customer,\n\nThank you for request {{request_number}}. Please reply with these "
    "details:\n{{missing_details}}\n\nKind regards,\nBeBee Parking"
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
        "plate_text": "51A-123.45",
        "start_date_text": "15/12/2026",
        "end_date_text": None,
        "relative_start_date": None,
        "relative_end_date": None,
        "notice_number": None,
        "missing_fields": [],
        "unclear": False,
    }
    return {**base, **fields}


class FakeParking:
    """Stands in for `parking.service.check_availability` and records each call."""

    def __init__(self, free: int) -> None:
        self.free = free
        self.calls: list[tuple[VehicleType, date]] = []

    def __call__(self, session, tenant_id, vehicle_type, start_date, **kw) -> Availability:
        self.calls.append((vehicle_type, start_date))
        candidates = [
            SpaceCandidate(space_id=uuid.uuid4(), zone_id=uuid.uuid4(), zone_name="C1", number=n)
            for n in ("01", "02", "03")[: self.free]
        ]
        return Availability(
            vehicle_type=vehicle_type,
            start_date=start_date,
            free_count=self.free,
            candidates=candidates,
            # One microsecond per call: two checks never share a time, even on a clock
            # with a coarse tick (Windows), so "the latest check" is always defined.
            checked_at=datetime.now(UTC) + timedelta(microseconds=len(self.calls)),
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
def checked() -> Iterator[list[events.AvailabilityChecked]]:
    seen: list = []
    events.subscribe(events.AvailabilityChecked, seen.append)
    yield seen
    events.unsubscribe(events.AvailabilityChecked, seen.append)


def fake_parking(monkeypatch: pytest.MonkeyPatch, free: int) -> FakeParking:
    fake = FakeParking(free)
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


def ingest(session: Session, account, message: ChannelMessage) -> uuid.UUID:
    request_id = service.ingest(session, account, message).request_id
    assert request_id is not None
    return request_id


def checks(session: Session, request_id: uuid.UUID) -> list[RequestAvailabilityCheck]:
    return list(
        session.scalars(
            select(RequestAvailabilityCheck)
            .where(RequestAvailabilityCheck.request_id == request_id)
            .order_by(RequestAvailabilityCheck.checked_at)
        )
    )


def draft_call(transport: FixedTransport) -> str:
    calls = [c for c in transport.calls if c["tool_choice"]["name"] == "write_reply"]
    return calls[-1]["messages"][0]["content"]


# Free and full


def test_free_car_spaces_are_recorded_with_candidates(
    session: Session, account, wired, checked, monkeypatch
) -> None:
    fake = fake_parking(monkeypatch, free=2)
    wired.items += [analysed(), {"body": ACK}]
    request_id = ingest(session, account, first_message("free", CAR_EMAIL))

    assert fake.calls == [(VehicleType.CAR, date(2026, 12, 15))]
    read = service.get_request(session, account.tenant_id, request_id)
    assert read.availability is not None
    assert read.availability_pending is None
    result = read.availability
    assert (result.vehicle_type, result.free_count) == ("car", 2)
    assert (result.start_date, result.start_date_source) == (date(2026, 12, 15), "requested")
    assert result.trigger == "labelled"
    assert [c.number for c in result.candidates] == ["01", "02"]
    assert result.checked_at is not None
    assert [(e.request_id, e.free_count) for e in checked] == [(request_id, 2)]
    # The draft only acknowledges: the AI never states availability.
    [draft] = read.drafts
    assert draft.instruction == "acknowledge"
    assert "free" not in draft_call(wired).lower().split("task:")[1]


def test_full_scooter_zone_records_none_free(session: Session, account, wired, checked) -> None:
    # The real Parking query: this tenant has no scooter space at all, so none is free.
    wired.items += [analysed(vehicle_type="scooter", summary_en="Scooter space."), {"body": ACK}]
    email = CAR_EMAIL.replace("car", "scooter")
    request_id = ingest(session, account, first_message("full", email))

    [row] = checks(session, request_id)
    assert (row.vehicle_type, row.free_count, row.candidates) == ("scooter", 0, [])
    # US-08 (waitlist) starts from this event.
    [event] = checked
    assert (event.request_id, event.vehicle_type, event.free_count) == (request_id, "scooter", 0)


# Missing vehicle type


def test_missing_vehicle_type_asks_for_it_and_runs_no_check(
    session: Session, account, wired, checked, monkeypatch
) -> None:
    fake = fake_parking(monkeypatch, free=2)
    wired.items += [
        analysed(vehicle_type=None, summary_en="Parking space from 15 December."),
        {"body": ASK},
    ]
    request_id = ingest(session, account, first_message("ask", NO_TYPE_EMAIL))

    assert fake.calls == []
    assert checks(session, request_id) == []
    assert checked == []
    read = service.get_request(session, account.tenant_id, request_id)
    assert (read.availability, read.availability_pending) == (None, "vehicle_type")
    assert read.details_missing == ["vehicle_type"]
    [draft] = read.drafts
    assert draft.instruction == "ask_missing_details"
    assert "missing details: vehicle_type" in draft_call(wired)
    # Code writes the list: only the vehicle type is asked for.
    assert "- Car or scooter" in (draft.body or "")
    assert "Licence plate" not in (draft.body or "")


def test_the_check_runs_when_the_customer_gives_the_vehicle_type(
    session: Session, account, wired, monkeypatch
) -> None:
    fake = fake_parking(monkeypatch, free=1)
    first = first_message("answer", NO_TYPE_EMAIL)
    wired.items += [analysed(vehicle_type=None), {"body": ASK}]
    request_id = ingest(session, account, first)
    assert fake.calls == []

    # The reply is read again, then drafted again with nothing left to ask (US-06).
    wired.items += [analysed(start_date_text="15/12/2026"), {"body": ACK}]
    service.ingest(
        session,
        account,
        first.model_copy(
            update={
                "external_message_id": "answer-2",
                "is_reply": True,
                "received_at": T0 + timedelta(hours=1),
                "subject": "Re: Parking space",
                "body_text": "It is a car, plate 51A-123.45, from 15/12/2026.",
            }
        ),
    )

    assert fake.calls == [(VehicleType.CAR, date(2026, 12, 15))]
    read = service.get_request(session, account.tenant_id, request_id)
    assert read.availability_pending is None
    assert read.availability is not None
    assert (read.availability.trigger, read.availability.free_count) == ("details_updated", 1)
    current = next(d for d in read.drafts if d.status == "current")
    assert (current.trigger, current.instruction) == ("reply", "acknowledge")
    # Drafting again no longer asks for the vehicle type.
    wired.items += [{"body": ACK}]
    redrafted = drafting.redraft(
        session,
        account.tenant_id,
        request_id,
        actor="staff-1",
        settings=SETTINGS,
        transport=wired,
    )
    current = next(d for d in redrafted.drafts if d.status == "current")
    assert current.instruction == "acknowledge"


# Start date


@pytest.mark.parametrize(
    "fields",
    [
        {"start_date_text": None},
        # Day and month could be swapped: staff decide, the check does not guess.
        {"start_date_text": "03/04/2027"},
    ],
)
def test_without_a_readable_start_date_the_earliest_card_date_is_used(
    session: Session, account, engine, monkeypatch, fields
) -> None:
    fake = fake_parking(monkeypatch, free=1)
    transport = FixedTransport(analysed(**fields))
    body = CAR_EMAIL.replace("15/12/2026", fields["start_date_text"] or "next month")
    request_id = ingest(session, account, first_message(f"start-{uuid.uuid4().hex}", body))
    labelling.label_request(
        session, account.tenant_id, request_id, settings=SETTINGS, transport=transport
    )

    row = availability.check_request(
        session, account.tenant_id, request_id, today=date(2026, 11, 24)
    )
    assert row is not None
    # Parking: a card is registered one day before the start date.
    assert (row.start_date, row.start_date_source) == (date(2026, 11, 25), "earliest")
    assert fake.calls == [(VehicleType.CAR, date(2026, 11, 25))]


# Which requests are checked


def test_other_request_types_are_not_checked(session: Session, account, wired, monkeypatch) -> None:
    fake = fake_parking(monkeypatch, free=2)
    wired.items += [
        analysed(type="card_replacement", summary_en="Lost card.", start_date_text=None),
        {"body": ACK},
    ]
    request_id = ingest(session, account, first_message("other", "I lost my card for a car."))
    assert fake.calls == []
    read = service.get_request(session, account.tenant_id, request_id)
    assert (read.availability, read.availability_pending) == (None, None)
    with pytest.raises(BusinessRuleError):
        availability.check_again(session, account.tenant_id, request_id, actor="staff-1")


def test_staff_can_check_again_and_the_latest_check_is_shown(
    session: Session, account, wired, monkeypatch
) -> None:
    fake = fake_parking(monkeypatch, free=2)
    wired.items += [analysed(), {"body": ACK}]
    request_id = ingest(session, account, first_message("again", CAR_EMAIL))

    fake.free = 0
    read = availability.check_again(session, account.tenant_id, request_id, actor="staff-1")
    assert read.availability is not None
    assert (read.availability.trigger, read.availability.free_count) == ("staff", 0)
    assert read.availability.created_by == "staff-1"
    assert [r.free_count for r in checks(session, request_id)] == [2, 0]


def test_staff_check_without_a_vehicle_type_is_refused(
    session: Session, account, wired, monkeypatch
) -> None:
    fake_parking(monkeypatch, free=2)
    wired.items += [analysed(vehicle_type=None), {"body": ASK}]
    request_id = ingest(session, account, first_message("refused", NO_TYPE_EMAIL))
    with pytest.raises(BusinessRuleError, match="vehicle type"):
        availability.check_again(session, account.tenant_id, request_id, actor="staff-1")
