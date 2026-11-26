"""Catch up on AI steps whose event was lost, until the job queue (#21).

Events run in the process that raised them, and only the worker has the AI handlers. A
step started from the staff app (a sender matched from the Directory, "Ask the AI again")
raises its event in the API, where nothing listens, so the request waits in `new` for
ever. Each pass the worker looks for requests ready for the AI that have not moved for
`GRACE` and runs the step itself: labelling for a matched request with no type, the
free-space check and the draft for a labelled one with no draft.

Each pick is cheap to repeat: labelling and drafting check the request before calling
the AI, and a failed call leaves a stall or a failed draft, which is never picked again.
"""

import logging
import threading
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import exists, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from deeco.core.config import Settings
from deeco.core.tenancy import set_tenant
from deeco.modules.channels import availability, drafting, labelling, llm, service, statuses
from deeco.modules.channels.models import ReplyDraft, Request

logger = logging.getLogger("deeco.channels.catch_up")

# Long enough for the worker's own handlers to finish a request they already started.
GRACE = timedelta(minutes=2)
# Older requests are left to staff, so a first run never sweeps the whole history.
MAX_AGE = timedelta(days=7)
# A pass handles at most this many requests per tenant; the next pass takes the rest.
BATCH = 20


def to_label(session: Session, tenant_id: uuid.UUID, now: datetime) -> list[uuid.UUID]:
    """Matched requests in `new` the AI has not labelled."""
    return list(
        session.scalars(
            select(Request.id)
            .where(
                Request.tenant_id == tenant_id,
                Request.status == statuses.NEW,
                Request.member_id.is_not(None),
                Request.type.is_(None),
                Request.updated_at < now - GRACE,
                Request.created_at > now - MAX_AGE,
            )
            .order_by(Request.created_at)
            .limit(BATCH)
        )
    )


def to_draft(session: Session, tenant_id: uuid.UUID, now: datetime) -> list[uuid.UUID]:
    """Labelled requests in `new` with no draft at all (not even a failed one)."""
    has_draft = exists().where(
        ReplyDraft.tenant_id == tenant_id, ReplyDraft.request_id == Request.id
    )
    return list(
        session.scalars(
            select(Request.id)
            .where(
                Request.tenant_id == tenant_id,
                Request.status == statuses.NEW,
                Request.member_id.is_not(None),
                Request.type.is_not(None),
                ~has_draft,
                Request.updated_at < now - GRACE,
                Request.created_at > now - MAX_AGE,
            )
            .order_by(Request.created_at)
            .limit(BATCH)
        )
    )


def catch_up_tenant(
    session: Session,
    tenant_id: uuid.UUID,
    *,
    settings: Settings,
    now: datetime | None = None,
    transport: llm.Transport | None = None,
) -> int:
    """One pass for one tenant. Returns how many requests were picked up. Labelling here
    raises `RequestLabelled` in this process, so the worker's handlers check and draft."""
    now = now or datetime.now(UTC)
    labelled = to_label(session, tenant_id, now)
    session.rollback()
    for request_id in labelled:
        logger.info("catch up label request=%s", request_id)
        labelling.label_request(
            session, tenant_id, request_id, settings=settings, transport=transport
        )
    drafted = to_draft(session, tenant_id, now)
    session.rollback()
    for request_id in drafted:
        logger.info("catch up draft request=%s", request_id)
        availability.check_request(session, tenant_id, request_id, trigger="labelled")
        drafting.draft_request(
            session, tenant_id, request_id, settings=settings, transport=transport
        )
    return len(labelled) + len(drafted)


def run_once(engine: Engine, settings: Settings, *, now: datetime | None = None) -> int:
    """One pass over every tenant with an active mailbox, like the reminders."""
    with Session(engine) as session:
        accounts = service.list_active_channel_accounts(session)
    picked = 0
    for tenant_id in {a.tenant_id for a in accounts}:
        with Session(engine) as session:
            set_tenant(session, tenant_id)
            picked += catch_up_tenant(session, tenant_id, settings=settings, now=now)
    return picked


def run_worker(engine: Engine, settings: Settings, *, stop: threading.Event) -> None:
    """A pass every `channel_poll_interval_seconds` until `stop` is set."""
    while not stop.is_set():
        try:
            run_once(engine, settings)
        except Exception as exc:
            logger.warning("catch up pass failed error=%s", type(exc).__name__)
        stop.wait(settings.channel_poll_interval_seconds)
