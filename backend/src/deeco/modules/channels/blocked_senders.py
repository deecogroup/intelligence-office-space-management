"""Blocked senders (DC-82, US-02 follow-up).

Staff block an unknown sender that is not a customer (spam, vendors, newsletters), either
the one address or its whole domain. Later mail from it is stored in `inbound_ignored`
(reason `blocked_sender`) at ingest: no request, no AI call, no staff email. Blocking is a
staff action done by code; the AI plays no part. Unblocking affects only new mail.

An address an active member uses is never blocked, and is never ignored at ingest either
(a member added after a domain was blocked still gets through). Addresses stay out of logs
and audit entries (PDPL); the list itself is shown to staff only.
"""

import uuid

from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from deeco.core import audit
from deeco.core.exceptions import BusinessRuleError, ConflictError, NotFoundError
from deeco.modules.channels import statuses
from deeco.modules.channels.models import BlockedSender, Request
from deeco.modules.channels.schemas import BlockedSenderRead, RequestRead, UnblockResult
from deeco.modules.directory import service as directory_service

ADDRESS = "address"
DOMAIN = "domain"
# The note on a request closed by blocking its sender.
CLOSED_NOTE = "Sender blocked"
EMAIL = "email"


def parse(raw: str) -> tuple[str, str]:
    """`(kind, value)` for what staff typed: `name@example.com` is an address,
    `@example.com` or `example.com` a domain. Lower case, trimmed."""
    text = raw.strip().lower()
    if text.startswith("@"):
        kind, value = DOMAIN, text[1:]
    elif "@" in text:
        kind, value = ADDRESS, text
    else:
        kind, value = DOMAIN, text
    if any(c.isspace() for c in value) or not value:
        raise BusinessRuleError("Enter an email address or a domain, without spaces.")
    domain = value.rsplit("@", 1)[-1] if kind == ADDRESS else value
    local = value.rsplit("@", 1)[0] if kind == ADDRESS else "x"
    if (
        not local
        or value.count("@") > (1 if kind == ADDRESS else 0)
        or "." not in domain
        or domain.startswith(".")
        or domain.endswith(".")
    ):
        raise BusinessRuleError(
            "Enter an email address (name@example.com) or a domain (@example.com)."
        )
    return kind, value


def domain_of(address: str) -> str:
    return address.strip().lower().rsplit("@", 1)[-1]


def list_blocked(session: Session, tenant_id: uuid.UUID) -> list[BlockedSenderRead]:
    """The tenant's list, newest first."""
    rows = session.scalars(
        select(BlockedSender)
        .where(BlockedSender.tenant_id == tenant_id)
        .order_by(BlockedSender.created_at.desc(), BlockedSender.value)
    ).all()
    return [BlockedSenderRead.model_validate(row) for row in rows]


def find_block(session: Session, tenant_id: uuid.UUID, sender: str) -> BlockedSenderRead | None:
    """The row that blocks this address: the address itself, else its domain."""
    row = _matching(session, tenant_id, sender)
    return BlockedSenderRead.model_validate(row) if row else None


def is_blocked(session: Session, tenant_id: uuid.UUID, channel: str, sender: str) -> bool:
    """Whether ingest ignores mail from this sender. Email only; an active member's
    address is never ignored."""
    if channel != EMAIL or "@" not in sender:
        return False
    if _matching(session, tenant_id, sender) is None:
        return False
    return directory_service.find_member_by_identity(session, tenant_id, EMAIL, sender) is None


def block(
    session: Session,
    tenant_id: uuid.UUID,
    raw: str,
    *,
    note: str | None,
    actor: str,
) -> BlockedSenderRead:
    """Add an address or domain to the list (Admin > Settings > Blocked senders). Commits.
    Refused for an active member's address, or a domain an active member writes from."""
    kind, value = parse(raw)
    if _row(session, tenant_id, value) is not None:
        raise ConflictError("This sender is already blocked.")
    try:
        row = _add(session, tenant_id, kind, value, note=note, actor=actor)
        audit.record(
            tenant_id=tenant_id,
            actor=actor,
            action="block_sender",
            entity="blocked_sender",
            entity_id=row.id,
            changes={"kind": kind, "has_note": note is not None},
        )
        session.commit()
    except IntegrityError:
        # Blocked from another tab at the same moment.
        session.rollback()
        raise ConflictError("This sender is already blocked.") from None
    return BlockedSenderRead.model_validate(row)


def unblock(
    session: Session, tenant_id: uuid.UUID, blocked_id: uuid.UUID, *, actor: str
) -> UnblockResult:
    """Take an address or domain off the list. Mail ignored meanwhile stays ignored; new mail
    becomes requests again. The requests "Block sender" closed for it go back to
    `unknown_sender` for staff to decide again, unless another entry still blocks their
    sender (a domain after its address is unblocked). Commits, then publishes."""
    from deeco.modules.channels import events, service

    row = session.scalar(
        select(BlockedSender).where(
            BlockedSender.tenant_id == tenant_id, BlockedSender.id == blocked_id
        )
    )
    if row is None:
        raise NotFoundError("Blocked sender not found.")
    kind, value = row.kind, row.value
    session.delete(row)
    session.flush()

    def covered(sender: str) -> bool:
        address = sender.strip().lower()
        hit = address == value if kind == ADDRESS else domain_of(address) == value
        return hit and _matching(session, tenant_id, address) is None

    reopened, matched = service.reopen_blocked_requests(session, tenant_id, covered, actor)
    audit.record(
        tenant_id=tenant_id,
        actor=actor,
        action="unblock_sender",
        entity="blocked_sender",
        entity_id=blocked_id,
        changes={"kind": kind, "reopened_requests": len(reopened)},
    )
    session.commit()
    for event in matched:
        events.publish(event)
    return UnblockResult(reopened_request_ids=reopened)


def block_request_sender(
    session: Session,
    tenant_id: uuid.UUID,
    request_id: uuid.UUID,
    *,
    scope: str,
    note: str | None,
    actor: str,
) -> RequestRead:
    """ "Block sender" on an `unknown_sender` request: add the sender's address (or its
    domain) to the list and close the request as handled manually, note "Sender blocked",
    in one transaction. Nothing is sent to the sender. Already on the list: only closes."""
    # Imported here: `service.ingest` imports this module.
    from deeco.modules.channels import replying, service

    request = session.scalar(
        select(Request).where(Request.tenant_id == tenant_id, Request.id == request_id)
    )
    if request is None:
        raise NotFoundError("Request not found.")
    if request.status != statuses.UNKNOWN_SENDER:
        raise BusinessRuleError("Only a request from an unknown sender can block its sender.")
    sender = request.sender_external_id.strip().lower()
    if "@" not in sender:
        raise BusinessRuleError("This sender has no email address to block.")
    kind, value = (DOMAIN, domain_of(sender)) if scope == DOMAIN else (ADDRESS, sender)
    existing = _row(session, tenant_id, value)
    closed_note = f"{CLOSED_NOTE}: {note}" if note else CLOSED_NOTE
    try:
        row = existing or _add(session, tenant_id, kind, value, note=note, actor=actor)
        replying.close_manually(
            session,
            tenant_id,
            request_id,
            note=closed_note[: replying.MAX_NOTE],
            actor=actor,
            action="block_sender",
            status_reason=statuses.REASON_SENDER_BLOCKED,
        )
        audit.record(
            tenant_id=tenant_id,
            actor=actor,
            action="block_sender",
            entity="blocked_sender",
            entity_id=row.id,
            changes={
                "kind": kind,
                "request_id": str(request_id),
                "already_blocked": existing is not None,
                "has_note": note is not None,
            },
        )
        session.commit()
    except IntegrityError:
        # Blocked from another tab at the same moment.
        session.rollback()
        raise ConflictError("This sender was blocked meanwhile. Reload and try again.") from None
    return service.get_request(session, tenant_id, request_id)


def _add(
    session: Session,
    tenant_id: uuid.UUID,
    kind: str,
    value: str,
    *,
    note: str | None,
    actor: str,
) -> BlockedSender:
    """Flush-only: check the value is not a customer's, then add the row."""
    if kind == ADDRESS:
        if directory_service.find_member_by_identity(session, tenant_id, EMAIL, value):
            raise BusinessRuleError(
                "This address belongs to an active member, so it cannot be blocked."
            )
    elif directory_service.count_active_members_on_email_domain(session, tenant_id, value):
        raise BusinessRuleError(
            "Active members use addresses at this domain, so it cannot be blocked. "
            "Block the one address instead."
        )
    row = BlockedSender(tenant_id=tenant_id, value=value, kind=kind, note=note, created_by=actor)
    session.add(row)
    session.flush()
    return row


def _row(session: Session, tenant_id: uuid.UUID, value: str) -> BlockedSender | None:
    return session.scalar(
        select(BlockedSender).where(
            BlockedSender.tenant_id == tenant_id, BlockedSender.value == value
        )
    )


def _matching(session: Session, tenant_id: uuid.UUID, sender: str) -> BlockedSender | None:
    address = sender.strip().lower()
    if "@" not in address:
        return None
    rows = session.scalars(
        select(BlockedSender).where(
            BlockedSender.tenant_id == tenant_id,
            or_(
                (BlockedSender.kind == ADDRESS) & (BlockedSender.value == address),
                (BlockedSender.kind == DOMAIN) & (BlockedSender.value == domain_of(address)),
            ),
        )
    ).all()
    # The address itself wins over its domain.
    return min(rows, key=lambda r: r.kind != ADDRESS, default=None)
