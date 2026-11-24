"""Shared by the demo scripts: make each demo sender a Directory member.

Since US-02 (#43) a request from an address that is not an active member stops at
"Unknown sender" and is never labelled or drafted. The demos send from fictional
`@tenant-co.example` addresses, so they add those senders first, through Directory's
public service, into one demo company. Safe to run again: existing members are kept.
"""

import uuid
from collections.abc import Iterable

from sqlalchemy.orm import Session

from deeco.modules.directory import service as directory
from deeco.modules.directory.schemas import CompanyCreate, MemberCreate

DEMO_COMPANY = "Demo customers (sample data)"


def ensure_demo_members(session: Session, tenant_id: uuid.UUID, emails: Iterable[str]) -> None:
    """Every address in `emails` is an active member afterwards (of the demo company when
    it was missing). Commits through Directory's service."""
    missing = [
        email
        for email in dict.fromkeys(e.strip().lower() for e in emails)
        if directory.find_member_by_email(session, tenant_id, email) is None
    ]
    if not missing:
        return
    company_id = _demo_company(session, tenant_id)
    for email in missing:
        name = email.split("@", 1)[0].replace(".", " ").title()
        directory.create_member(
            session,
            tenant_id,
            MemberCreate(company_id=company_id, full_name=f"{name} (demo)", email=email),
            "demo",
        )


def _demo_company(session: Session, tenant_id: uuid.UUID) -> uuid.UUID:
    for company in directory.list_companies(
        session, tenant_id, search=DEMO_COMPANY, include_inactive=False
    ):
        if company.name == DEMO_COMPANY:
            return company.id
    return directory.create_company(session, tenant_id, CompanyCreate(name=DEMO_COMPANY), "demo").id
