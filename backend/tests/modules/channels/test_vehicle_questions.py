"""DC-51: a change reply asks which vehicle, or for the new vehicle, by itself.

Change vehicle, Adjust space and Cancel space emails go through ingest, labelling and
drafting (rule-based mock AI) on the sample data: Acme holds four spaces (C1-001 51A-123.45
Anh, C1-002 51G-678.90 Bình, S1-001 59-B1 234.56 Giang, S1-004 59-E4 567.89 Linh). Code decides
what the reply asks; the draft is then an ask, sent like any other (DC-41).
"""

import uuid
from collections.abc import Iterator
from datetime import date, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from deeco.core.config import Settings
from deeco.core.tenancy import set_tenant
from deeco.modules.channels import (
    analysis,
    auto_reply,
    drafting,
    labelling,
    owners,
    replies,
    service,
    statuses,
)
from deeco.modules.channels.adapters.fake import FakeMailbox
from deeco.modules.channels.analysis import DateValue, Extracted, PlateValue
from deeco.modules.channels.mock_llm import MockTransport
from deeco.modules.channels.models import ReplyDraft, RequestMessage
from deeco.modules.channels.schemas import ChannelMessage
from deeco.modules.channels.vehicle_questions import (
    NEW_VEHICLE,
    NO_SPACE,
    match_vehicle,
    match_vehicles,
    which_vehicle,
)
from deeco.modules.directory import service as directory
from deeco.modules.directory.schemas import VehicleCreate
from deeco.modules.parking import seed as parking_seed
from deeco.modules.parking import service as parking
from deeco.modules.parking.models import Space
from deeco.modules.parking.schemas import AllocationCreate

from .conftest import T0

BEBEE = parking_seed.BEBEE_TENANT_ID
SETTINGS = Settings(_env_file=None, anthropic_api_key="test-key", auto_send_ai_replies=False)


@pytest.fixture
def bebee(engine: Engine) -> Iterator[Session]:
    """The sample data, a mailbox, and labelling and drafting with the rule-based mock."""
    with Session(engine) as session:
        parking_seed.seed(session)
    with Session(engine) as session:
        set_tenant(session, BEBEE)
        account = service.create_channel_account(
            session,
            BEBEE,
            channel="email",
            external_id="parking@bebee.example",
            display_name="BeBee parking",
            secret_ref=None,
            actor="system",
        )
    transport = MockTransport()
    stops = [
        labelling.register(engine, SETTINGS, transport=transport),
        drafting.register(engine, SETTINGS, transport=transport),
    ]
    with Session(engine) as session:
        set_tenant(session, BEBEE)
        session.info["account"] = account
        yield session
    for stop in stops:
        stop()


_n = iter(range(1, 1000))


def email(
    session: Session, body: str, subject: str = "Yêu cầu", sender: str = "anh@acme.example"
) -> ReplyDraft:
    """Ingest one email (from Anh, Acme's administrator, unless `sender` says otherwise) and
    return its current draft."""
    n = next(_n)
    message = ChannelMessage(
        channel="email",
        external_message_id=f"vq-{n}",
        external_thread_id=f"vq-thread-{n}",
        direction="in",
        sender_external_id=sender,
        sender_name=sender.split("@")[0].title(),
        received_at=T0,
        subject=subject,
        body_text=body,
    )
    request_id = service.ingest(session, session.info["account"], message).request_id
    assert request_id is not None
    session.expire_all()
    draft = session.scalar(
        select(ReplyDraft).where(
            ReplyDraft.request_id == request_id, ReplyDraft.status.in_(("current", "sent"))
        )
    )
    assert draft is not None
    return draft


def test_cancel_naming_a_plate_asks_nothing(bebee: Session) -> None:
    draft = email(bebee, "Chào BQL, hủy chỗ gửi xe biển 51A-123.45 từ ngày 31/12/2026.")
    assert draft.instruction == replies.DEFAULT_INSTRUCTION


def test_cancel_naming_no_vehicle_asks_which_one(bebee: Session) -> None:
    draft = email(bebee, "Chào BQL, công ty muốn hủy một chỗ gửi xe từ ngày 31/12/2026.")
    assert draft.instruction in replies.ASK_INSTRUCTIONS
    assert which_vehicle("cancel", "vi") in draft.body
    assert draft.body.count(which_vehicle("cancel", "vi")) == 1


def test_english_change_naming_no_vehicle_asks_in_english(bebee: Session) -> None:
    draft = email(
        bebee,
        "Hello, please change our vehicle to a Honda SH, plate 59-K2 333.44, from 01/12/2026.",
        subject="Change vehicle",
    )
    assert draft.instruction in replies.ASK_INSTRUCTIONS
    assert which_vehicle("vehicle", "en") in draft.body


def test_change_naming_the_owner_asks_no_vehicle_question(bebee: Session) -> None:
    draft = email(
        bebee,
        "Chào BQL, đổi xe ô tô sang Toyota Vios biển 51K-222.33 từ ngày 01/12/2026.\n"
        "Chủ xe: Trần Thị Bình",
    )
    assert which_vehicle("vehicle", "vi") not in draft.body
    assert draft.instruction == replies.DEFAULT_INSTRUCTION


def test_a_member_with_one_space_is_not_asked_which_vehicle(bebee: Session) -> None:
    """DC-84: Giang (a member) holds one space, S1-001, and names only the new plate."""
    draft = email(
        bebee,
        "Chào BeBee, em đổi xe máy sang Honda Lead biển 59-K1 777.88 từ ngày 01/12/2026.",
        subject="Đổi xe",
        sender="giang@acme.example",
    )
    assert which_vehicle("vehicle", "vi") not in draft.body
    assert draft.instruction == replies.DEFAULT_INSTRUCTION


def test_a_plate_already_in_directory_takes_its_brand_and_model(bebee: Session) -> None:
    """DC-84: 51A-999.01 is Acme's Hyundai Accent (Em's); the email gives only the plate.
    A plate of another company (Lotus's 59-C2 345.67) is not looked at."""
    acme = directory.find_member_by_email(bebee, BEBEE, "anh@acme.example")
    assert acme is not None

    def read(plate_text: str) -> Extracted:
        normalized = directory.normalize_plate(plate_text)
        plate = PlateValue(text=plate_text, normalized=normalized, verified=True)
        start = DateValue(text="01/12/2026", value=date(2026, 12, 1), source="text")
        bare = Extracted(
            vehicle_type=None,
            plate=plate,
            start_date=start,
            end_date=None,
            notice_number=None,
            missing_fields=[],
            unclear=False,
            not_found=[],
        )
        return analysis.for_type(bare, "change_vehicle")

    asked = read("51A-999.01")
    assert "vehicle_model" in asked.missing_fields
    filled = owners.fill_from_directory(bebee, BEBEE, acme.company.id, asked, "change_vehicle")
    assert filled.vehicle_model == "Hyundai Accent"
    assert "vehicle_model" not in filled.missing_fields

    other = read("59-C2 345.67")
    kept = owners.fill_from_directory(bebee, BEBEE, acme.company.id, other, "change_vehicle")
    assert kept.vehicle_model is None and "vehicle_model" in kept.missing_fields


def test_adjust_to_another_type_asks_for_the_new_vehicle(bebee: Session) -> None:
    """Bình's car moves to a scooter space and she has no scooter in Directory."""
    draft = email(
        bebee, "Chào BQL, điều chỉnh chỗ của xe 51G-678.90 sang chỗ xe máy từ ngày 17/12/2026."
    )
    assert draft.instruction in replies.ASK_INSTRUCTIONS
    assert NEW_VEHICLE["scooter"]["vi"] in draft.body
    assert which_vehicle("adjust", "vi") not in draft.body


def test_adjust_within_the_same_type_asks_nothing(bebee: Session) -> None:
    draft = email(
        bebee, "Chào BQL, điều chỉnh chỗ của xe 51G-678.90 sang chỗ ô tô khác từ 17/12/2026."
    )
    assert NEW_VEHICLE["car"]["vi"] not in draft.body
    assert draft.instruction == replies.DEFAULT_INSTRUCTION


def test_cancel_naming_two_plates_asks_nothing(bebee: Session) -> None:
    draft = email(
        bebee,
        "Chào BQL, hủy chỗ gửi xe của 2 xe sau từ ngày 31/12/2026:\n- 51A-123.45\n- 59-B1 234.56",
    )
    assert which_vehicle("cancel", "vi") not in draft.body
    assert draft.instruction == replies.DEFAULT_INSTRUCTION


def _add_unparked_vehicle(session: Session, plate: str = "59G2-129.97") -> None:
    """Anh's scooter in Directory, with no space."""
    directory.create_vehicle(
        session,
        BEBEE,
        VehicleCreate(
            member_id=parking_seed.seed_id(BEBEE, "member:anh"),
            plate=plate,
            vehicle_type="scooter",
            brand_model="Honda Vision",
        ),
        "test",
    )


def test_cancel_naming_a_plate_without_a_space_says_so(bebee: Session) -> None:
    """DC-53: the plate is in Directory but holds no space; the reply does not ask "which
    vehicle" again, it says that plate has no space and asks for the one that does."""
    _add_unparked_vehicle(bebee)
    draft = email(bebee, "Chào BQL, hủy chỗ gửi xe biển 59G2 129.97 từ ngày 31/12/2026.")
    assert draft.instruction in replies.ASK_INSTRUCTIONS
    assert which_vehicle("cancel", "vi") not in draft.body
    assert NO_SPACE["cancel"]["vi"].format(plates="**59G2-129.97**") in draft.body


def test_a_member_naming_a_plate_without_a_space_is_told_not_given_their_own(
    bebee: Session,
) -> None:
    """Giang (a member) holds one space, but names another plate of Acme's with none: the
    email names a vehicle, so their own space is not assumed (DC-84 applies to no plate)."""
    _add_unparked_vehicle(bebee)
    draft = email(
        bebee,
        "Chào BQL, hủy chỗ gửi xe biển 59G2-129.97 từ ngày 31/12/2026.",
        sender="giang@acme.example",
    )
    assert NO_SPACE["cancel"]["vi"].format(plates="**59G2-129.97**") in draft.body


def test_cancel_naming_another_company_plate_asks_which_one(bebee: Session) -> None:
    """A plate in no Directory vehicle of the company is not told about."""
    draft = email(bebee, "Chào BQL, hủy chỗ gửi xe biển 59G2-999.11 từ ngày 31/12/2026.")
    assert which_vehicle("cancel", "vi") in draft.body


def test_change_naming_a_plate_without_a_space_asks_which_one(bebee: Session) -> None:
    """Change vehicle: a Directory plate with no space may be the new vehicle."""
    _add_unparked_vehicle(bebee)
    draft = email(
        bebee,
        "Chào BQL, đổi xe sang Honda Vision biển 59G2-129.97 từ ngày 01/12/2026.",
        subject="Đổi xe",
    )
    assert which_vehicle("vehicle", "vi") in draft.body
    assert "59G2-129.97**" not in draft.body


def row(plate: str, owner: str, space: str | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        allocation_id=uuid.uuid4(), plate=plate, member_name=owner, space_number=space
    )


ROWS = [
    row("51A-123.45", "Nguyễn Văn Anh"),
    row("51G-678.90", "Trần Thị Bình"),
    row("59-B1 234.56", "Đặng Hoàng Giang"),
]


def test_match_by_plate_written_any_way() -> None:
    assert match_vehicle(ROWS, ["thay cho xe 59 B1 23456"], None) is ROWS[2]


def test_match_by_owner_name_without_accents() -> None:
    assert match_vehicle(ROWS, ["move the space of Tran Thi Binh please"], None) is ROWS[1]


def test_the_newest_email_wins() -> None:
    # Newest first, as `questions` reads them.
    texts = ["sorry, I meant 51G-678.90", "it is 51A-123.45"]
    assert match_vehicle(ROWS, texts, None) is ROWS[1]


def test_two_vehicles_named_is_no_match() -> None:
    assert match_vehicle(ROWS, ["51A-123.45 and 51G-678.90"], None) is None


def test_every_plate_named_is_found_in_the_order_written() -> None:
    assert match_vehicles(ROWS, ["hủy 59-B1 234.56 và 51A-123.45"], None) == [ROWS[2], ROWS[0]]


def test_an_owner_with_two_vehicles_is_not_a_match() -> None:
    rows = [*ROWS, row("51K-999.88", "Trần Thị Bình")]
    assert match_vehicles(rows, ["xe của Trần Thị Bình và Đặng Hoàng Giang"], None) == [ROWS[2]]


def test_the_senders_one_space_is_meant_when_none_is_named() -> None:
    """DC-84: given a member sender, their one space; with two, still no match."""
    giang = uuid.uuid4()
    rows = [SimpleNamespace(**vars(r), member_id=uuid.uuid4()) for r in ROWS[:2]]
    rows.append(SimpleNamespace(**vars(ROWS[2]), member_id=giang))
    texts = ["đổi xe sang 59-K1 777.88"]
    assert match_vehicles(rows, texts, None, sender_member_id=giang) == [rows[2]]
    assert match_vehicles(rows, texts, None) == []
    second = SimpleNamespace(
        allocation_id=uuid.uuid4(), plate="59-K1 111.22", member_name="Giang", member_id=giang
    )
    assert match_vehicles([*rows, second], texts, None, sender_member_id=giang) == []
    # An email that names someone else who holds two spaces does not mean the sender's.
    binh_two = SimpleNamespace(
        allocation_id=uuid.uuid4(),
        plate="51G-111.22",
        member_name="Trần Thị Bình",
        member_id=rows[1].member_id,
    )
    naming = ["đổi xe của chị Trần Thị Bình sang 59-K1 777.88"]
    assert match_vehicles([*rows, binh_two], naming, None, sender_member_id=giang) == []


def test_match_by_space_number_written_any_way() -> None:
    """#87: the space number, as written ("C1-002", "c1 002", "C1002"), finds its vehicle."""
    rows = [
        row("51A-123.45", "Nguyễn Văn Anh", "C1-001"),
        row("51D-444.55", "Nguyễn Văn Anh", "C2-001"),
        row("59-B1 234.56", "Đặng Hoàng Giang", "B01-S-0001"),
    ]
    for text in ("đổi xe ở chỗ C2-001 sang 51K-222.33", "space c2 001 please", "chỗ C2001"):
        assert match_vehicles(rows, [text], None) == [rows[1]], text
    assert match_vehicles(rows, ["switch my space B01-S-0001"], None) == [rows[2]]
    # Not inside a longer word or plate; a plate written in the same email comes first.
    assert match_vehicles(rows, ["xe 51C2-0199"], None) == []
    assert match_vehicles(rows, ["chỗ C2-001 và xe 59-B1 234.56"], None) == [rows[2], rows[1]]


def test_space_numbers_that_differ_only_by_a_dash() -> None:
    """Staging has B01-S0001 and B01-S-0001: the one written exactly wins; "B01S0001" could
    be either, so neither is taken."""
    rows = [
        row("51M-233.95", "Di Truong", "B01-S0001"),
        row("43F1-169.75", "Vy Phan", "B01-S-0001"),
        row("59X1-777.09", "Vy Phan", "VY-01"),
    ]
    assert match_vehicles(rows, ["đổi xe ở chỗ B01-S-0001"], None) == [rows[1]]
    assert match_vehicles(rows, ["đổi xe ở chỗ b01-s0001"], None) == [rows[0]]
    assert match_vehicles(rows, ["đổi xe ở chỗ B01S0001"], None) == []
    # Spaced like only one of them: that one.
    assert match_vehicles(rows, ["đổi xe ở chỗ B01 S 0001"], None) == [rows[1]]
    assert match_vehicles(rows, ["chỗ B01-S-0001 và VY-01"], None) == [rows[1], rows[2]]


def test_a_plain_space_number_is_not_looked_for() -> None:
    """A number with no letter ("12") would match dates and amounts."""
    rows = [row("51A-123.45", "Anh", "12"), row("51G-678.90", "Bình", "13")]
    assert match_vehicles(rows, ["từ ngày 12/12"], None) == []


def test_the_question_leaves_out_the_owner_when_one_person_holds_several(
    bebee: Session,
) -> None:
    """#87: Anh holds C1-001 and a second space, so a name would not say which: the question
    asks for the plate or the space number only."""
    anh = directory.find_member_by_email(bebee, BEBEE, "anh@acme.example")
    assert anh is not None
    car = directory.create_vehicle(
        bebee,
        BEBEE,
        VehicleCreate(member_id=anh.id, plate="51D-444.55", vehicle_type="car"),
        "staff",
    )
    space = bebee.scalar(select(Space).where(Space.tenant_id == BEBEE, Space.number == "C1-005"))
    assert space is not None
    parking.create_allocation(
        bebee,
        BEBEE,
        AllocationCreate(
            vehicle_id=car.id,
            space_id=space.id,
            start_date=parking.tenant_today() - timedelta(days=10),
            issue_card=False,
            confirm_short_notice=True,
        ),
        "staff",
    )
    bebee.commit()
    draft = email(bebee, "Chào BQL, công ty muốn hủy một chỗ gửi xe từ ngày 31/12/2026.")
    assert which_vehicle("cancel", "vi", with_owner=False) in draft.body
    assert "họ và tên chủ phương tiện" not in draft.body


def test_the_question_never_asks_for_the_space_number() -> None:
    # DC-98: code numbers the spaces, so customers rarely know theirs.
    for kind in ("vehicle", "adjust", "cancel"):
        for with_owner in (True, False):
            vi = which_vehicle(kind, "vi", with_owner=with_owner)
            en = which_vehicle(kind, "en", with_owner=with_owner)
            assert "**biển số xe hiện đang đăng ký**" in vi
            assert "**current license plate number**" in en
            assert "số chỗ" not in vi
            assert "space number" not in en
        assert "owner" not in which_vehicle(kind, "en", with_owner=False)


def test_the_only_vehicle_needs_no_naming() -> None:
    assert match_vehicle(ROWS[:1], ["please cancel"], None) is ROWS[0]


def test_the_question_goes_out_and_the_customer_answer_completes_the_request(
    bebee: Session, engine: Engine
) -> None:
    """The whole round trip: the first reply asks which vehicle and is sent by itself
    (DC-41); the customer answers in the same thread with the plate parked now; the next
    reply asks nothing more and the vehicle is found from that answer."""
    mailbox = FakeMailbox()
    stop = auto_reply.register(
        engine, lambda acct: mailbox, Settings(_env_file=None, anthropic_api_key="test-key")
    )
    try:
        first = email(
            bebee,
            "Chào BQL, công ty đổi xe sang Honda SH biển 59-K2 333.44 từ ngày 01/12/2026.",
            subject="Đổi xe",
        )
        assert first.instruction in replies.ASK_INSTRUCTIONS
        assert len(mailbox.sent) == 1
        asked = mailbox.sent[0][2]
        assert which_vehicle("vehicle", "vi").replace("**", "") in _plain_text(asked.body)
        request = service.get_request(bebee, BEBEE, first.request_id)
        assert request.status == statuses.NEEDS_INFO

        # The customer answers in the same thread with the full details.
        n = first_thread(bebee, first.request_id)
        answer = service.ingest(
            bebee,
            bebee.info["account"],
            ChannelMessage(
                channel="email",
                external_message_id=f"{n}-answer",
                external_thread_id=n,
                direction="in",
                sender_external_id="anh@acme.example",
                sender_name="Anh",
                received_at=T0 + timedelta(hours=1),
                subject="Re: Đổi xe",
                body_text="Dạ, xe được thay là xe máy biển 59-B1 234.56, chủ xe Đặng Hoàng Giang.",
                is_reply=True,
            ),
        )
        assert answer.request_id == first.request_id
    finally:
        stop()

    bebee.expire_all()
    second = bebee.scalar(
        select(ReplyDraft).where(
            ReplyDraft.request_id == first.request_id, ReplyDraft.id != first.id
        )
    )
    assert second is not None and second.id != first.id
    assert second.instruction == replies.DEFAULT_INSTRUCTION
    assert which_vehicle("vehicle", "vi") not in (second.body or "")
    # The acknowledgement went out too: two emails in the thread, the request back with staff.
    assert len(mailbox.sent) == 2
    assert service.get_request(bebee, BEBEE, first.request_id).status == statuses.NEEDS_REVIEW


def first_thread(session: Session, request_id: uuid.UUID) -> str:
    thread = session.scalar(
        select(RequestMessage.external_thread_id).where(RequestMessage.request_id == request_id)
    )
    assert thread is not None
    return thread


def _plain_text(body: str) -> str:
    return body.replace("**", "")
