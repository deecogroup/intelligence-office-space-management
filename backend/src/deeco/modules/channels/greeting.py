"""The greeting of a customer email: "Dear <name> - <company>," instead of "Dear Customer,".

The AI and the fixed templates write the generic greeting; code puts the sender's name (the
From display name, else the member's name) and the member's company in its place, so the
name never goes into a prompt (PDPL). A sender who is not a known member keeps the generic
greeting.
"""

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from deeco.modules.channels.models import Request, RequestMessage
from deeco.modules.directory import service as directory_service

# The generic greeting in each language, and the words the personal one starts with.
_GENERIC = (("Dear Customer,", "Dear"), ("Kính gửi Quý khách,", "Kính gửi"))


def personal(body: str, name: str | None, company: str | None) -> str:
    """`body` with its generic first line ("Dear Customer,", "Kính gửi Quý khách,") made
    personal: "Dear Nguyễn Minh Tuấn - Công ty ABC,". Unchanged without a name, or when the
    body does not start with the generic greeting (staff wrote their own)."""
    who = _who(name, company)
    if not who:
        return body
    text = body.lstrip()
    for generic, opening in _GENERIC:
        if text[: len(generic)].casefold() == generic.casefold():
            return f"{opening} {who},{text[len(generic) :]}"
    return body


def _who(name: str | None, company: str | None) -> str:
    """ "Nguyễn Minh Tuấn - Công ty ABC" (the name alone without a company); empty without
    a name."""
    name = (name or "").strip()
    if not name:
        return ""
    return f"{name} - {company.strip()}" if company and company.strip() else name


def addressee(session: Session, tenant_id: uuid.UUID, request_id: uuid.UUID) -> str | None:
    """Who a reply to the request greets ("Quoc Bao - Norrin Vietnam"), for the staff app to
    show a code-built confirmation as it will be sent; None when the greeting stays generic."""
    return _who(*customer(session, tenant_id, request_id)) or None


def customer(session: Session, tenant_id: uuid.UUID, request_id: uuid.UUID) -> tuple[str, str]:
    """Who the reply greets: the name the sender signs their email with (the From display
    name), and the company of the request's member. Several people may write from one
    address (a shared or reused mailbox), so the member's own name is only the fallback,
    for an email without a display name. Both empty when the sender is not a member."""
    member_id = session.scalar(
        select(Request.member_id).where(Request.tenant_id == tenant_id, Request.id == request_id)
    )
    member = directory_service.get_member(session, tenant_id, member_id) if member_id else None
    if member is None:
        return "", ""
    return sender_name(session, tenant_id, request_id) or member.full_name, member.company.name


def sender_name(session: Session, tenant_id: uuid.UUID, request_id: uuid.UUID) -> str:
    """The display name of the request's latest inbound email from the request's sender
    address ("Quoc Bao" from `Quoc Bao <bao@example.com>`); empty when none has one. A name
    that is only an address is not a name. Someone else replying in the thread is not who
    the request's member and company are."""
    address = select(Request.sender_external_id).where(
        Request.tenant_id == tenant_id, Request.id == request_id
    )
    names = session.scalars(
        select(RequestMessage.sender_name)
        .where(
            RequestMessage.tenant_id == tenant_id,
            RequestMessage.request_id == request_id,
            RequestMessage.direction == "in",
            RequestMessage.sender_external_id == address.scalar_subquery(),
            RequestMessage.sender_name.is_not(None),
        )
        .order_by(RequestMessage.received_at.desc())
    )
    for name in names:
        name = " ".join(name.strip().strip("\"'").split())
        if name and "@" not in name:
            return name
    return ""


def for_request(session: Session, tenant_id: uuid.UUID, request_id: uuid.UUID, body: str) -> str:
    """`personal` with the request's member and company."""
    name, company = customer(session, tenant_id, request_id)
    return personal(body, name, company)
