"""Assign a request to a group besides staff, and hand it back (US-15 #56).

Version 1 has one group, `accounting`: a fee dispute the recheck (US-13) cannot settle.
Billing decides when (it owns the notice and the recheck) and calls these through the
module's public functions; Channels owns the request, its reply and the emails.

- `assign_to_group`: sends the holding reply staff approved to the customer (US-17,
  `replying.send_staff_reply`, one email per idempotency key), assigns the request, keeps
  it with staff (`needs_review`) so the US-18 reminder clock runs, and emails the group
  (`notifications.notify`, event `assigned`, sent to the group's addresses).
- `hand_back`: the group is done; the request goes back to staff with the group's note and
  the reminder clock starts again for staff.

While assigned, US-18 reminders go to the group (`reminders.remind_tenant` with
`group_recipients`), with the same times and quiet hours as other requests.
The group's addresses are the settings list (`BILLING_ACCOUNTING_EMAILS`, DC-55 decision 1)
until Platform has roles.
"""

import uuid
from collections.abc import Callable
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from deeco.core import audit
from deeco.core.config import Settings
from deeco.core.exceptions import BusinessRuleError, NotFoundError
from deeco.modules.channels import notifications, replying, service, statuses
from deeco.modules.channels.adapters import ChannelAdapter
from deeco.modules.channels.models import ASSIGNED_GROUPS, Request
from deeco.modules.channels.schemas import ChannelAccountRead, RequestRead

ACCOUNTING = "accounting"
GROUP_NAMES = {ACCOUNTING: "accounting"}
MAX_NOTE = 1000


def group_recipients(settings: Settings) -> dict[str, list[str]]:
    """Each group's addresses, lower-cased, from the settings."""
    emails = [e.strip().lower() for e in settings.billing_accounting_emails.split(",")]
    return {ACCOUNTING: sorted({e for e in emails if e})}


def assigned_key(request_id: uuid.UUID, assigned_at: datetime) -> str:
    """One group email per assignment."""
    return f"assigned:{request_id}:{_utc(assigned_at).isoformat()}"


def assign_to_group(
    session: Session,
    tenant_id: uuid.UUID,
    request_id: uuid.UUID,
    *,
    group: str,
    holding_reply: str,
    idempotency_key: str,
    recipients: list[str],
    email_subject: str,
    email_body: str,
    actor: str,
    adapter_for: Callable[[ChannelAccountRead], ChannelAdapter | None],
) -> RequestRead:
    """Send the holding reply, assign the request to `group` and email the group. Commits.

    Asking again (a double click, a retry after an error) sends neither email twice: the
    reply has its idempotency key, the group email its assignment key."""
    if group not in ASSIGNED_GROUPS:
        raise BusinessRuleError(f"Unknown group: {group}")
    if not recipients:
        raise BusinessRuleError(f"No {GROUP_NAMES[group]} email address is set up.")
    request = _request(session, tenant_id, request_id)
    if request.assigned_group not in (None, group):
        raise BusinessRuleError(f"This request is already assigned to {request.assigned_group}.")
    if request.assigned_group is None:
        session.rollback()
        # Commits; a failed send raises and nothing is assigned.
        replying.send_staff_reply(
            session,
            tenant_id,
            request_id,
            body=holding_reply,
            outcome="waiting_for_reply",
            idempotency_key=idempotency_key,
            actor=actor,
            adapter_for=adapter_for,
        )
        request = _request(session, tenant_id, request_id, lock=True)
        if request.assigned_group is None:
            _assign(session, request, group, actor)
            session.commit()
    request = _request(session, tenant_id, request_id)
    assert request.assigned_at is not None
    key = assigned_key(request.id, request.assigned_at)
    session.rollback()
    # Commits the claim first; a failed send stays `pending` and the worker retries it.
    notifications.notify(
        session,
        tenant_id,
        adapter_for,
        event_type=notifications.ASSIGNED,
        request_id=request_id,
        key=key,
        subject=email_subject,
        body=email_body,
        to=recipients,
    )
    return service.get_request(session, tenant_id, request_id)


def hand_back(
    session: Session,
    tenant_id: uuid.UUID,
    request_id: uuid.UUID,
    *,
    group: str,
    note: str,
    actor: str,
) -> None:
    """The group is done: the request goes back to staff with the note. Flush-only; the
    caller commits with its own change (for example accounting's outcome)."""
    note = note.strip()
    if not note:
        raise BusinessRuleError("Write a short note for staff.")
    if len(note) > MAX_NOTE:
        raise BusinessRuleError(f"Keep the note under {MAX_NOTE} characters.")
    request = _request(session, tenant_id, request_id, lock=True)
    if request.assigned_group != group:
        raise BusinessRuleError(f"This request is not assigned to {GROUP_NAMES.get(group, group)}.")
    request.assigned_group = None
    request.assigned_at = None
    request.handback_note = note
    if statuses.STATUS_GROUP[request.status] != statuses.GROUP_NEEDS_STAFF:
        service.set_request_status(
            session,
            tenant_id,
            request_id,
            statuses.NEEDS_REVIEW,
            actor,
            reason=statuses.REASON_HANDED_BACK,
        )
    # Staff have it again: their reminder clock starts now.
    service.record_staff_action(request)
    audit.record(
        tenant_id=tenant_id,
        actor=actor,
        action="hand_back_request",
        entity="request",
        entity_id=request_id,
        changes={"group": group, "note_length": len(note)},
    )
    session.flush()


def _assign(session: Session, request: Request, group: str, actor: str) -> None:
    now = datetime.now(UTC)
    request.assigned_group = group
    request.assigned_at = now
    request.handback_note = None
    # Still with staff (the queue and the reminders), now waiting on the group.
    service.set_request_status(
        session,
        request.tenant_id,
        request.id,
        statuses.NEEDS_REVIEW,
        actor,
        reason=statuses.REASON_ASSIGNED,
    )
    # The group's reminder clock starts now (US-18 times and quiet hours).
    service.record_staff_action(request, now)
    audit.record(
        tenant_id=request.tenant_id,
        actor=actor,
        action="assign_request",
        entity="request",
        entity_id=request.id,
        changes={"group": group},
    )


def _request(
    session: Session, tenant_id: uuid.UUID, request_id: uuid.UUID, *, lock: bool = False
) -> Request:
    query = select(Request).where(Request.tenant_id == tenant_id, Request.id == request_id)
    if lock:
        query = query.with_for_update()
    request = session.scalar(query)
    if request is None:
        raise NotFoundError("Request not found.")
    return request


def _utc(value: datetime) -> datetime:
    # SQLite gives naive datetimes back; they are stored as UTC.
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
