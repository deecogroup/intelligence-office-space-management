"""Which attached files are scanned (US-32 #99), and the pending row ingest adds for each.

Kept apart from `attachments.py` so `service.ingest` can add the rows in its own transaction
without importing the scan (which imports `service`). A pending row is there before any
handler runs, so the automatic reply waits for the scan (`holds_reply`).
"""

import uuid
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import Literal

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from deeco.modules.channels.models import AttachmentScan, RequestMessage

SYSTEM_ACTOR = "system"
# More files than this in one email are not scanned (each costs a download and maybe an AI
# call); the rest show as not read. CONFIRM with BeBee.
MAX_FILES = 5
# How long a scan that has not finished holds the automatic reply. Past it (the worker
# stopped, the mailbox cannot be reached) the reply goes out without the file, and catch-up
# drafts it; the scan can still finish and show its rows to staff.
SCAN_WAIT = timedelta(minutes=30)

# What the request's files hold the reply for: a scan still running, or rows not in the
# request's details yet (it has no type yet).
Holding = Literal["scanning", "deciding"]

# File name endings and content types per kind. The name wins: mail apps often send
# `application/octet-stream`.
_EXTENSIONS = {
    ".png": "image",
    ".jpg": "image",
    ".jpeg": "image",
    ".csv": "csv",
    ".xlsx": "spreadsheet",
    ".xls": "spreadsheet",
    ".pdf": "pdf",
}
_CONTENT_TYPES = {
    "image/png": "image",
    "image/jpeg": "image",
    "image/jpg": "image",
    "text/csv": "csv",
    "application/csv": "csv",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "spreadsheet",
    "application/vnd.ms-excel": "spreadsheet",
    "application/pdf": "pdf",
}


def kind_of(name: str, content_type: str) -> str | None:
    """`image`, `csv`, `spreadsheet` or `pdf`; None for a file that is not scanned."""
    lowered = name.strip().lower()
    for ending, kind in _EXTENSIONS.items():
        if lowered.endswith(ending):
            return kind
    return _CONTENT_TYPES.get(content_type.split(";")[0].strip().lower())


def add_pending(session: Session, message: RequestMessage) -> list[AttachmentScan]:
    """A pending scan per scannable file of a customer email (flush only; the caller
    commits). Files past `MAX_FILES` are stored as not read, so staff see why."""
    if message.direction != "in":
        return []
    rows: list[AttachmentScan] = []
    for index, attachment in enumerate(message.attachments or []):
        kind = kind_of(str(attachment.get("name") or ""), str(attachment.get("content_type") or ""))
        if kind is None:
            continue
        row = AttachmentScan(
            id=uuid.uuid4(),
            tenant_id=message.tenant_id,
            request_id=message.request_id,
            message_id=message.id,
            attachment_index=index,
            name=str(attachment.get("name") or "")[:255],
            kind=kind,
            status="pending",
            rows=[],
            fields_found=[],
            created_by=SYSTEM_ACTOR,
        )
        if len(rows) >= MAX_FILES:
            row.status, row.reason = "unreadable", "too_many_files"
        rows.append(row)
    session.add_all(rows)
    if rows:
        session.flush()
    return rows


def holding(
    session: Session,
    tenant_id: uuid.UUID,
    request_ids: Iterable[uuid.UUID],
    *,
    now: datetime | None = None,
) -> dict[uuid.UUID, Holding]:
    """The requests among these whose files hold the automatic reply: `deciding` when a
    scan found rows that are not in the details yet (it wins), else `scanning` while a scan
    is pending and younger than `SCAN_WAIT`."""
    ids = list(request_ids)
    if not ids:
        return {}
    now = now or datetime.now(UTC)
    rows = session.execute(
        select(AttachmentScan.request_id, AttachmentScan.status).where(
            AttachmentScan.tenant_id == tenant_id,
            AttachmentScan.request_id.in_(ids),
            or_(
                (AttachmentScan.status == "found") & AttachmentScan.decision.is_(None),
                (AttachmentScan.status == "pending")
                & (AttachmentScan.created_at > now - SCAN_WAIT),
            ),
        )
    ).all()
    result: dict[uuid.UUID, Holding] = {}
    for request_id, status in rows:
        if status == "found":
            result[request_id] = "deciding"
        else:
            result.setdefault(request_id, "scanning")
    return result


def holds_reply(
    session: Session, tenant_id: uuid.UUID, request_id: uuid.UUID, *, now: datetime | None = None
) -> bool:
    """Whether the request's attached files hold its automatic reply (`holding`)."""
    return request_id in holding(session, tenant_id, [request_id], now=now)


def used_files(session: Session, tenant_id: uuid.UUID, request_id: uuid.UUID) -> bool:
    """Rows of the request's files are in its details (`attachments.apply_scans`)."""
    return (
        session.scalar(
            select(AttachmentScan.id)
            .where(
                AttachmentScan.tenant_id == tenant_id,
                AttachmentScan.request_id == request_id,
                AttachmentScan.status == "found",
                AttachmentScan.decision == "continue",
            )
            .limit(1)
        )
        is not None
    )


# Row problems the reply asks the customer to check. A past start date is not here: the
# earliest date is the request's, and the reply already asks again for a past one.
ASKED_PROBLEMS = ("plate_format", "date_invalid")


def flagged_rows(
    session: Session, tenant_id: uuid.UUID, message_id: uuid.UUID
) -> list[tuple[str, int, dict]]:
    """The rows put in the details from this email's files whose plate or start date code
    could not accept: (file name, row number from 1, row), in file then row order. Only the
    email being answered, so a later email (the customer's corrections) is not asked again."""
    scans = session.scalars(
        select(AttachmentScan)
        .where(
            AttachmentScan.tenant_id == tenant_id,
            AttachmentScan.message_id == message_id,
            AttachmentScan.status == "found",
            AttachmentScan.decision == "continue",
        )
        .order_by(AttachmentScan.attachment_index)
    ).all()
    return [
        (scan.name, number, row)
        for scan in scans
        for number, row in enumerate(scan.rows or [], start=1)
        if any(p in ASKED_PROBLEMS for p in row.get("problems", ()))
    ]
