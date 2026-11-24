"""Continue a stalled request from the step that stopped it (#38).

`resume_request` is the one entry point for staff ("Continue") and for the events that
resolve a stall. It does nothing when the request is no longer stalled, so it is safe to
run twice. Each stall status has a resolver:

- `no_text`: continues once a customer message with text is on the request.
- `unknown_sender`: re-runs the sender match (US-02).
- `not_labelled`: asks the AI again (US-03).
- `not_authorised`: no resolver yet; staff handle it.

After a resolver moves the request to `new`, labelling runs straight away, so the request
is labelled even where no event handler is registered (the API process, until the job
queue in #21). `label_request` skips a request that a handler already labelled.
"""

import logging
import uuid
from collections.abc import Callable

from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from deeco.core.config import Settings
from deeco.core.tenancy import set_tenant
from deeco.modules.channels import events, labelling, llm, service, stall_guide, statuses
from deeco.modules.channels.models import Request, RequestMessage
from deeco.modules.channels.schemas import RequestRead
from deeco.modules.channels.service import SYSTEM_ACTOR

logger = logging.getLogger("deeco.channels.resume")


def resume_request(
    session: Session,
    tenant_id: uuid.UUID,
    request_id: uuid.UUID,
    *,
    actor: str,
    settings: Settings,
    transport: llm.Transport | None = None,
) -> RequestRead:
    """Continue a stalled request. Returns the request as it is afterwards; unchanged when
    it is not stalled, or when the stall is not resolved yet (for example the sender is
    still unknown)."""
    request = service.get_request(session, tenant_id, request_id)
    if not stall_guide.is_stalled(request.status):
        session.rollback()
        return request
    if request.status == statuses.UNKNOWN_SENDER:
        service.match_sender(session, tenant_id, request_id, actor)
    elif request.status == statuses.NO_TEXT:
        _continue_with_text(session, tenant_id, request_id, actor)
    elif request.status == statuses.NOT_LABELLED:
        labelling.label_request(
            session,
            tenant_id,
            request_id,
            settings=settings,
            trigger="retry",
            actor=actor,
            transport=transport,
        )
        return service.get_request(session, tenant_id, request_id)
    else:
        # `not_authorised`: no resolver yet.
        session.rollback()
        return request
    if service.get_request(session, tenant_id, request_id).status == statuses.NEW:
        labelling.label_request(
            session, tenant_id, request_id, settings=settings, actor=actor, transport=transport
        )
    return service.get_request(session, tenant_id, request_id)


def _continue_with_text(
    session: Session, tenant_id: uuid.UUID, request_id: uuid.UUID, actor: str
) -> None:
    """A `no_text` request moves to `new` once a customer message with text is on it."""
    request = session.scalar(
        select(Request)
        .where(Request.tenant_id == tenant_id, Request.id == request_id)
        .with_for_update()
    )
    if request is None or request.status != statuses.NO_TEXT:
        session.rollback()
        return
    has_text = session.scalar(
        select(RequestMessage.id)
        .where(
            RequestMessage.tenant_id == tenant_id,
            RequestMessage.request_id == request_id,
            RequestMessage.direction == "in",
            RequestMessage.has_text.is_(True),
        )
        .limit(1)
    )
    if has_text is None:
        session.rollback()
        return
    service.set_request_status(
        session, tenant_id, request_id, statuses.NEW, actor, reason=statuses.REASON_TEXT_RECEIVED
    )
    session.commit()


def register(
    engine: Engine, settings: Settings, *, transport: llm.Transport | None = None
) -> Callable[[], None]:
    """Resolve `no_text` when the customer replies with text. Returns a function that
    unsubscribes. (`unknown_sender` resumes through `service.match_senders`, and
    `not_labelled` through staff or the job queue's retry, #21.)"""

    def on_message_added(event: events.Event) -> None:
        assert isinstance(event, events.RequestMessageAdded)
        if event.direction != "in" or event.from_status != statuses.NO_TEXT:
            return
        with Session(engine) as session:
            set_tenant(session, event.tenant_id)
            resume_request(
                session,
                event.tenant_id,
                event.request_id,
                actor=SYSTEM_ACTOR,
                settings=settings,
                transport=transport,
            )

    events.subscribe(events.RequestMessageAdded, on_message_added)

    def unsubscribe() -> None:
        events.unsubscribe(events.RequestMessageAdded, on_message_added)

    return unsubscribe
