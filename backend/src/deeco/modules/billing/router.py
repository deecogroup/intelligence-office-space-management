"""Billing API: rate cards and payment notices (US-20, US-13, US-14).

All routes require a logged-in staff user via StaffUserDep.
Sending routes additionally need a configured Gmail mailbox (app.state).
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.orm import Session

from deeco.core.database import SessionDep
from deeco.core.tenancy import set_tenant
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
from deeco.modules.channels.adapters import gmail_http
from deeco.modules.platform.auth import StaffUserDep

router = APIRouter(prefix="/billing", tags=["billing"])


# ---------------------------------------------------------------------------
# Dependency helpers
# ---------------------------------------------------------------------------


def _mailboxes(request: Request):
    """Return the adapter-factory for the configured Gmail mailbox (same as channels)."""
    override = getattr(request.app.state, "mailboxes", None)
    if override is not None:
        return override
    settings = request.app.state.settings
    return gmail_http.adapter_for(settings)


def _session_for(
    tenant: StaffUserDep,
    session: SessionDep,
) -> Session:
    """Open the session in the staff user's tenant context."""
    set_tenant(session, tenant.tenant_id)
    return session


BillingSessionDep = Annotated[Session, Depends(_session_for)]


# ---------------------------------------------------------------------------
# Rate cards
# ---------------------------------------------------------------------------


@router.get("/rate-cards", response_model=list[RateCardRead])
def list_rate_cards(
    tenant: StaffUserDep,
    session: BillingSessionDep,
):
    """List all rate cards for the tenant."""
    return service.list_rate_cards(session, tenant.tenant_id)


@router.put("/rate-cards", response_model=RateCardRead, status_code=200)
def upsert_rate_card(
    data: RateCardUpsert,
    tenant: StaffUserDep,
    session: BillingSessionDep,
):
    """Create or update a rate card. Commits immediately."""
    result = service.upsert_rate_card(session, tenant.tenant_id, data)
    session.commit()
    return result


# ---------------------------------------------------------------------------
# Notice generation, listing and detail
# ---------------------------------------------------------------------------


@router.post("/notices/generate", response_model=list[NoticeRead], status_code=201)
def generate_notices(
    data: GenerateNoticesRequest,
    tenant: StaffUserDep,
    session: BillingSessionDep,
):
    """Generate draft payment notices for all companies active in the given period.

    Idempotent: companies that already have a notice for the period are skipped.
    """
    result = service.generate_notices(
        session, tenant.tenant_id, data.period_year, data.period_month, actor=tenant.user_id
    )
    session.commit()
    return result


@router.get("/notices", response_model=list[NoticeRead])
def list_notices(
    tenant: StaffUserDep,
    session: BillingSessionDep,
    status: Annotated[str | None, Query()] = None,
    company_id: Annotated[uuid.UUID | None, Query()] = None,
    year: Annotated[int | None, Query()] = None,
    month: Annotated[int | None, Query()] = None,
):
    """List notices with optional filters for status, company and billing period."""
    return service.list_notices(
        session,
        tenant.tenant_id,
        status=status,
        company_id=company_id,
        year=year,
        month=month,
    )


@router.get("/notices/{notice_id}", response_model=NoticeDetail)
def get_notice(
    notice_id: uuid.UUID,
    tenant: StaffUserDep,
    session: BillingSessionDep,
):
    """Return a notice with its full line detail."""
    return service.get_notice(session, tenant.tenant_id, notice_id)


# ---------------------------------------------------------------------------
# Approval
# ---------------------------------------------------------------------------


@router.post("/notices/{notice_id}/approve", response_model=NoticeRead)
def approve_notice(
    notice_id: uuid.UUID,
    data: ApproveNoticeRequest,
    tenant: StaffUserDep,
    session: BillingSessionDep,
):
    """Approve a draft notice so it can be sent.

    Any staff member may approve. Optionally override the email address.
    """
    result = service.approve_notice(
        session,
        tenant.tenant_id,
        notice_id,
        approved_by=tenant.user_id,
        email_to=data.email_to,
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
    tenant: StaffUserDep,
    session: BillingSessionDep,
):
    """Send an approved notice by email.

    Requires a Gmail mailbox to be configured. Idempotent: a second call
    returns the already-sent notice without sending again.
    """
    # Resolve the channel account for this tenant's mailbox.
    from deeco.modules.channels import service as channels_service

    account = channels_service.get_channel_account_for_tenant(session, tenant.tenant_id)
    adapter_factory = _mailboxes(request)
    adapter = adapter_factory(account) if adapter_factory else None
    if adapter is None:
        from deeco.core.exceptions import BusinessRuleError

        raise BusinessRuleError("No email mailbox configured. Set GMAIL_* environment variables.")

    result = service.send_notice(
        session,
        tenant.tenant_id,
        notice_id,
        account=account,
        adapter=adapter,
        actor=tenant.user_id,
    )
    session.commit()
    return result


# ---------------------------------------------------------------------------
# Recheck (US-13)
# ---------------------------------------------------------------------------


@router.get("/notices/{notice_id}/recheck", response_model=RecheckResult)
def recheck_notice(
    notice_id: uuid.UUID,
    tenant: StaffUserDep,
    session: BillingSessionDep,
):
    """Recheck a disputed notice by recomputing its lines from the stored snapshot.

    Returns outcome: 'correct', 'mismatch' or 'cannot_tell'.
    Used by US-13 (Recheck a disputed fee).
    """
    return service.recheck_notice(session, tenant.tenant_id, notice_id)
