"""US-32 (#99): read the vehicle details in the files customers attach to their emails.

A customer email with a PNG, JPEG, CSV, Excel (.xlsx) or PDF file gets a pending scan per
file at ingest (`attachment_files.add_pending`). The worker then reads each file from the
mailbox (it is never kept) and lists every vehicle it shows: owner name, plate, start date
and brand, plus car or scooter when the file says.

- CSV and Excel are read by code: the header row is found by its text (English and
  Vietnamese, BeBee's monthly list included), then every row under it.
- Images and PDFs go to the AI (`llm.read_attachment`), which only returns the values as
  the file writes them.

Either way code checks every row: plates through Directory's format check, dates day first
and against today. The AI writes no data.

The rows then go in the request's details without staff (`apply_scans`), as a customer
reply's do (`analysis.merge`: what the file gives wins, the rest stays), once the request
has a type: straight after the scan, or when labelling gives it one. The free-space check
and the automatic reply follow. While a file is still being read, no automatic reply goes
out (`attachment_files.holds_reply`), so the reply does not ask for details the file gives.
Staff see the rows on the request; approving the allocation stays with them.

Logs carry ids, kinds, sizes and short codes only: never a file name, a cell or a value
(PDPL).
"""

import base64
import csv
import io
import logging
import re
import threading
import time
import uuid
from collections.abc import Callable, Iterable, Iterator, Sequence
from datetime import UTC, date, datetime, timedelta, timezone
from zipfile import BadZipFile

from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException
from PIL import Image, UnidentifiedImageError
from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from deeco.core import audit
from deeco.core.config import Settings
from deeco.core.exceptions import NotFoundError
from deeco.core.tenancy import set_tenant
from deeco.modules.channels import (
    analysis,
    attachment_files,
    events,
    llm,
    owners,
    service,
    statuses,
)
from deeco.modules.channels.adapters import AttachmentUnavailable, ChannelAdapter
from deeco.modules.channels.analysis import AnalyzeOutput, Extracted, VehicleOutput
from deeco.modules.channels.models import AttachmentScan, ChannelAccount, Request, RequestMessage
from deeco.modules.channels.schemas import ChannelAccountRead
from deeco.modules.directory import service as directory_service
from deeco.shared.spreadsheet import day as cell_day
from deeco.shared.spreadsheet import fold
from deeco.shared.spreadsheet import text as cell_text

logger = logging.getLogger("deeco.channels.attachments")

SYSTEM_ACTOR = service.SYSTEM_ACTOR
ICT = timezone(timedelta(hours=7))

# CONFIRM with BeBee (#99): the largest file read, and the most vehicles listed per file.
MAX_BYTES = 10 * 1024 * 1024
MAX_ROWS = 500
# A download or AI call that failed is tried again, up to this many times in all, while the
# email is younger than `RETRY_WITHIN`.
MAX_ATTEMPTS = 3
RETRY_WITHIN = timedelta(days=1)
# An image is sent at most this many pixels on its long side (the API's own limit).
IMAGE_EDGE = 1568
TEXT_LIMIT = 200
HEADER_SCAN = 30
MAX_COLUMNS = 60

# The four details staff look for, in the monthly list's order.
ROW_FIELDS = ("owner_name", "plate", "start_date", "brand")

# Header text, folded (lower case, no accents), per field. A header matches when it, or a
# part of it split at "/", "(", ")" or a line break ("Chủ xe / Owner"), is one of these.
_HEADERS: dict[str, tuple[str, ...]] = {
    "owner_name": (
        "chu xe",
        "ten chu xe",
        "ho ten chu xe",
        "chu so huu",
        "ho ten",
        "ho va ten",
        "owner",
        "owner name",
        "vehicle owner",
        "full name",
        "name",
    ),
    "plate": (
        "so xe",
        "bien so",
        "bien so xe",
        "bien kiem soat",
        "bks",
        "plate",
        "plate number",
        "plate no",
        "license plate",
        "licence plate",
        "number plate",
        "vehicle plate",
    ),
    "start_date": (
        "ngay bat dau",
        "ngay bat dau gui xe",
        "ngay bd",
        "tu ngay",
        "ngay hieu luc",
        "start date",
        "start",
        "from",
        "from date",
        "effective date",
    ),
    "brand": (
        "loai nhan hieu xe",
        "nhan hieu",
        "nhan hieu xe",
        "hieu xe",
        "hang xe",
        "loai xe",
        "brand",
        "make",
        "model",
        "brand and model",
        "brand model",
        "vehicle brand",
        "vehicle model",
    ),
    # BeBee's monthly list ticks the kind of vehicle in one of two columns.
    "car": ("xe 04 banh", "xe 4 banh", "o to", "oto", "car"),
    "scooter": ("xe 02 banh", "xe 2 banh", "xe may", "scooter", "motorbike"),
}
_HEADER_SPLIT = re.compile(r"[/()\n|]+")
# A "brand" that only names the kind of vehicle ("Loại xe: Ô tô").
_CAR_WORDS = {"o to", "oto", "car", "xe 04 banh", "xe 4 banh", "xe hoi"}
_SCOOTER_WORDS = {"xe may", "scooter", "motorbike", "xe 02 banh", "xe 2 banh", "mo to"}
_BICYCLE_WORDS = {"xe dap", "xe dap dien", "bicycle", "bike", "e-bike"}
_TOTAL_WORDS = {"tong", "tong cong", "total", "cong"}
_ISO_DATE = re.compile(r"(\d{4})-(\d{1,2})-(\d{1,2})")
_OLE_HEADER = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"

AdapterFor = Callable[[ChannelAccountRead], ChannelAdapter | None]


class Unreadable(Exception):
    """Nothing can be read from the file, now or later. `code` is the scan's `reason`."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class TryLater(Exception):
    """The download or the AI call failed for now; the scan is tried again."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


# Scanning


def scan_message(
    session: Session,
    tenant_id: uuid.UUID,
    message_id: uuid.UUID,
    adapter_for: AdapterFor,
    *,
    settings: Settings,
    transport: llm.Transport | None = None,
    sleep: Callable[[float], None] = time.sleep,
    today: date | None = None,
) -> int:
    """Scan the pending files of one customer email. Returns how many finished (found,
    nothing found or not readable). Commits after each file; no lock is held while a file
    is downloaded or read. When the request's files no longer hold its automatic reply,
    `AttachmentsSettled` is published, so the reply follows."""
    message = session.scalar(
        select(RequestMessage).where(
            RequestMessage.tenant_id == tenant_id, RequestMessage.id == message_id
        )
    )
    if message is None:
        session.rollback()
        return 0
    scan_ids = list(
        session.scalars(
            select(AttachmentScan.id)
            .where(
                AttachmentScan.tenant_id == tenant_id,
                AttachmentScan.message_id == message_id,
                AttachmentScan.status == "pending",
            )
            .order_by(AttachmentScan.attachment_index)
        )
    )
    if not scan_ids:
        session.rollback()
        return 0
    account_row = session.scalar(
        select(ChannelAccount).where(
            ChannelAccount.tenant_id == tenant_id, ChannelAccount.id == message.channel_account_id
        )
    )
    account = ChannelAccountRead.model_validate(account_row) if account_row else None
    adapter = adapter_for(account) if account else None
    request_id = message.request_id
    external_id = message.external_message_id
    files = list(message.attachments or [])
    today = today or _today(message.received_at)
    session.rollback()

    finished = 0
    for scan_id in scan_ids:
        if _scan_one(
            session,
            tenant_id,
            scan_id,
            account=account,
            adapter=adapter,
            external_message_id=external_id,
            files=files,
            settings=settings,
            transport=transport,
            sleep=sleep,
            today=today,
        ):
            finished += 1
    if finished:
        _apply_after_scan(session, tenant_id, request_id)
    else:
        session.rollback()
    return finished


def _scan_one(
    session: Session,
    tenant_id: uuid.UUID,
    scan_id: uuid.UUID,
    *,
    account: ChannelAccountRead | None,
    adapter: ChannelAdapter | None,
    external_message_id: str,
    files: list[dict],
    settings: Settings,
    transport: llm.Transport | None,
    sleep: Callable[[float], None],
    today: date,
) -> bool:
    """Read one file and store what it gave. True once the scan is finished."""
    scan = _scan(session, tenant_id, scan_id)
    if scan.status != "pending":
        session.rollback()
        return False
    kind, index, request_id, message_id = (
        scan.kind,
        scan.attachment_index,
        scan.request_id,
        scan.message_id,
    )
    session.rollback()
    rows: list[dict] = []
    cut = 0
    failure: Unreadable | TryLater | None = None
    try:
        meta = files[index] if 0 <= index < len(files) else {}
        if int(meta.get("size") or 0) > MAX_BYTES:
            raise Unreadable("too_large")
        if kind == "spreadsheet" and str(meta.get("name") or "").lower().endswith(".xls"):
            raise Unreadable("xls")
        attachment_id = meta.get("provider_attachment_id")
        if not attachment_id:
            raise Unreadable("no_file")
        if adapter is None or account is None:
            raise TryLater("no_mailbox")
        try:
            data = adapter.fetch_attachment(account, external_message_id, str(attachment_id))
        except AttachmentUnavailable as exc:
            raise TryLater(f"fetch_{exc.code}") from None
        if len(data) > MAX_BYTES:
            raise Unreadable("too_large")
        if kind in ("spreadsheet", "csv"):
            raw_rows, cut = read_table(data, kind)
        else:
            raw_rows = _read_by_ai(
                session,
                llm.LlmContext(tenant_id=tenant_id, request_id=request_id, message_id=message_id),
                data,
                kind,
                settings=settings,
                transport=transport,
                sleep=sleep,
            )
            raw_rows, cut = raw_rows[:MAX_ROWS], max(0, len(raw_rows) - MAX_ROWS)
        rows = [r for r in (check_row(raw, today) for raw in raw_rows) if r is not None]
    except (Unreadable, TryLater) as exc:
        failure = exc

    # The AI call's `llm_calls` row is in this transaction too.
    scan = _scan(session, tenant_id, scan_id, lock=True)
    if scan.status != "pending":
        session.commit()
        return False
    scan.attempts += 1
    now = datetime.now(UTC)
    if isinstance(failure, TryLater):
        scan.reason = failure.code
        if scan.attempts >= MAX_ATTEMPTS:
            scan.status = "failed"
            scan.scanned_at = now
        session.commit()
        logger.info(
            "attachment scan failed scan=%s kind=%s attempt=%s error=%s",
            scan_id,
            kind,
            scan.attempts,
            failure.code,
        )
        return scan.status == "failed"
    if isinstance(failure, Unreadable):
        scan.status, scan.reason = "unreadable", failure.code
    else:
        scan.rows = rows
        scan.rows_cut = cut
        scan.fields_found = fields_found(rows)
        scan.status = "found" if rows else "nothing_found"
        scan.reason = None
    scan.scanned_at = now
    session.commit()
    logger.info(
        "attachment scanned scan=%s kind=%s status=%s rows=%s reason=%s",
        scan_id,
        kind,
        scan.status,
        len(rows),
        scan.reason,
    )
    return True


def _read_by_ai(
    session: Session,
    ctx: llm.LlmContext,
    data: bytes,
    kind: str,
    *,
    settings: Settings,
    transport: llm.Transport | None,
    sleep: Callable[[float], None],
) -> list[dict]:
    media_type, payload = image_payload(data) if kind == "image" else pdf_payload(data)
    try:
        rows = llm.read_attachment(
            session,
            ctx,
            media_type=media_type,
            data=payload,
            settings=settings,
            transport=transport,
            sleep=sleep,
        )
    except llm.LlmInvalidOutput:
        raise Unreadable("ai_invalid") from None
    except llm.LlmUnavailable as exc:
        if exc.error_type.startswith("client_error_"):
            # The API refused the file itself (too many pages, a format it cannot open).
            raise Unreadable("ai_refused") from None
        raise TryLater("ai_timeout") from None
    return [
        {
            "owner_name": r.owner_name_text,
            "plate": r.plate_text,
            "start_date": r.start_date_text,
            "brand": r.brand_text,
            "vehicle_type": r.vehicle_type,
        }
        for r in rows
    ]


# Files


def image_payload(data: bytes) -> tuple[str, str]:
    """The image as base64 JPEG for the API: on white, at most `IMAGE_EDGE` pixels on its
    long side. Raises `Unreadable("damaged")` when it is not an image."""
    try:
        with Image.open(io.BytesIO(data)) as image:
            image.load()
            if image.mode in ("RGBA", "LA", "P"):
                image = image.convert("RGBA")
                flat = Image.new("RGB", image.size, "white")
                flat.paste(image, mask=image.getchannel("A"))
                image = flat
            elif image.mode != "RGB":
                image = image.convert("RGB")
            image.thumbnail((IMAGE_EDGE, IMAGE_EDGE))
            buffer = io.BytesIO()
            image.save(buffer, format="JPEG", quality=85)
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError):
        raise Unreadable("damaged") from None
    return "image/jpeg", base64.standard_b64encode(buffer.getvalue()).decode("ascii")


def pdf_payload(data: bytes) -> tuple[str, str]:
    """The PDF as base64. A file that is not a PDF is `damaged`; one with a password (its
    text is encrypted, so neither code nor the AI can read it) is `password`."""
    if data.lstrip()[:5] != b"%PDF-":
        raise Unreadable("damaged")
    if b"/Encrypt" in data:
        raise Unreadable("password")
    return "application/pdf", base64.standard_b64encode(data).decode("ascii")


def read_table(data: bytes, kind: str) -> tuple[list[dict], int]:
    """The vehicle rows of a CSV or .xlsx file, as cell values per field, and how many rows
    past `MAX_ROWS` were left out. Every sheet with a header row is read. Raises
    `Unreadable` when the file cannot be opened."""
    tables = _xlsx_tables(data) if kind == "spreadsheet" else [_csv_table(data)]
    rows: list[dict] = []
    cut = 0
    for table in tables:
        for row in _table_rows(table):
            if len(rows) < MAX_ROWS:
                rows.append(row)
            else:
                cut += 1
    return rows, cut


def _xlsx_tables(data: bytes) -> list[list[tuple]]:
    if data[:8] == _OLE_HEADER:
        # An Excel file with a password is stored this way too (the old .xls is caught by
        # its name before the download).
        raise Unreadable("password")
    try:
        workbook = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except (BadZipFile, InvalidFileException, KeyError, OSError, ValueError):
        raise Unreadable("damaged") from None
    try:
        return [
            list(sheet.iter_rows(values_only=True, max_col=MAX_COLUMNS))
            for sheet in workbook.worksheets
            if sheet.sheet_state == "visible"
        ]
    finally:
        workbook.close()


def _csv_table(data: bytes) -> list[tuple]:
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        text = data.decode("utf-16", errors="replace")
    else:
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            # Excel on Vietnamese Windows saves CSV in the Windows code page.
            text = data.decode("cp1258", errors="replace")
    if "\x00" in text:
        raise Unreadable("damaged")
    sample = text[:4096]
    try:
        dialect: type[csv.Dialect] | csv.Dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    return [tuple(r[:MAX_COLUMNS]) for r in csv.reader(io.StringIO(text), dialect)]


def _table_rows(table: Sequence[tuple]) -> Iterator[dict]:
    """The rows under the header of one sheet: a dict per row with any of the fields."""
    header_at, columns = _header(table)
    if header_at is None:
        return
    for values in table[header_at + 1 :]:
        cells = {f: values[i] if i < len(values) else None for f, i in columns.items()}
        first = next((v for v in values if cell_text(v)), None)
        if first is not None and fold(first).rstrip(":") in _TOTAL_WORDS:
            continue
        row = {f: cells.get(f) for f in ROW_FIELDS}
        if not any(cell_text(v) for v in row.values()):
            # Empty lines, the second header row of the monthly list, a numbered empty line.
            continue
        if cell_text(cells.get("car")):
            row["vehicle_type"] = "car"
        elif cell_text(cells.get("scooter")):
            row["vehicle_type"] = "scooter"
        yield row


def _header(table: Sequence[tuple]) -> tuple[int | None, dict[str, int]]:
    """The first row (of the first `HEADER_SCAN`) that names the plate or two of the four
    fields, and the column of each field it names."""
    for at, values in enumerate(table[:HEADER_SCAN]):
        columns: dict[str, int] = {}
        for i, value in enumerate(values):
            field = _header_field(value)
            if field is not None and field not in columns:
                columns[field] = i
        main = [f for f in ROW_FIELDS if f in columns]
        if "plate" in columns or len(main) >= 2:
            return at, columns
    return None, {}


def _header_field(value: object) -> str | None:
    label = cell_text(value)
    if not label:
        return None
    parts = [label, *_HEADER_SPLIT.split(label)]
    folded = {" ".join(re.sub(r"[^a-z0-9 ]", " ", fold(p)).split()) for p in parts}
    for field, aliases in _HEADERS.items():
        if folded & set(aliases):
            return field
    return None


# Checks


def check_row(raw: dict, today: date) -> dict | None:
    """One row as staff see it, checked by code: the plate normalised and its format
    checked, the start date read day first, brand text that only names the kind of vehicle
    moved to the type. None when the row has none of the four fields."""
    problems: list[str] = []
    owner = _clip(cell_text(raw.get("owner_name")))
    brand = _clip(cell_text(raw.get("brand")))
    vehicle_type = raw.get("vehicle_type")
    if brand and fold(brand) in _CAR_WORDS:
        vehicle_type, brand = vehicle_type or "car", None
    elif brand and fold(brand) in _SCOOTER_WORDS:
        vehicle_type, brand = vehicle_type or "scooter", None
    elif brand and fold(brand) in _BICYCLE_WORDS:
        # BeBee's list ticks a bicycle as "xe 02 bánh"; the text says which it is.
        vehicle_type, brand = "bicycle", None

    plate_text = _clip(cell_text(raw.get("plate")))
    plate = directory_service.normalize_plate(plate_text) if plate_text else None
    if plate is not None and not directory_service.check_plate_format(plate):
        if vehicle_type == "bicycle":
            plate_text = plate = None  # a dash or a frame number: a bicycle has no plate
        else:
            problems.append("plate_format")

    start_value = raw.get("start_date")
    start_text = _clip(cell_text(start_value))
    start = _date(start_value, today) if start_text else None
    if start_text and start is None:
        problems.append("date_invalid")
    elif start is not None and start < today:
        problems.append("date_past")

    if not any((owner, plate_text, start_text, brand)):
        return None
    return {
        "owner_name": owner,
        "plate": plate_text,
        "plate_normalized": plate,
        "start_date": start.isoformat() if start else None,
        "start_date_text": start_text,
        "brand": brand,
        "vehicle_type": vehicle_type if vehicle_type in ("car", "scooter", "bicycle") else None,
        "problems": problems,
    }


def fields_found(rows: Iterable[dict]) -> list[str]:
    """The fields any row gives, in `ROW_FIELDS` order (a date that cannot be read is still
    given: staff see it, and its problem)."""
    rows = list(rows)
    keys = {"owner_name": "owner_name", "plate": "plate", "start_date": "start_date_text"}
    return [f for f in ROW_FIELDS if any(r.get(keys.get(f, f)) for r in rows)]


def _date(value: object, today: date) -> date | None:
    """A start date cell or text: an Excel date, yyyy-mm-dd, or dd/mm/yyyy (the monthly
    list's format, read day first like every date a customer writes); else what
    `analysis.parse_date_text` reads, day first when it reads two ways."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = cell_text(value) or ""
    iso = _ISO_DATE.fullmatch(text)
    try:
        if iso:
            return date(int(iso[1]), int(iso[2]), int(iso[3]))
        return cell_day(text)
    except ValueError:
        pass
    parsed = analysis.parse_date_text(text, today)
    if parsed.ambiguous:
        parsed = analysis.day_first(parsed)
    return parsed.value


def _clip(value: str | None) -> str | None:
    return value[:TEXT_LIMIT] if value else None


# Using the rows


def apply_scans(session: Session, request: Request) -> tuple[int, tuple[str, ...]]:
    """Put the rows of every scanned file not used yet in the request's details (flush
    only; the caller commits). Code does this, not staff: the rows were checked when the
    file was read, and approving stays with staff. Needs the request's type (labelling
    calls this once it has one). Returns how many files were used and the detail fields
    that changed.

    A request the AI labelled `other` becomes New space when a file lists vehicles to
    register: the AI reads the email's text only, and "see the file below" says nothing
    about what is asked. A type staff set is never changed."""
    if request.type is None:
        return 0, ()
    found = list(
        session.scalars(
            select(AttachmentScan)
            .join(
                RequestMessage,
                (RequestMessage.tenant_id == AttachmentScan.tenant_id)
                & (RequestMessage.id == AttachmentScan.message_id),
            )
            .where(
                AttachmentScan.tenant_id == request.tenant_id,
                AttachmentScan.request_id == request.id,
                AttachmentScan.status == "found",
                AttachmentScan.decision.is_(None),
            )
            .order_by(RequestMessage.received_at, AttachmentScan.attachment_index)
            .with_for_update()
        )
    )
    changed: list[str] = []
    now = datetime.now(UTC)
    for scan in found:
        changes: dict[str, object] = {"scan_id": scan.id, "rows": len(scan.rows)}
        if request.type == "other" and request.type_source == "ai" and _registers(scan.rows):
            request.type = "new_space"
            changes |= {"from_type": "other", "to_type": "new_space"}
        changed += _apply_rows(session, request, scan.rows)
        scan.decision, scan.decided_by, scan.decided_at = "continue", SYSTEM_ACTOR, now
        audit.record(
            tenant_id=request.tenant_id,
            actor=SYSTEM_ACTOR,
            action="attachment_used",
            entity="request",
            entity_id=request.id,
            changes=changes,
        )
    session.flush()
    return len(found), tuple(dict.fromkeys(changed))


def apply_again(session: Session, request: Request, message_id: uuid.UUID) -> None:
    """Put the rows of this email's used files over the details again, after its text was read
    again (a customer reply, a relabel). The AI never sees the files: it reads the text and
    the thread, where our own questions repeat the values the files correct. Flush only."""
    used = session.scalars(
        select(AttachmentScan)
        .where(
            AttachmentScan.tenant_id == request.tenant_id,
            AttachmentScan.request_id == request.id,
            AttachmentScan.message_id == message_id,
            AttachmentScan.status == "found",
            AttachmentScan.decision == "continue",
        )
        .order_by(AttachmentScan.attachment_index)
    ).all()
    for scan in used:
        _apply_rows(session, request, scan.rows, again=True)


def _registers(rows: list[dict]) -> bool:
    """The file lists vehicles to register: a vehicle or its owner, with a start date."""
    return any(r.get("start_date_text") and (r.get("plate") or r.get("owner_name")) for r in rows)


def _apply_after_scan(session: Session, tenant_id: uuid.UUID, request_id: uuid.UUID) -> None:
    """After a file is read: a labelled request takes its rows now, and the reply follows
    (`RequestDetailsUpdated`, source `attachment`). A request without a type yet takes
    them when labelling gives it one. Commits, then publishes."""
    request = session.scalar(
        select(Request)
        .where(Request.tenant_id == tenant_id, Request.id == request_id)
        .with_for_update()
    )
    if request is None or statuses.STATUS_GROUP[request.status] == statuses.GROUP_CLOSED:
        session.rollback()
        return
    used, changed = apply_scans(session, request)
    session.commit()
    if used:
        events.publish(
            events.RequestDetailsUpdated(
                tenant_id=tenant_id,
                request_id=request_id,
                ai_result_id=None,
                source="attachment",
                changed=changed,
            )
        )
    elif not attachment_files.holds_reply(session, tenant_id, request_id):
        session.rollback()
        events.publish(events.AttachmentsSettled(tenant_id=tenant_id, request_id=request_id))
    session.rollback()


def _apply_rows(
    session: Session, request: Request, rows: list[dict], *, again: bool = False
) -> tuple[str, ...]:
    """Merge the file's rows into the request's details, as a customer reply's are
    (`analysis.merge`): what the file gives wins, the rest stays. Returns the fields that
    changed. The values were checked when the file was read; the start date is the
    earliest readable one of the rows (each row's own date stays on the scan). `again`: the
    rows were in the details before (`apply_again`)."""
    assert request.type is not None
    today = _today(datetime.now(UTC))
    latest = analysis.check(_as_output(request, rows), _source_text(rows), today)
    before = dict(request.extracted or {})
    previous = Extracted.model_validate(request.extracted) if request.extracted else None
    merged = latest
    if previous is not None:
        if 1 < len(rows) >= len(previous.vehicles):
            # The whole list sent again: a plate code could not accept is not kept where
            # the new list leaves it out (the customer was asked to correct it).
            previous = previous.model_copy(
                update={"vehicles": [_without_bad_plate(v) for v in previous.vehicles]}
            )
        merged = analysis.merge(previous, latest, request.type, today, same_email=again)
        # A file says nothing about taking the request back, or about the email's wording.
        merged = merged.model_copy(
            update={"withdrawn": previous.withdrawn, "unclear": previous.unclear}
        )
    merged = owners.fill_from_directory(
        session, request.tenant_id, request.company_id, merged, request.type
    )
    merged = analysis.with_bicycle_references(merged, request.id, request.type)
    request.extracted = merged.model_dump(mode="json")
    after = request.extracted
    session.flush()
    return tuple(f for f in analysis.FIELDS if before.get(f) != after.get(f))


def _without_bad_plate(vehicle: analysis.VehicleDetails) -> analysis.VehicleDetails:
    if vehicle.bicycle or vehicle.plate is None or vehicle.plate.verified:
        return vehicle
    return vehicle.model_copy(update={"plate": None})


_MONTH_NAMES = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)


def _as_output(request: Request, rows: list[dict]) -> AnalyzeOutput:
    """The rows in the shape the email analysis gives, so the same checks and merge apply.
    The date is written with the month in words, so it reads one way only."""
    dates = sorted(r["start_date"] for r in rows if r.get("start_date"))
    start_text = None
    if dates:
        first = date.fromisoformat(dates[0])
        start_text = f"{first.day} {_MONTH_NAMES[first.month - 1]} {first.year}"
    vehicles = [
        VehicleOutput(
            vehicle_type=r.get("vehicle_type"),
            vehicle_owner_text=r.get("owner_name"),
            plate_text=r.get("plate"),
            vehicle_model_text=r.get("brand"),
        )
        for r in rows
    ]
    single = vehicles[0] if len(vehicles) == 1 else None
    return AnalyzeOutput(
        type=request.type,  # type: ignore[arg-type]
        summary=request.summary or "",
        summary_en=request.summary_en or "",
        language=request.language if request.language in ("vi", "en", "other") else "other",  # type: ignore[arg-type]
        vehicle_type=single.vehicle_type if single else None,
        vehicle_owner_text=single.vehicle_owner_text if single else None,
        vehicle_model_text=single.vehicle_model_text if single else None,
        plate_text=single.plate_text if single else None,
        start_date_text=start_text,
        end_date_text=None,
        relative_start_date=None,
        relative_end_date=None,
        notice_number=None,
        vehicles=vehicles if len(vehicles) > 1 else [],
    )


def _source_text(rows: list[dict]) -> str:
    """What the values are checked against: the rows themselves (code read them from the
    file, or checked what the AI read), plus the date as `_as_output` writes it."""
    lines = [" ".join(str(r.get(f) or "") for f in ("owner_name", "plate", "brand")) for r in rows]
    dates = sorted(r["start_date"] for r in rows if r.get("start_date"))
    if dates:
        first = date.fromisoformat(dates[0])
        lines.append(f"{first.day} {_MONTH_NAMES[first.month - 1]} {first.year}")
    return "\n".join(lines)


# Worker


def register(
    engine: Engine,
    adapter_for: AdapterFor,
    settings: Settings,
    *,
    transport: llm.Transport | None = None,
) -> Callable[[], None]:
    """Scan the files of every new customer email. Subscribe before labelling: handlers run
    in turn, so the scan has finished (or is waiting for staff) when the draft is written.
    Returns a function that unsubscribes."""

    def on_message(event: events.Event) -> None:
        assert isinstance(event, events.RequestCreated | events.RequestMessageAdded)
        if isinstance(event, events.RequestMessageAdded) and event.direction != "in":
            return
        with Session(engine) as session:
            set_tenant(session, event.tenant_id)
            scan_message(
                session,
                event.tenant_id,
                event.message_id,
                adapter_for,
                settings=settings,
                transport=transport,
            )

    events.subscribe(events.RequestCreated, on_message)
    events.subscribe(events.RequestMessageAdded, on_message)

    def unsubscribe() -> None:
        events.unsubscribe(events.RequestCreated, on_message)
        events.unsubscribe(events.RequestMessageAdded, on_message)

    return unsubscribe


def run_once(
    engine: Engine,
    adapter_for: AdapterFor,
    settings: Settings,
    *,
    now: datetime | None = None,
    transport: llm.Transport | None = None,
) -> int:
    """Scan the files still pending (a failed download or AI call, or an email stored while
    no handler ran), for emails younger than `RETRY_WITHIN`. Returns how many finished."""
    now = now or datetime.now(UTC)
    with Session(engine) as session:
        accounts = service.list_active_channel_accounts(session)
    finished = 0
    for tenant_id in dict.fromkeys(a.tenant_id for a in accounts):
        with Session(engine) as session:
            set_tenant(session, tenant_id)
            message_ids = list(
                session.scalars(
                    select(AttachmentScan.message_id)
                    .where(
                        AttachmentScan.tenant_id == tenant_id,
                        AttachmentScan.status == "pending",
                        AttachmentScan.created_at > now - RETRY_WITHIN,
                    )
                    .distinct()
                )
            )
            session.rollback()
            for message_id in message_ids:
                finished += scan_message(
                    session,
                    tenant_id,
                    message_id,
                    adapter_for,
                    settings=settings,
                    transport=transport,
                )
    return finished


def run_worker(
    engine: Engine, adapter_for: AdapterFor, settings: Settings, *, stop: threading.Event
) -> None:
    """Retry every `reminder_check_interval_seconds` until `stop` is set."""
    while not stop.is_set():
        try:
            run_once(engine, adapter_for, settings)
        except Exception as exc:
            logger.warning("attachment scan pass failed error=%s", type(exc).__name__)
        stop.wait(settings.reminder_check_interval_seconds)


# Helpers


def _scan(
    session: Session, tenant_id: uuid.UUID, scan_id: uuid.UUID, *, lock: bool = False
) -> AttachmentScan:
    query = select(AttachmentScan).where(
        AttachmentScan.tenant_id == tenant_id, AttachmentScan.id == scan_id
    )
    if lock:
        query = query.with_for_update()
    scan = session.scalar(query)
    if scan is None:
        raise NotFoundError("Attachment scan not found.")
    return scan


def _today(at: datetime) -> date:
    return service._utc(at).astimezone(ICT).date()
