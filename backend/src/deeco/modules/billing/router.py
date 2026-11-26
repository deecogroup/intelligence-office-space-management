"""Billing API: rate cards and payment notices (US-20, US-13, US-14).

Like every other module, routes take the tenant from `TenantIdDep` (which also binds the
session to it for row-level security) and the acting staff user from `StaffUserDep`.
Sending also needs the tenant's mailbox and its adapter (the signed-in Gmail client).
"""

import uuid
from collections.abc import Callable
from typing import Annotated

from fastapi import APIRouter, Query, Request

from deeco.core.database import SessionDep
from deeco.core.exceptions import BusinessRuleError
from deeco.core.tenancy import TenantIdDep
from deeco.modules.billing import service
from deeco.modules.billing.schemas import (
    ApproveNoticeRequest,
    GenerateNoticesRequest,
    NoticeDetail,
    NoticeRead,
    RateCardRead,
    RateCardUpsert,
    RecheckResult,
)
from deeco.modules.channels import service as channels_service
from deeco.modules.channels.adapters import ChannelAdapter, gmail_http
from deeco.modules.channels.schemas import ChannelAccountRead
from deeco.modules.platform.auth import StaffUserDep

router = APIRouter(prefix="/billing", tags=["billing"])


# ---------------------------------------------------------------------------
# Dependency helpers
# ---------------------------------------------------------------------------


def _mailboxes(request: Request) -> Callable[[ChannelAccountRead], ChannelAdapter | None]:
    """How the API reaches the tenant's mailbox to send, as Channels does (US-17): the
    signed-in Gmail client for the configured mailbox, none otherwise. Tests set
    `app.state.mailboxes`."""
    override = getattr(request.app.state, "mailboxes", None)
    if override is not None:
        return override
    settings = request.app.state.settings
    if not gmail_http.gmail_configured(settings):
        return lambda account: None
    return gmail_http.adapter_for(settings)


# ---------------------------------------------------------------------------
# Rate cards
# ---------------------------------------------------------------------------


@router.get("/rate-cards", response_model=list[RateCardRead])
def list_rate_cards(tenant_id: TenantIdDep, session: SessionDep, user: StaffUserDep):
    """List all rate cards for the tenant."""
    return service.list_rate_cards(session, tenant_id)


@router.put("/rate-cards", response_model=RateCardRead, status_code=200)
def upsert_rate_card(
    data: RateCardUpsert, tenant_id: TenantIdDep, session: SessionDep, user: StaffUserDep
):
    """Create or update a rate card. Commits immediately."""
    result = service.upsert_rate_card(session, tenant_id, data)
    session.commit()
    return result


# ---------------------------------------------------------------------------
# Notice generation, listing and detail
# ---------------------------------------------------------------------------


@router.post("/notices/generate", response_model=list[NoticeRead], status_code=201)
def generate_notices(
    data: GenerateNoticesRequest, tenant_id: TenantIdDep, session: SessionDep, user: StaffUserDep
):
    """Generate draft payment notices for all companies active in the given period.

    Idempotent: companies that already have a notice for the period are skipped.
    """
    result = service.generate_notices(
        session, tenant_id, data.period_year, data.period_month, actor=user.id
    )
    session.commit()
    return result


@router.get("/notices", response_model=list[NoticeRead])
def list_notices(
    tenant_id: TenantIdDep,
    session: SessionDep,
    user: StaffUserDep,
    status: Annotated[str | None, Query()] = None,
    company_id: Annotated[uuid.UUID | None, Query()] = None,
    year: Annotated[int | None, Query()] = None,
    month: Annotated[int | None, Query()] = None,
):
    """List notices with optional filters for status, company and billing period."""
    return service.list_notices(
        session, tenant_id, status=status, company_id=company_id, year=year, month=month
    )


@router.get("/notices/{notice_id}", response_model=NoticeDetail)
def get_notice(
    notice_id: uuid.UUID, tenant_id: TenantIdDep, session: SessionDep, user: StaffUserDep
):
    """Return a notice with its full line detail."""
    return service.get_notice(session, tenant_id, notice_id)


# ---------------------------------------------------------------------------
# Approval
# ---------------------------------------------------------------------------


@router.post("/notices/{notice_id}/approve", response_model=NoticeRead)
def approve_notice(
    notice_id: uuid.UUID,
    data: ApproveNoticeRequest,
    tenant_id: TenantIdDep,
    session: SessionDep,
    user: StaffUserDep,
):
    """Approve a draft notice so it can be sent.

    Any staff member may approve. Optionally override the email address.
    """
    result = service.approve_notice(
        session, tenant_id, notice_id, approved_by=user.id, email_to=data.email_to
    )
    session.commit()
    return result


# ---------------------------------------------------------------------------
# Send
# ---------------------------------------------------------------------------


@router.post("/notices/{notice_id}/send", response_model=NoticeRead)
def send_notice(
    notice_id: uuid.UUID,
    request: Request,
    tenant_id: TenantIdDep,
    session: SessionDep,
    user: StaffUserDep,
):
    """Send an approved notice by email from the tenant's parking mailbox.

    Idempotent: the outbound layer sends one email per notice even if this is called twice.
    """
    account = channels_service.get_tenant_channel_account(session, tenant_id)
    adapter = _mailboxes(request)(account) if account else None
    if adapter is None:
        raise BusinessRuleError("No email mailbox configured. Set GMAIL_* environment variables.")
    result = service.send_notice(
        session, tenant_id, notice_id, account=account, adapter=adapter, actor=user.id
    )
    session.commit()
    return result


# ---------------------------------------------------------------------------
# Recheck (US-13)
# ---------------------------------------------------------------------------


@router.get("/notices/{notice_id}/recheck", response_model=RecheckResult)
def recheck_notice(
    notice_id: uuid.UUID, tenant_id: TenantIdDep, session: SessionDep, user: StaffUserDep
):
    """Recheck a disputed notice by recomputing its lines from the stored snapshot.

    Returns outcome: 'correct', 'mismatch' or 'cannot_tell'. Used by US-13.
    """
    return service.recheck_notice(session, tenant_id, notice_id)
