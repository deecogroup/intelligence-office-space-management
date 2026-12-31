"""US-32 (#99): read the vehicle details in a customer's attached file and use them."""

import io
import uuid
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta

import pytest
from openpyxl import Workbook
from PIL import Image
from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from deeco.core.config import Settings
from deeco.modules.channels import (
    attachment_files,
    attachments,
    drafting,
    events,
    labelling,
    replies,
    service,
)
from deeco.modules.channels.adapters.fake import FakeMailbox
from deeco.modules.channels.mock_llm import FixedTransport, MockTransport, called_tool
from deeco.modules.channels.models import AttachmentScan, LlmCall, ReplyDraft
from deeco.modules.channels.schemas import Attachment

SETTINGS = Settings(_env_file=None, anthropic_api_key="test-key", auto_send_ai_replies=False)
TODAY = date(2026, 11, 23)
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

EMAIL = "Chào BQL, gửi kèm danh sách xe đăng ký gửi tháng, nhờ BQL xem giúp."


def analysed(**fields) -> dict:
    base = {
        "type": "new_space",
        "summary": "Đăng ký chỗ theo danh sách đính kèm.",
        "summary_en": "Registration from the attached list.",
        "language": "vi",
        "vehicle_type": None,
        "vehicle_owner_text": None,
        "vehicle_model_text": None,
        "plate_text": None,
        "start_date_text": None,
        "end_date_text": None,
        "relative_start_date": None,
        "relative_end_date": None,
        "notice_number": None,
        "missing_fields": [],
        "unclear": False,
    }
    return {**base, **fields}


def monthly_list() -> bytes:
    """BeBee's monthly list layout: title, header, numbered rows, a total row."""
    book = Workbook()
    sheet = book.active
    sheet.append(["DANH SÁCH ĐĂNG KÝ ĐẬU XE THÁNG 12/2026"])
    sheet.append([])
    sheet.append(
        [
            "STT",
            "Tên Cty",
            "Chủ xe",
            "Số xe",
            "Loại nhãn hiệu xe",
            "Xe 04 bánh",
            "Xe 02 bánh",
            "Ngày bắt đầu",
        ]
    )
    sheet.append(
        [
            1,
            "Tenant Co",
            "Nguyễn Văn An",
            "51K-123.45",
            "Toyota Vios",
            "x",
            None,
            datetime(2027, 1, 4),
        ]
    )
    sheet.append(
        [2, "Tenant Co", "Trần Thị Bình", "59X1-123.45", "Honda Vision", None, "x", "04/01/2027"]
    )
    sheet.append([3, None, None, None, None, None, None, None])
    sheet.append(["TỔNG", None, None, None, None, 1, 1, None])
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def png() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGBA", (40, 20), (255, 0, 0, 128)).save(buffer, format="PNG")
    return buffer.getvalue()


def files(*names_types: tuple[str, str]) -> list[Attachment]:
    return [
        Attachment(name=n, content_type=t, size=1000, provider_attachment_id=f"att-{i}")
        for i, (n, t) in enumerate(names_types)
    ]


class Answers(FixedTransport):
    """Given answers for reading, the rule-based mock for drafts (any valid draft will do)."""

    def create(self, **params):
        if called_tool(params) == "write_reply":
            self.calls.append(params)
            return MockTransport().create(**params)
        return super().create(**params)


@pytest.fixture
def mailbox() -> FakeMailbox:
    return FakeMailbox()


def ingest(session, account, make_message, mailbox, contents: dict[str, bytes], **fields):
    """Ingest an email with attachments, and put their bytes in the mailbox."""
    message = make_message(**fields)
    result = service.ingest(session, account, message)
    for i, attachment in enumerate(message.attachments):
        if attachment.name in contents:
            mailbox.files[(message.external_message_id, f"att-{i}")] = contents[attachment.name]
    return result


def scans(session: Session, request_id: uuid.UUID) -> list[AttachmentScan]:
    return list(
        session.scalars(
            select(AttachmentScan)
            .where(AttachmentScan.request_id == request_id)
            .order_by(AttachmentScan.attachment_index)
        )
    )


def scan(session, account, mailbox, message_id, transport=None) -> int:
    return attachments.scan_message(
        session,
        account.tenant_id,
        message_id,
        lambda acct: mailbox,
        settings=SETTINGS,
        transport=transport,
        today=TODAY,
    )


# Which files are read


def test_files_are_scanned_by_name_and_type() -> None:
    assert attachment_files.kind_of("Danh sach.XLSX", "application/octet-stream") == "spreadsheet"
    assert attachment_files.kind_of("scan.jpg", "image/jpeg") == "image"
    assert attachment_files.kind_of("list", "text/csv") == "csv"
    assert attachment_files.kind_of("papers.pdf", "") == "pdf"
    assert attachment_files.kind_of("notes.docx", "application/msword") is None
    assert attachment_files.kind_of("photo.heic", "image/heic") is None


def test_ingest_adds_a_pending_scan_per_readable_file(account, session, make_message) -> None:
    result = service.ingest(
        session,
        account,
        make_message(
            attachments=files(
                ("list.xlsx", XLSX), ("notes.docx", "application/msword"), ("car.png", "image/png")
            )
        ),
    )
    rows = scans(session, result.request_id)
    assert [(s.attachment_index, s.kind, s.status) for s in rows] == [
        (0, "spreadsheet", "pending"),
        (2, "image", "pending"),
    ]
    assert attachment_files.holds_reply(session, account.tenant_id, result.request_id)


def test_files_past_the_limit_are_not_read(account, session, make_message) -> None:
    attached = files(*[(f"car-{i}.png", "image/png") for i in range(7)])
    result = service.ingest(session, account, make_message(attachments=attached))
    statuses_ = [(s.status, s.reason) for s in scans(session, result.request_id)]
    assert statuses_[:5] == [("pending", None)] * 5
    assert statuses_[5:] == [("unreadable", "too_many_files")] * 2


# Reading lists


def test_the_monthly_list_is_read_by_code() -> None:
    rows, cut = attachments.read_table(monthly_list(), "spreadsheet")
    checked = [attachments.check_row(r, TODAY) for r in rows]
    assert cut == 0
    assert [
        (r["owner_name"], r["plate_normalized"], r["start_date"], r["brand"], r["vehicle_type"])
        for r in checked
    ] == [
        ("Nguyễn Văn An", "51K12345", "2027-01-04", "Toyota Vios", "car"),
        ("Trần Thị Bình", "59X112345", "2027-01-04", "Honda Vision", "scooter"),
    ]
    assert attachments.fields_found(checked) == ["owner_name", "plate", "start_date", "brand"]


def test_a_csv_in_english_with_semicolons_is_read() -> None:
    data = (
        b"Owner name;Plate number;Start date;Brand\n"
        b"Jane Doe;51K-123.45;2027-02-01;Mazda 3\n"
        b"John Roe;51K-999.99;;\n"
    )
    rows, _ = attachments.read_table(data, "csv")
    checked = [attachments.check_row(r, TODAY) for r in rows]
    assert [(r["owner_name"], r["plate"], r["start_date"], r["brand"]) for r in checked] == [
        ("Jane Doe", "51K-123.45", "2027-02-01", "Mazda 3"),
        ("John Roe", "51K-999.99", None, None),
    ]
    assert attachments.fields_found(checked) == ["owner_name", "plate", "start_date", "brand"]


def test_a_list_without_a_known_header_gives_no_rows() -> None:
    rows, _ = attachments.read_table(b"Name of guest,Room\nAn,101\n", "csv")
    assert rows == []


def test_code_flags_wrong_plates_and_dates() -> None:
    row = attachments.check_row(
        {"owner_name": "An", "plate": "ABC", "start_date": "31/02/2027", "brand": "Ô tô"}, TODAY
    )
    assert row is not None
    assert row["problems"] == ["plate_format", "date_invalid"]
    # A "brand" that only names the kind of vehicle is the type.
    assert (row["brand"], row["vehicle_type"]) == (None, "car")
    past = attachments.check_row({"plate": "51K-123.45", "start_date": "01/10/2026"}, TODAY)
    assert past is not None and past["problems"] == ["date_past"]
    assert attachments.check_row({"owner_name": None, "plate": " "}, TODAY) is None


# Scanning


def test_a_list_is_scanned_from_the_mailbox_without_the_ai(
    account, session, make_message, mailbox
) -> None:
    result = ingest(
        session,
        account,
        make_message,
        mailbox,
        {"list.xlsx": monthly_list()},
        body_text=EMAIL,
        attachments=files(("list.xlsx", XLSX)),
    )
    assert scan(session, account, mailbox, result.message_id) == 1
    [row] = scans(session, result.request_id)
    assert (row.status, len(row.rows), row.fields_found) == (
        "found",
        2,
        ["owner_name", "plate", "start_date", "brand"],
    )
    assert session.scalars(select(LlmCall)).all() == []


def test_an_image_is_read_by_the_ai_and_checked_by_code(
    account, session, make_message, mailbox
) -> None:
    result = ingest(
        session,
        account,
        make_message,
        mailbox,
        {"papers.png": png()},
        attachments=files(("papers.png", "image/png")),
    )
    transport = FixedTransport(
        {
            "rows": [
                {
                    "owner_name_text": "Nguyễn Văn An",
                    "plate_text": "51K-123.45",
                    "start_date_text": None,
                    "brand_text": "Toyota",
                    "vehicle_type": "car",
                }
            ]
        },
        tool_name="record_attachment",
    )
    scan(session, account, mailbox, result.message_id, transport)
    [row] = scans(session, result.request_id)
    assert row.status == "found"
    assert row.fields_found == ["owner_name", "plate", "brand"]
    assert row.rows[0]["plate_normalized"] == "51K12345"
    [call] = transport.calls
    blocks = call["messages"][0]["content"]
    assert blocks[0]["type"] == "image"
    assert blocks[0]["source"]["media_type"] == "image/jpeg"
    # The model sees the file only: no email text, no sender.
    assert "customer@" not in str(blocks[1])


def test_a_pdf_with_a_password_is_not_sent_to_the_ai(
    account, session, make_message, mailbox
) -> None:
    result = ingest(
        session,
        account,
        make_message,
        mailbox,
        {"papers.pdf": b"%PDF-1.7\n1 0 obj << /Encrypt 2 0 R >> endobj"},
        attachments=files(("papers.pdf", "application/pdf")),
    )
    scan(session, account, mailbox, result.message_id, FixedTransport())
    [row] = scans(session, result.request_id)
    assert (row.status, row.reason) == ("unreadable", "password")
    assert not attachment_files.holds_reply(session, account.tenant_id, result.request_id)


def test_an_old_excel_file_is_not_downloaded(account, session, make_message, mailbox) -> None:
    result = ingest(
        session,
        account,
        make_message,
        mailbox,
        {},
        attachments=files(("list.xls", "application/vnd.ms-excel")),
    )
    scan(session, account, mailbox, result.message_id)
    [row] = scans(session, result.request_id)
    assert (row.status, row.reason) == ("unreadable", "xls")
    assert mailbox.fetch_calls == 0


def test_a_failed_download_is_tried_again_then_given_up(
    account, session, make_message, mailbox
) -> None:
    # The mailbox has no bytes for the file: every download fails.
    result = ingest(
        session, account, make_message, mailbox, {}, attachments=files(("a.csv", "text/csv"))
    )
    for _ in range(attachments.MAX_ATTEMPTS - 1):
        assert scan(session, account, mailbox, result.message_id) == 0
        [row] = scans(session, result.request_id)
        assert (row.status, row.reason) == ("pending", "fetch_not_found")
        session.rollback()
    assert scan(session, account, mailbox, result.message_id) == 1
    [row] = scans(session, result.request_id)
    assert (row.status, row.attempts) == ("failed", attachments.MAX_ATTEMPTS)


def test_a_pending_scan_stops_holding_the_reply_after_a_while(
    account, session, make_message
) -> None:
    result = service.ingest(
        session, account, make_message(attachments=files(("a.csv", "text/csv")))
    )
    later = datetime.now(UTC) + attachment_files.SCAN_WAIT + timedelta(minutes=1)
    assert attachment_files.holds_reply(session, account.tenant_id, result.request_id)
    assert not attachment_files.holds_reply(
        session, account.tenant_id, result.request_id, now=later
    )


# The whole flow: scan, label, use the rows, draft


@pytest.fixture
def wired(engine: Engine, mailbox: FakeMailbox) -> Iterator[FixedTransport]:
    """The worker's order: files first, then labelling and drafting, one queue of answers."""
    transport = Answers()
    stops = [
        attachments.register(engine, lambda acct: mailbox, SETTINGS, transport=transport),
        labelling.register(engine, SETTINGS, transport=transport),
        drafting.register(engine, SETTINGS, transport=transport),
    ]
    yield transport
    for stop in stops:
        stop()


def drafts(session: Session, request_id: uuid.UUID) -> list[ReplyDraft]:
    return list(session.scalars(select(ReplyDraft).where(ReplyDraft.request_id == request_id)))


def _email_with_list(session, account, make_message, engine, mailbox):
    """The email is stored and its handlers run with the file already in the mailbox."""
    message = make_message(body_text=EMAIL, attachments=files(("list.xlsx", XLSX)))
    mailbox.files[(message.external_message_id, "att-0")] = monthly_list()
    return service.ingest(session, account, message)


def test_rows_go_in_the_details_when_labelled_and_the_draft_follows(
    account, session, make_message, engine, mailbox, wired
) -> None:
    wired.items += [analysed()]
    result = _email_with_list(session, account, make_message, engine, mailbox)
    session.rollback()
    read = service.get_request(session, account.tenant_id, result.request_id)
    assert read.type == "new_space"
    assert read.extracted is not None
    vehicles = read.extracted.vehicles
    assert [
        (v.vehicle_owner, v.plate and v.plate.normalized, v.vehicle_type) for v in vehicles
    ] == [
        ("Nguyễn Văn An", "51K12345", "car"),
        ("Trần Thị Bình", "59X112345", "scooter"),
    ]
    assert read.extracted.start_date is not None
    assert read.extracted.start_date.value == date(2027, 1, 4)
    [used] = read.attachment_scans
    assert (used.status, used.decision, used.decided_by) == ("found", "continue", "system")
    # No staff step: the draft was written with the file's details.
    [draft] = drafts(session, result.request_id)
    assert (draft.status, draft.trigger) == ("current", "auto")
    assert read.ai_pending is None


def test_the_reply_is_written_from_the_files_details_not_the_emails_summary(
    account, session, make_message, engine, mailbox, wired
) -> None:
    # The email only points at the list; its summary says so. The reply must read as it
    # does for an email giving the vehicles in its text.
    wired.items += [analysed()]
    _email_with_list(session, account, make_message, engine, mailbox)
    [call] = [c for c in wired.calls if called_tool(c) == "write_reply"]
    sent = call["messages"][0]["content"]
    assert "attached" not in sent
    assert (
        "summary: New space request for monthly parking for [number] car and [number] scooter"
        in sent
    )
    assert "with the start date" in sent


def test_details_summary_names_the_vehicles() -> None:
    assert replies.details_summary("new_space", None) == "New space request for monthly parking."


def test_rows_read_after_labelling_go_in_and_the_draft_follows(
    account, session, make_message, engine, mailbox
) -> None:
    """Labelling ran while the file was still pending (no mailbox yet); the scan then
    finds the list, code uses the rows and the draft follows."""
    transport = Answers(analysed())
    stops = [
        labelling.register(engine, SETTINGS, transport=transport),
        drafting.register(engine, SETTINGS, transport=transport),
    ]
    try:
        message = make_message(body_text=EMAIL, attachments=files(("list.xlsx", XLSX)))
        result = service.ingest(session, account, message)
        session.rollback()
        read = service.get_request(session, account.tenant_id, result.request_id)
        assert read.ai_pending == "scanning"
        assert read.extracted is not None and read.extracted.vehicles == []
        assert drafts(session, result.request_id) == []
        mailbox.files[(message.external_message_id, "att-0")] = monthly_list()
        scan(session, account, mailbox, result.message_id)
        read = service.get_request(session, account.tenant_id, result.request_id)
        assert read.extracted is not None and len(read.extracted.vehicles) == 2
        assert [d.status for d in drafts(session, result.request_id)] == ["current"]
    finally:
        for stop in stops:
            stop()


def test_rows_wait_for_a_type(account, session, make_message, mailbox) -> None:
    """Nothing labelled the request yet: the rows are kept for when it has a type."""
    result = ingest(
        session,
        account,
        make_message,
        mailbox,
        {"list.xlsx": monthly_list()},
        attachments=files(("list.xlsx", XLSX)),
    )
    scan(session, account, mailbox, result.message_id)
    [found] = scans(session, result.request_id)
    assert (found.status, found.decision) == ("found", None)
    assert attachment_files.holding(session, account.tenant_id, [result.request_id]) == {
        result.request_id: "deciding"
    }


def test_a_file_with_nothing_found_does_not_hold_the_reply(
    account, session, make_message, engine, mailbox, wired
) -> None:
    wired.items += [analysed()]
    message = make_message(body_text=EMAIL, attachments=files(("guests.csv", "text/csv")))
    mailbox.files[(message.external_message_id, "att-0")] = b"Guest,Room\nAn,101\n"
    result = service.ingest(session, account, message)
    session.rollback()
    [row] = scans(session, result.request_id)
    assert row.status == "nothing_found"
    assert [d.status for d in drafts(session, result.request_id)] == ["current"]


def test_a_scan_that_settles_after_labelling_starts_the_draft(
    account, session, make_message, engine, mailbox
) -> None:
    """Labelling ran while the file was still pending (no mailbox yet); the scan then finds
    nothing and the draft follows."""
    transport = Answers(analysed())
    stops = [
        labelling.register(engine, SETTINGS, transport=transport),
        drafting.register(engine, SETTINGS, transport=transport),
    ]
    try:
        message = make_message(body_text=EMAIL, attachments=files(("guests.csv", "text/csv")))
        result = service.ingest(session, account, message)
        session.rollback()
        read = service.get_request(session, account.tenant_id, result.request_id)
        assert read.ai_pending == "scanning"
        assert drafts(session, result.request_id) == []
        mailbox.files[(message.external_message_id, "att-0")] = b"Guest,Room\nAn,101\n"
        scan(session, account, mailbox, result.message_id)
        assert [d.status for d in drafts(session, result.request_id)] == ["current"]
    finally:
        for stop in stops:
            stop()


def test_settled_files_publish_one_event(account, session, make_message, mailbox) -> None:
    seen: list = []
    events.subscribe(events.AttachmentsSettled, seen.append)
    try:
        result = ingest(
            session,
            account,
            make_message,
            mailbox,
            {"papers.pdf": b"not a pdf"},
            attachments=files(("papers.pdf", "application/pdf")),
        )
        scan(session, account, mailbox, result.message_id)
        assert seen == [
            events.AttachmentsSettled(tenant_id=account.tenant_id, request_id=result.request_id)
        ]
        # A second pass finds nothing pending and publishes nothing.
        assert scan(session, account, mailbox, result.message_id) == 0
        assert len(seen) == 1
    finally:
        events.unsubscribe(events.AttachmentsSettled, seen.append)


def _list_with_bad_row() -> bytes:
    """Two vehicles; the second has a plate that is not Vietnamese and a day that does not
    exist."""
    book = Workbook()
    sheet = book.active
    sheet.append(["STT", "Chủ xe", "Số xe", "Loại nhãn hiệu xe", "Xe 04 bánh", "Ngày bắt đầu"])
    sheet.append([1, "Nguyễn Văn An", "51K-123.45", "Toyota Vios", "x", "04/01/2027"])
    sheet.append([2, "Lê Văn Cường", "ABC-123", "Mazda 3", "x", "31/02/2027"])
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def test_the_reply_asks_the_customer_to_check_a_flagged_row(
    account, session, make_message, engine, mailbox, wired
) -> None:
    wired.items += [analysed()]
    message = make_message(body_text=EMAIL, attachments=files(("list.xlsx", XLSX)))
    mailbox.files[(message.external_message_id, "att-0")] = _list_with_bad_row()
    result = service.ingest(session, account, message)
    session.rollback()

    # The row is still in the details; the reply asks about it, in the customer's language.
    [draft] = drafts(session, result.request_id)
    assert draft.instruction in replies.ASK_INSTRUCTIONS
    assert draft.body is not None
    assert (
        'Tệp "list.xlsx", dòng 2: biển số "ABC-123" không phải là biển số Việt Nam hợp lệ; '
        'ngày bắt đầu "31/02/2027" không phải là ngày hợp lệ.'
    ) in draft.body
    assert "dòng 1" not in draft.body


def test_a_flagged_row_line_in_english_names_only_its_problems() -> None:
    row = {"plate": "ABC-123", "start_date_text": "04/01/2027", "problems": ["plate_format"]}
    assert replies.file_row_line("cars.csv", 3, row, "en") == (
        'File "cars.csv", row 3: the plate "ABC-123" is not a valid Vietnamese plate. '
        "Please check and send the correct details (dates as day/month/year, dd/mm/yyyy)."
    )


def test_only_rows_in_the_details_from_the_answered_email_are_asked_about(
    account, session, make_message, engine, mailbox
) -> None:
    message = make_message(body_text=EMAIL, attachments=files(("list.xlsx", XLSX)))
    mailbox.files[(message.external_message_id, "att-0")] = _list_with_bad_row()
    first = service.ingest(session, account, message)
    session.commit()
    scan(session, account, mailbox, first.message_id)
    session.commit()
    # Not in the details yet (no type): nothing to ask.
    assert attachment_files.flagged_rows(session, account.tenant_id, first.message_id) == []
    for row in scans(session, first.request_id):
        row.decision = "continue"
    session.commit()
    [flagged] = attachment_files.flagged_rows(session, account.tenant_id, first.message_id)
    assert flagged[:2] == ("list.xlsx", 2)
    # The rows are flagged on the file's email only.
    other = uuid.uuid4()
    assert attachment_files.flagged_rows(session, account.tenant_id, other) == []


def _car_list() -> bytes:
    """The monthly list with one car, starting after the hold tests' start date."""
    book = Workbook()
    sheet = book.active
    sheet.append(["STT", "Chủ xe", "Số xe", "Loại nhãn hiệu xe", "Xe 04 bánh", "Ngày bắt đầu"])
    sheet.append([1, "Nguyễn Văn An", "51K-123.45", "Toyota Vios", "x", datetime(2027, 1, 4)])
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def test_a_file_request_gets_the_price_and_the_card_like_a_text_request(
    account, session, make_message, engine, mailbox
) -> None:
    # DC-41's one reply: with free spaces and a rate card, code holds the space and the
    # reply tells the price and when to collect the card, whether the details came in the
    # email's text or in a file.
    from tests.modules.channels.test_holds import _rates, _spaces

    _spaces(session, account.tenant_id)
    _rates(session, account.tenant_id)
    settings = SETTINGS.model_copy(update={"auto_send_ai_replies": True})
    transport = Answers(analysed())
    stops = [
        attachments.register(engine, lambda acct: mailbox, settings, transport=transport),
        labelling.register(engine, settings, transport=transport),
        drafting.register(engine, settings, transport=transport),
    ]
    try:
        message = make_message(body_text=EMAIL, attachments=files(("list.xlsx", XLSX)))
        mailbox.files[(message.external_message_id, "att-0")] = _car_list()
        result = service.ingest(session, account, message)
    finally:
        for stop in stops:
            stop()
    session.rollback()
    [draft] = drafts(session, result.request_id)
    assert draft.instruction == replies.CONFIRM_HOLD
    read = service.get_request(session, account.tenant_id, result.request_id)
    assert read.hold is not None and [h.space_number for h in read.hold.spaces] == ["01"]
    assert "1.320.000" in draft.body
    assert "để nhận thẻ gửi xe sau **" in draft.body


# The list sent again with corrections, then staff change the type (DC-99)


def _short_list(*rows: tuple) -> bytes:
    book = Workbook()
    sheet = book.active
    sheet.append(["Chủ xe", "Số xe", "Loại nhãn hiệu xe", "Ngày bắt đầu"])
    for row in rows:
        sheet.append(list(row))
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


FIRST_LIST = _short_list(
    ("Nguyễn Văn An", "59F2-123.45", "Vision", "04/01/2027"),
    ("Lê Văn Cường", "AB", "55D1-xyz", "04/01/2027"),
    ("Phan Văn Dũng", "BMX", None, "06/01/2027"),
)
CORRECTED_LIST = _short_list(
    ("Nguyễn Văn An", "59F2-123.45", "Vision", "04/01/2027"),
    ("Lê Văn Cường", "55D1-012.35", "AB", "04/01/2027"),
    ("Phan Văn Dũng", None, "BMX", "06/01/2027"),
)
CORRECTED = [
    ("Nguyễn Văn An", "59F212345", "Vision"),
    ("Lê Văn Cường", "55D101235", "AB"),
    ("Phan Văn Dũng", None, "BMX"),
]


def _vehicles(read) -> list[tuple]:
    return [
        (v.vehicle_owner, v.plate and v.plate.normalized, v.vehicle_model)
        for v in read.extracted.vehicles
    ]


def _send_list(session, account, make_message, mailbox, content: bytes, **fields):
    message = make_message(attachments=files(("Book1.xlsx", XLSX)), **fields)
    mailbox.files[(message.external_message_id, "att-0")] = content
    result = service.ingest(session, account, message)
    session.rollback()
    return result


def test_a_corrected_list_and_a_relabel_keep_the_files_details(
    account, session, make_message, mailbox, wired
) -> None:
    wired.items += [analysed(type="other")]
    first = _send_list(
        session,
        account,
        make_message,
        mailbox,
        FIRST_LIST,
        body_text="check the file below",
        external_thread_id="t-list",
    )
    read = service.get_request(session, account.tenant_id, first.request_id)
    # The text says nothing about what is asked; the file lists vehicles to register.
    assert (read.type, read.type_source) == ("new_space", "ai")
    assert "vehicle_type" in read.details_missing

    # The reply's text is read with the thread, which repeats the wrong plate and the date
    # in a form that reads two ways: the new file wins.
    stale = analysed(
        type="other",
        plate_text="AB",
        start_date_text="04/01/2027",
    )
    wired.items += [stale]
    _send_list(
        session,
        account,
        make_message,
        mailbox,
        CORRECTED_LIST,
        body_text="I resend the file, not AB, from 04/01/2027",
        external_thread_id="t-list",
        is_reply=True,
    )
    read = service.get_request(session, account.tenant_id, first.request_id)
    assert _vehicles(read) == CORRECTED
    assert read.extracted.start_date.value == date(2027, 1, 4)

    for to_type in ("other", "new_space"):
        read = labelling.relabel_request(
            session,
            account.tenant_id,
            first.request_id,
            to_type=to_type,
            actor="staff-1",
            settings=SETTINGS,
            transport=FixedTransport(stale),
        )
        assert _vehicles(read) == CORRECTED
        assert read.extracted.start_date.value == date(2027, 1, 4)
        assert not read.extracted.start_date.ambiguous
    assert read.type_source == "staff"
    assert set(read.details_missing) == {"plate", "vehicle_type"}


def test_a_type_staff_set_is_not_changed_by_a_file(account, session, make_message, mailbox) -> None:
    result = ingest(
        session,
        account,
        make_message,
        mailbox,
        {"list.xlsx": monthly_list()},
        attachments=files(("list.xlsx", XLSX)),
    )
    labelling.relabel_request(
        session,
        account.tenant_id,
        result.request_id,
        to_type="other",
        actor="staff-1",
        settings=SETTINGS,
        transport=FixedTransport(analysed(type="other")),
    )
    scan(session, account, mailbox, result.message_id)
    read = service.get_request(session, account.tenant_id, result.request_id)
    assert (read.type, read.type_source) == ("other", "staff")
    assert read.extracted is not None and len(read.extracted.vehicles) == 2
