"""Events Channels raises after a request is stored, for the steps other stories add:
staff notification (US-16 #57), sender match (US-02), labelling (US-03).

Handlers run after the ingest transaction commits, so they always see the stored rows,
and a failing handler never undoes or blocks mail reading. Until the Platform job queue
(#21, Thu 26 Nov) lands they run in-process; afterwards `publish` enqueues one job per
handler with the same payload. Payloads carry ids only, never message text.
"""

import logging
import uuid
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass

logger = logging.getLogger("deeco.channels.events")


@dataclass(frozen=True)
class RequestCreated:
    tenant_id: uuid.UUID
    request_id: uuid.UUID
    message_id: uuid.UUID
    status: str


@dataclass(frozen=True)
class RequestMessageAdded:
    """A message joined an existing request. `reopened` means a customer wrote on a
    closed or waiting request and it is back with staff (US-16 "what changed" email)."""

    tenant_id: uuid.UUID
    request_id: uuid.UUID
    message_id: uuid.UUID
    direction: str
    reopened: bool
    from_status: str
    status: str


Event = RequestCreated | RequestMessageAdded
Handler = Callable[[Event], None]

_handlers: dict[type, list[Handler]] = defaultdict(list)


def subscribe(event_type: type, handler: Handler) -> None:
    _handlers[event_type].append(handler)


def unsubscribe(event_type: type, handler: Handler) -> None:
    _handlers[event_type].remove(handler)


def publish(event: Event) -> None:
    for handler in list(_handlers[type(event)]):
        try:
            handler(event)
        except Exception:
            # Ids only in the log. The queue will retry; for now the error is logged.
            logger.exception(
                "event handler failed event=%s request=%s handler=%s",
                type(event).__name__,
                event.request_id,
                getattr(handler, "__qualname__", handler),
            )
