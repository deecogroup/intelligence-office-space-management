"""Events Channels raises after a request is stored, for the steps other stories add:
staff notification (US-16 #57), labelling (US-03), drafting (US-04 listens to
`RequestLabelled`) and the free-space check (US-05 listens to `RequestLabelled` and
`RequestDetailsUpdated`). The sender is matched (US-02) before `RequestCreated` is raised, so
its `status` already says whether the flow may continue: labelling picks up `RequestCreated`
and `SenderMatched` with status `new`.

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
from typing import Literal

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


@dataclass(frozen=True)
class SenderUnknown:
    """No active member matches the sender (US-02): the request waits in
    `unknown_sender`, no AI draft is made, and staff are notified (US-16 #57)."""

    tenant_id: uuid.UUID
    request_id: uuid.UUID
    reason: str


@dataclass(frozen=True)
class SenderMatched:
    """A request that waited in `unknown_sender` now has its member and company, so the
    flow continues (labelling, US-03). `status` is where it resumed: `new` or `no_text`."""

    tenant_id: uuid.UUID
    request_id: uuid.UUID
    member_id: uuid.UUID
    company_id: uuid.UUID
    status: str


@dataclass(frozen=True)
class RequestLabelled:
    """The AI labelled a request (US-03); the next step (drafting, US-04) can start."""

    tenant_id: uuid.UUID
    request_id: uuid.UUID
    ai_result_id: uuid.UUID
    type: str


@dataclass(frozen=True)
class RequestNotLabelled:
    """The AI call gave up (`ai_timeout` or `ai_invalid`): the request waits in
    `not_labelled` and staff are notified (US-16 #57). No downstream step starts."""

    tenant_id: uuid.UUID
    request_id: uuid.UUID
    reason: str


@dataclass(frozen=True)
class RequestRelabelled:
    """Staff set a different type (US-03). `from_type` is empty when there was none."""

    tenant_id: uuid.UUID
    request_id: uuid.UUID
    correction_id: uuid.UUID
    from_type: str | None
    to_type: str


@dataclass(frozen=True)
class RequestDetailsUpdated:
    """The details of a labelled request were read again: a customer reply (US-04, US-06)
    or a staff relabel. The free-space check (US-05) runs again; after a reply the draft is
    written again (US-06: the next question, or the next step once nothing is missing)."""

    tenant_id: uuid.UUID
    request_id: uuid.UUID
    # None after an attached file's rows were used (no AI result is stored for it).
    ai_result_id: uuid.UUID | None
    # `attachment`: the rows read from an attached file went in the details (US-32 #99).
    source: Literal["reply", "relabel", "attachment"] = "reply"
    # After a reply: the customer message read, and the detail fields (`analysis.FIELDS`)
    # whose value changed, for the staff "what changed" line (US-16 #57).
    message_id: uuid.UUID | None = None
    changed: tuple[str, ...] = ()


@dataclass(frozen=True)
class AvailabilityChecked:
    """Code checked for a free space for a New space request (US-05). `free_count` 0 is
    where the waitlist (US-08 #49) starts."""

    tenant_id: uuid.UUID
    request_id: uuid.UUID
    check_id: uuid.UUID
    vehicle_type: str
    free_count: int


@dataclass(frozen=True)
class WaitlistJoined:
    """No space was free, so the request joined the waitlist, or found the customer already
    on it (US-08 #49). Raised with the check that found no space. The customer gets "no
    space, you are #N" and staff a notice (`waitlist.py`); both are sent once per request.
    `outcome` is Parking's: `joined`, `already_waiting` or `same_request`."""

    tenant_id: uuid.UUID
    request_id: uuid.UUID
    entry_id: uuid.UUID
    outcome: str


@dataclass(frozen=True)
class DraftWritten:
    """An automatic draft (trigger `auto` or `reply`) is the request's current draft. The
    worker sends it to the customer (`auto_reply.py`, DC-41)."""

    tenant_id: uuid.UUID
    request_id: uuid.UUID
    draft_id: uuid.UUID


@dataclass(frozen=True)
class AttachmentsSettled:
    """The request's attached files no longer hold its automatic reply (US-32 #99): every
    scan finished and none found rows to use. The reply the request waited for can be
    drafted and sent. (Rows used raise `RequestDetailsUpdated` with source `attachment`.)"""

    tenant_id: uuid.UUID
    request_id: uuid.UUID


Event = (
    RequestCreated
    | RequestMessageAdded
    | SenderUnknown
    | SenderMatched
    | RequestLabelled
    | RequestNotLabelled
    | RequestRelabelled
    | RequestDetailsUpdated
    | AvailabilityChecked
    | WaitlistJoined
    | DraftWritten
    | AttachmentsSettled
)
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
