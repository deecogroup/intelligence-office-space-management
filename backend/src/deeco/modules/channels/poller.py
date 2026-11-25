"""Mailbox polling (#41, US-01): read by the provider's receive time, never by read state.

Each run asks the adapter for mail received since `cursor - overlap`, stores every
message in its own transaction (`service.ingest`, which dedupes), and saves the cursor
after each batch. A crash between storing and saving the cursor re-reads those
messages next time and the dedupe key discards them.

Until the Platform job queue (#21, Thu 26 Nov) lands, `run_worker` is a plain loop; it
then becomes a periodic job calling `poll_account` with the same arguments.
"""

import logging
import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from deeco.core.config import Settings
from deeco.core.tenancy import set_tenant
from deeco.modules.channels import service
from deeco.modules.channels.adapters import ChannelAdapter
from deeco.modules.channels.schemas import ChannelAccountRead

logger = logging.getLogger("deeco.channels.poller")

MIN_BACKOFF_SECONDS = 30
MAX_BACKOFF_SECONDS = 300


@dataclass(frozen=True)
class PollSettings:
    overlap: timedelta = timedelta(minutes=10)
    batch_size: int = 50
    # First run only: mail received before go-live is never read.
    start_at: datetime = field(default_factory=lambda: datetime.now(UTC))

    @classmethod
    def from_settings(cls, settings: Settings) -> "PollSettings":
        start_at = settings.channel_poll_start_at or datetime.now(UTC)
        return cls(
            overlap=timedelta(minutes=settings.channel_poll_overlap_minutes),
            batch_size=settings.channel_poll_batch_size,
            start_at=start_at if start_at.tzinfo else start_at.replace(tzinfo=UTC),
        )


@dataclass
class PollSummary:
    created: int = 0
    added: int = 0
    duplicate: int = 0
    ignored: int = 0
    skipped_locked: bool = False

    def count(self, outcome: str) -> None:
        setattr(self, outcome, getattr(self, outcome) + 1)


def poll_account(
    engine: Engine, adapter: ChannelAdapter, account: ChannelAccountRead, settings: PollSettings
) -> PollSummary:
    """One poll run for one account. Only one runs per account at a time."""
    summary = PollSummary()
    with _account_lock(engine, account.id) as locked:
        if not locked:
            summary.skipped_locked = True
            return summary
        with Session(engine) as session:
            set_tenant(session, account.tenant_id)
            cursor = service.get_poll_cursor(session, account) or settings.start_at
            since = cursor - settings.overlap
            while True:
                result = adapter.poll(account, since, settings.batch_size)
                for message in result.messages:
                    summary.count(service.ingest(session, account, message).outcome)
                if result.next_cursor is None:
                    service.record_poll_success(session, account)
                    break
                service.save_poll_progress(session, account, result.next_cursor)
                if not result.has_more or result.next_cursor <= since:
                    # A full batch all at one instant would not move the window: stop
                    # here; the next run starts from the same cursor.
                    break
                since = result.next_cursor
    # Ids and counts only: no addresses or subjects in logs.
    logger.info(
        "poll account=%s created=%d added=%d duplicate=%d ignored=%d",
        account.id,
        summary.created,
        summary.added,
        summary.duplicate,
        summary.ignored,
    )
    return summary


class _account_lock:
    """A PostgreSQL advisory lock on the account, so two worker replicas never poll the
    same mailbox. SQLite (tests, local) has one process, so no lock is taken."""

    def __init__(self, engine: Engine, account_id: uuid.UUID) -> None:
        self._engine = engine
        self._key = account_id.int % (2**63)
        self._connection = None

    def __enter__(self) -> bool:
        if self._engine.dialect.name != "postgresql":
            return True
        self._connection = self._engine.connect()
        locked = bool(self._connection.scalar(select(func.pg_try_advisory_lock(self._key))))
        self._connection.commit()
        return locked

    def __exit__(self, *exc) -> None:
        if self._connection is not None:
            self._connection.scalar(select(func.pg_advisory_unlock(self._key)))
            self._connection.commit()
            self._connection.close()


def run_worker(
    engine: Engine,
    adapter_for: Callable[[ChannelAccountRead], ChannelAdapter | None],
    settings: PollSettings,
    *,
    interval_seconds: float = 30,
    stop: threading.Event | None = None,
) -> None:
    """Poll every active account every `interval_seconds` until `stop` is set.

    On an error an account waits 30 s, doubling up to 5 minutes; it resets on success.
    """
    stop = stop or threading.Event()
    next_try: dict[uuid.UUID, datetime] = {}
    while not stop.is_set():
        with Session(engine) as session:
            accounts = service.list_active_channel_accounts(session)
        now = datetime.now(UTC)
        for account in accounts:
            if next_try.get(account.id, now) > now:
                continue
            adapter = adapter_for(account)
            if adapter is None:
                # No client for this account here (for example a demo mailbox).
                continue
            try:
                poll_account(engine, adapter, account, settings)
                next_try.pop(account.id, None)
            except Exception as exc:
                with Session(engine) as session:
                    set_tenant(session, account.tenant_id)
                    errors = service.record_poll_error(session, account, type(exc).__name__)
                wait = min(MIN_BACKOFF_SECONDS * 2 ** (errors - 1), MAX_BACKOFF_SECONDS)
                next_try[account.id] = now + timedelta(seconds=wait)
                logger.warning(
                    "poll failed account=%s error=%s retry_in=%ss",
                    account.id,
                    type(exc).__name__,
                    wait,
                )
        stop.wait(interval_seconds)
