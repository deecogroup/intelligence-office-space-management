"""The greeting of a customer email: "Dear <name> - <company>," instead of "Dear Customer,".

The AI and the fixed templates write the generic greeting; code puts the member's name and
company in its place, so the name never goes into a prompt (PDPL). A sender who is not a
known member keeps the generic greeting.
"""

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from deeco.modules.channels.models import Request
from deeco.modules.directory import service as directory_service

# The generic greeting in each language, and the words the personal one starts with.
_GENERIC = (("Dear Customer,", "Dear"), ("Kính gửi Quý khách,", "Kính gửi"))


def personal(body: str, name: str | None, company: str | None) -> str:
    """`body` with its generic first line ("Dear Customer,", "Kính gửi Quý khách,") made
    personal: "Dear Nguyễn Minh Tuấn - Công ty ABC,". Unchanged without a name, or when the
    body does not start with the generic greeting (staff wrote their own)."""
    name = (name or "").strip()
    if not name:
        return body
    who = f"{name} - {company.strip()}" if company and company.strip() else name
    text = body.lstrip()
    for generic, opening in _GENERIC:
        if text[: len(generic)].casefold() == generic.casefold():
            return f"{opening} {who},{text[len(generic) :]}"
    return body


def customer(session: Session, tenant_id: uuid.UUID, request_id: uuid.UUID) -> tuple[str, str]:
    """The request's member name and company name; empty when the sender is not a member."""
    member_id = session.scalar(
        select(Request.member_id).where(Request.tenant_id == tenant_id, Request.id == request_id)
    )
    member = directory_service.get_member(session, tenant_id, member_id) if member_id else None
    if member is None:
        return "", ""
    return member.full_name, member.company.name


def for_request(session: Session, tenant_id: uuid.UUID, request_id: uuid.UUID, body: str) -> str:
    """`personal` with the request's member and company."""
    name, company = customer(session, tenant_id, request_id)
    return personal(body, name, company)
