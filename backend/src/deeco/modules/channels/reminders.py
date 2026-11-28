"""Stale request reminders (US-18 #59).

A request with staff (status group `needs_staff`, which includes the four stall statuses)
and no staff action for the set time gets a reminder email to staff; the same time after
the first, a second and last one, and the request is flagged Overdue on the queue.

- The clock is `requests.waiting_on_staff_since`, kept by `service`: it starts when the
  email arrives or the request comes back to staff, starts again on a staff action
  (`service.record_staff_action`: reply, approve, relabel, note) and stops while the
  request waits on the customer (`needs_info`, `waiting_for_reply`) or is closed. Customer
  follow-ups never move it.
- Calendar time, with a quiet period at night: a reminder that falls due at night goes
  out when the quiet period ends. Working hours are an open question for BeBee.
- Idempotent: the send key is the request, the start of its wait and the reminder number,
  so a repeat run, a retry or a second worker never sends a reminder twice.

Until the Platform job queue (#21) lands, `run_worker` runs the check on a worker thread;
afterwards it is a periodic job with one task per tenant (`remind_tenant`). Emails go to
the staff recipient list (US-16 #57, `notifications.recipients_for`; the parking mailbox
while it is empty). Staff emails are in English; they carry the request number, type and
status, never customer names, addresses or text (PDPL).
"""

import logging
import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from deeco.core import audit
from deeco.core.config import Settings
from deeco.core.exceptions import BusinessRuleError
from deeco.core.tenancy import set_tenant
from deeco.modules.channels import (
    analysis,
    assignment,
    notifications,
    outbound,
    replies,
    service,
    statuses,
)
from deeco.modules.channels.adapters import ChannelAdapter
from deeco.modules.channels.models import (
    REMINDER_DEFAULT_TYPE,
    Request,
    RequestReminderSetting,
)
from deeco.modules.channels.schemas import ChannelAccountRead, ReminderSettingRead

logger = logging.getLogger("deeco.channels.reminders")

SYSTEM_ACTOR = "system:stale_reminders"
MAX_REMINDERS = statuses.MAX_REMINDERS
# CONFIRM with BeBee (US-18): the time before the first reminder, and before the second.
DEFAULT_FIRST_AFTER_MINUTES = 4 * 60
DEFAULT_REPEAT_AFTER_MINUTES = 4 * 60
# Longest wait staff can set: one week.
MAX_MINUTES = 7 * 24 * 60


@dataclass(frozen=True)
class QuietHours:
    """No reminders between `start` and `end`, local time (Vietnam: UTC+7, no summer
    time). `start == end` turns the quiet period off."""

    start: time = time(20, 0)
    end: time = time(7, 0)
    utc_offset_hours: int = 7

    @classmethod
    def from_settings(cls, settings: Settings) -> "QuietHours":
        return cls(
            start=settings.reminder_quiet_start,
            end=settings.reminder_quiet_end,
            utc_offset_hours=settings.reminder_utc_offset_hours,
        )

    @property
    def tz(self) -> timezone:
        return timezone(timedelta(hours=self.utc_offset_hours))

    def is_quiet(self, at: datetime) -> bool:
        local = _utc(at).astimezone(self.tz).time()
        if self.start == self.end:
            return False
        if self.start < self.end:
            return self.start <= local < self.end
        return local >= self.start or local < self.end


def reminder_key(request_id: uuid.UUID, since: datetime, number: int) -> str:
    """One send per request, wait and reminder number."""
    return f"stale-reminder:{request_id}:{since.isoformat()}:{number}"


@dataclass(frozen=True)
class ReminderSent:
    request_id: uuid.UUID
    number: int
    overdue: bool


# Settings


def list_settings(session: Session, tenant_id: uuid.UUID) -> list[ReminderSettingRead]:
    """The times for `default` and every request type; a type without its own row shows
    the default it uses."""
    rows = _setting_rows(session, tenant_id)
    default = rows.get(REMINDER_DEFAULT_TYPE)
    base = ReminderSettingRead(
        request_type=REMINDER_DEFAULT_TYPE,
        first_after_minutes=default.first_after_minutes if default else DEFAULT_FIRST_AFTER_MINUTES,
        repeat_after_minutes=default.repeat_after_minutes
        if default
        else DEFAULT_REPEAT_AFTER_MINUTES,
        inherited=default is None,
    )
    result = [base]
    for request_type in analysis.REQUEST_TYPES:
        row = rows.get(request_type)
        result.append(
            ReminderSettingRead(
                request_type=request_type,
                first_after_minutes=row.first_after_minutes if row else base.first_after_minutes,
                repeat_after_minutes=row.repeat_after_minutes if row else base.repeat_after_minutes,
                inherited=row is None,
            )
        )
    return result


def set_setting(
    session: Session,
    tenant_id: uuid.UUID,
    request_type: str,
    *,
    first_after_minutes: int | None,
    repeat_after_minutes: int | None,
    actor: str,
) -> list[ReminderSettingRead]:
    """Set the times for a type, or for `default`. Both empty removes a type's own times,
    so it follows the default again (the default goes back to the code default). Commits."""
    if request_type != REMINDER_DEFAULT_TYPE and request_type not in analysis.REQUEST_TYPES:
        raise BusinessRuleError(f"Unknown request type: {request_type}")
    row = _setting_rows(session, tenant_id).get(request_type)
    if first_after_minutes is None and repeat_after_minutes is None:
        if row is not None:
            session.delete(row)
            _audit_setting(tenant_id, actor, request_type, row.id, None, None)
        session.commit()
        return list_settings(session, tenant_id)
    if first_after_minutes is None or repeat_after_minutes is None:
        raise BusinessRuleError("Set both times, or neither to use the default.")
    for minutes in (first_after_minutes, repeat_after_minutes):
        if not 1 <= minutes <= MAX_MINUTES:
            raise BusinessRuleError("A reminder time is between 1 minute and 7 days.")
    if row is None:
        row = RequestReminderSetting(
            tenant_id=tenant_id, request_type=request_type, created_by=actor
        )
        session.add(row)
    row.first_after_minutes = first_after_minutes
    row.repeat_after_minutes = repeat_after_minutes
    session.flush()
    _audit_setting(
        tenant_id, actor, request_type, row.id, first_after_minutes, repeat_after_minutes
    )
    session.commit()
    return list_settings(session, tenant_id)


def _audit_setting(
    tenant_id: uuid.UUID,
    actor: str,
    request_type: str,
    setting_id: uuid.UUID,
    first: int | None,
    repeat: int | None,
) -> None:
    audit.record(
        tenant_id=tenant_id,
        actor=actor,
        action="set_reminder_times",
        entity="request_reminder_setting",
        entity_id=setting_id,
        changes={
            "request_type": request_type,
            "first_after_minutes": first,
            "repeat_after_minutes": repeat,
        },
    )


def _setting_rows(session: Session, tenant_id: uuid.UUID) -> dict[str, RequestReminderSetting]:
    rows = session.scalars(
        select(RequestReminderSetting).where(RequestReminderSetting.tenant_id == tenant_id)
    )
    return {row.request_type: row for row in rows}


# The check


def remind_tenant(
    session: Session,
    account: ChannelAccountRead,
    adapter: ChannelAdapter,
    *,
    now: datetime | None = None,
    quiet: QuietHours | None = None,
    app_base_url: str | None = None,
    group_recipients: dict[str, list[str]] | None = None,
) -> list[ReminderSent]:
    """Send the reminders that are due for the account's tenant; returns what was sent.
    One task per tenant. Commits per reminder, so a failed send leaves the rest done.
    A request assigned to a group (US-15) reminds that group (`group_recipients`), with
    the same times; without addresses for the group, staff get it."""
    now = _utc(now or datetime.now(UTC))
    quiet = quiet or QuietHours()
    if quiet.is_quiet(now):
        return []
    tenant_id = account.tenant_id
    times = {s.request_type: s for s in list_settings(session, tenant_id)}
    candidates = session.scalars(
        select(Request.id)
        .where(
            Request.tenant_id == tenant_id,
            Request.status.in_(statuses.GROUPS[statuses.GROUP_NEEDS_STAFF]),
            Request.waiting_on_staff_since.is_not(None),
            Request.reminder_count < MAX_REMINDERS,
        )
        .order_by(Request.request_number)
    ).all()
    session.rollback()
    sent: list[ReminderSent] = []
    for request_id in candidates:
        try:
            result = _remind(
                session,
                account,
                adapter,
                request_id,
                times,
                now,
                quiet,
                app_base_url,
                group_recipients or {},
            )
        except Exception as exc:
            session.rollback()
            # Ids and the error type only; the next run tries again with the same key.
            logger.warning(
                "stale reminder failed tenant=%s request=%s error=%s",
                tenant_id,
                request_id,
                type(exc).__name__,
            )
            continue
        if result is not None:
            sent.append(result)
    return sent


def _remind(
    session: Session,
    account: ChannelAccountRead,
    adapter: ChannelAdapter,
    request_id: uuid.UUID,
    times: dict[str, ReminderSettingRead],
    now: datetime,
    quiet: QuietHours,
    app_base_url: str | None,
    group_recipients: dict[str, list[str]],
) -> ReminderSent | None:
    request = _load(session, account.tenant_id, request_id)
    if request is None or not _due(request, times, now):
        session.rollback()
        return None
    number = request.reminder_count + 1
    since = _utc(request.waiting_on_staff_since)
    key = reminder_key(request.id, since, number)
    subject, body = _email(request, number, since, quiet, app_base_url)
    group = request.assigned_group
    to = (group and group_recipients.get(group)) or notifications.recipients_for(
        session, account.tenant_id, account
    )
    # Commits the claim before sending; a repeat with the same key never sends again.
    result = outbound.send_new(
        session,
        account,
        adapter,
        to=to,
        subject=subject,
        body=body,
        idempotency_key=key,
        actor=SYSTEM_ACTOR,
        request_id=request.id,
    )
    if result.status != "sent":
        session.rollback()
        logger.warning(
            "stale reminder not sent tenant=%s request=%s status=%s",
            account.tenant_id,
            request_id,
            result.status,
        )
        return None
    # Count it only if the wait is still the one the email was about.
    request = _load(session, account.tenant_id, request_id, lock=True)
    if (
        request is None
        or request.waiting_on_staff_since is None
        or _utc(request.waiting_on_staff_since) != since
        or request.reminder_count != number - 1
    ):
        session.rollback()
        return None
    request.reminder_count = number
    request.last_reminder_at = now
    overdue = number >= MAX_REMINDERS
    audit.record(
        tenant_id=account.tenant_id,
        actor=SYSTEM_ACTOR,
        action="flag_overdue" if overdue else "stale_reminder",
        entity="request",
        entity_id=request.id,
        changes={"reminder": number, "outbound_id": result.outbound_id},
    )
    session.commit()
    return ReminderSent(request_id=request_id, number=number, overdue=overdue)


def _due(request: Request, times: dict[str, ReminderSettingRead], now: datetime) -> bool:
    if (
        statuses.STATUS_GROUP[request.status] != statuses.GROUP_NEEDS_STAFF
        or request.waiting_on_staff_since is None
        or request.reminder_count >= MAX_REMINDERS
    ):
        return False
    setting = times.get(request.type or REMINDER_DEFAULT_TYPE, times[REMINDER_DEFAULT_TYPE])
    if request.reminder_count == 0:
        due_at = _utc(request.waiting_on_staff_since) + timedelta(
            minutes=setting.first_after_minutes
        )
    else:
        last = request.last_reminder_at or request.waiting_on_staff_since
        due_at = _utc(last) + timedelta(minutes=setting.repeat_after_minutes)
    return now >= due_at


def _email(
    request: Request,
    number: int,
    since: datetime,
    quiet: QuietHours,
    app_base_url: str | None,
) -> tuple[str, str]:
    """Staff email, English (internal). Number, type, status and times only."""
    type_label = replies.type_label(request.type) if request.type else "Not labelled yet"
    status_label = request.status.replace("_", " ").capitalize()
    local_since = since.astimezone(quiet.tz)
    offset = f"UTC{quiet.utc_offset_hours:+d}"
    last = number >= MAX_REMINDERS
    # US-15: a request assigned to a group waits for that group, not for staff.
    who = request.assigned_group or "staff"
    subject = (
        f"Overdue: request #{request.request_number} still has no {who} action"
        if last
        else f"Reminder: request #{request.request_number} is waiting for {who}"
    )
    lines = [
        f"Request #{request.request_number} has had no {who} action since "
        f"{local_since:%d/%m/%Y %H:%M} ({offset}).",
        "",
        f"Type: {type_label}",
        f"Status: {status_label}",
        *([f"Assigned to: {request.assigned_group}"] if request.assigned_group else []),
        "",
        "This was the last reminder. The request is now flagged Overdue on Service requests."
        if last
        else f"Reminder {number} of {MAX_REMINDERS}. If no one acts, the next reminder flags "
        "the request Overdue on Service requests.",
    ]
    if app_base_url:
        lines += ["", f"Open the request: {app_base_url.rstrip('/')}/requests?request={request.id}"]
    return subject, "\n".join(lines)


def _load(
    session: Session, tenant_id: uuid.UUID, request_id: uuid.UUID, *, lock: bool = False
) -> Request | None:
    query = select(Request).where(Request.tenant_id == tenant_id, Request.id == request_id)
    if lock:
        query = query.with_for_update()
    return session.scalar(query)


def _utc(value: datetime) -> datetime:
    # SQLite gives naive datetimes back; they are stored as UTC.
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


# Worker loop, until the job queue (#21)


def run_once(
    engine: Engine,
    adapter_for: Callable[[ChannelAccountRead], ChannelAdapter | None],
    *,
    quiet: QuietHours,
    app_base_url: str | None,
    now: datetime | None = None,
    group_recipients: dict[str, list[str]] | None = None,
) -> list[ReminderSent]:
    """One pass over every tenant with an active mailbox (one per tenant). Until #20's
    `list_active_tenants`, the tenants come from the channel account registry."""
    with Session(engine) as session:
        accounts = service.list_active_channel_accounts(session)
    seen: set[uuid.UUID] = set()
    sent: list[ReminderSent] = []
    for account in accounts:
        if account.tenant_id in seen or account.channel != "email":
            continue
        adapter = adapter_for(account)
        if adapter is None:
            continue
        seen.add(account.tenant_id)
        with Session(engine) as session:
            set_tenant(session, account.tenant_id)
            sent += remind_tenant(
                session,
                account,
                adapter,
                now=now,
                quiet=quiet,
                app_base_url=app_base_url,
                group_recipients=group_recipients,
            )
    return sent


def run_worker(
    engine: Engine,
    adapter_for: Callable[[ChannelAccountRead], ChannelAdapter | None],
    settings: Settings,
    *,
    stop: threading.Event,
) -> None:
    """Check every `reminder_check_interval_seconds` until `stop` is set."""
    quiet = QuietHours.from_settings(settings)
    groups = assignment.group_recipients(settings)
    while not stop.is_set():
        try:
            run_once(
                engine,
                adapter_for,
                quiet=quiet,
                app_base_url=settings.app_base_url,
                group_recipients=groups,
            )
        except Exception as exc:
            logger.warning("stale reminder pass failed error=%s", type(exc).__name__)
        stop.wait(settings.reminder_check_interval_seconds)
