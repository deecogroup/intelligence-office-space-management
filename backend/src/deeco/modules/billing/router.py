"""Billing API: rate cards, payment notices, recheck, corrections and escalation to
accounting (US-20, US-13, US-14, US-15).

Like every other module, routes take the tenant from `TenantIdDep` (which also binds the
session to it for row-level security) and the acting staff user from `StaffUserDep`.
Sending also needs the tenant's mailbox and its adapter (the signed-in Gmail client).
"""

import uuid
from collections.abc import Callable
from typing import Annotated

from fastapi import APIRouter, Query, Request
from fastapi.responses import Response

from deeco.core.database import SessionDep
from deeco.core.exceptions import BusinessRuleError
from deeco.core.tenancy import TenantIdDep
from deeco.modules.billing import service
from deeco.modules.billing.schemas import (
    ApproveNoticeRequest,
    BillingSettingsRead,
    BillingSettingsUpsert,
    CorrectionRead,
    EditNoticeLinesRequest,
    EscalateInput,
    EscalationOutcomeInput,
    EscalationRead,
    GenerateNoticesRequest,
    HoldingReplyRead,
    NoticeDetail,
    NoticeDriftResult,
    NoticeRead,
    NoticeSendRecord,
    PaidRequest,
    RateCardRead,
    RateCardUpsert,
    RecheckResult,
    ResendRequest,
    SendQuota,
    SendReadyRequest,
    SendReadyResult,
    SyncFromParkingResult,
    SyncPreview,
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


def _sender(request: Request, session, tenant_id: uuid.UUID):
    """The tenant's mailbox and its adapter, or a 422 saying none is configured."""
    account = channels_service.get_tenant_channel_account(session, tenant_id)
    adapter = _mailboxes(request)(account) if account else None
    if adapter is None:
        raise BusinessRuleError("No email mailbox configured. Set GMAIL_* environment variables.")
    return account, adapter


def _daily_limit(request: Request) -> int:
    return request.app.state.settings.billing_daily_send_limit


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
# Billing settings (VAT percent, editable per tenant)
# ---------------------------------------------------------------------------


@router.get("/settings", response_model=BillingSettingsRead)
def get_billing_settings(tenant_id: TenantIdDep, session: SessionDep, user: StaffUserDep):
    """Return the current billing VAT percent for the tenant.

    Falls back to the BILLING_VAT_PERCENT env var (default 10) when no DB value has
    been set yet.
    """
    return BillingSettingsRead(vat_percent=service.get_vat_percent(session, tenant_id))


@router.put("/settings", response_model=BillingSettingsRead, status_code=200)
def update_billing_settings(
    data: BillingSettingsUpsert,
    tenant_id: TenantIdDep,
    session: SessionDep,
    user: StaffUserDep,
):
    """Set the billing VAT percent for the tenant.

    The new rate applies to notices generated from this point on; sent notices are
    never changed.  Commits immediately.
    """
    result = service.set_vat_percent(session, tenant_id, data.vat_percent, actor=user.id)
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


@router.post("/notices/sync-from-parking", response_model=SyncFromParkingResult)
def sync_from_parking(
    data: GenerateNoticesRequest, tenant_id: TenantIdDep, session: SessionDep, user: StaffUserDep
):
    """Re-sync a whole month's notices to today's parking data (DC-61).

    Draft notices are rebuilt from parking; a sent or approved notice that no longer matches
    gets a 'proposed' correction to review and approve (US-14) rather than being changed.
    """
    result = service.sync_month_from_parking(
        session, tenant_id, data.period_year, data.period_month, actor=user.id
    )
    session.commit()
    return result


@router.get("/notices/sync-preview", response_model=SyncPreview)
def sync_preview(
    tenant_id: TenantIdDep,
    session: SessionDep,
    user: StaffUserDep,
    year: Annotated[int, Query(ge=2000, le=9999)],
    month: Annotated[int, Query(ge=1, le=12)],
):
    """Read-only: what Sync from parking would change in the month, notice by notice, so
    staff see it before they confirm. A hand-edited notice keeps staff's lines."""
    return service.sync_preview(session, tenant_id, year, month)


@router.get("/notices/out-of-sync", response_model=NoticeDriftResult)
def notices_out_of_sync(
    tenant_id: TenantIdDep,
    session: SessionDep,
    user: StaffUserDep,
    year: Annotated[int, Query(ge=2000, le=9999)],
    month: Annotated[int, Query(ge=1, le=12)],
):
    """Read-only: ids of sent/approved notices in the month that no longer match current data
    (parking, rates or VAT changed). The notices list uses this to flag "out of sync" rows."""
    return NoticeDriftResult(
        out_of_sync=service.notices_out_of_sync(session, tenant_id, year, month),
        hand_edited=service.hand_edited_notices(session, tenant_id, year, month),
    )


@router.get("/notices/export")
def export_notices(
    tenant_id: TenantIdDep,
    session: SessionDep,
    user: StaffUserDep,
    year: Annotated[int, Query(ge=2000, le=9999)],
    month: Annotated[int, Query(ge=1, le=12)],
    company_id: Annotated[uuid.UUID | None, Query()] = None,
    status: Annotated[
        str, Query(pattern="^(" + "|".join(service.EXPORT_STATUS_FILTERS) + ")$")
    ] = "all",
    number: Annotated[str | None, Query(max_length=40)] = None,
):
    """Export the month's notices as an XLSX file in BeBee's template: the notices the list
    shows for the same month, status filter, search and company."""
    content = service.export_monthly_list(
        session, tenant_id, year, month, company_id, status, number
    )
    from urllib.parse import quote

    filename = service.export_filename(session, tenant_id, year, month, company_id, status)
    # An ASCII name for old clients, the full (Vietnamese) one in filename*.
    plain = filename.encode("ascii", "ignore").decode() or "bang_ke_phi.xlsx"
    return Response(
        content=content,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": (
                f"attachment; filename=\"{plain}\"; filename*=UTF-8''{quote(filename)}"
            )
        },
    )


@router.get("/notices", response_model=list[NoticeRead])
def list_notices(
    tenant_id: TenantIdDep,
    session: SessionDep,
    user: StaffUserDep,
    status: Annotated[str | None, Query()] = None,
    company_id: Annotated[uuid.UUID | None, Query()] = None,
    year: Annotated[int | None, Query()] = None,
    month: Annotated[int | None, Query()] = None,
    notice_number: Annotated[str | None, Query(max_length=60)] = None,
):
    """List notices with optional filters for status, company, billing period and the
    notice number a customer quotes in a dispute."""
    return service.list_notices(
        session,
        tenant_id,
        status=status,
        company_id=company_id,
        year=year,
        month=month,
        notice_number=notice_number,
    )


@router.get("/notices/send-quota", response_model=SendQuota)
def send_quota(request: Request, tenant_id: TenantIdDep, session: SessionDep, user: StaffUserDep):
    """How many more notices may be sent in the next 24 hours (the "can send N more" count)."""
    return service.send_quota(session, tenant_id, _daily_limit(request))


@router.post("/notices/send-ready", response_model=SendReadyResult)
def send_ready(
    data: SendReadyRequest,
    request: Request,
    tenant_id: TenantIdDep,
    session: SessionDep,
    user: StaffUserDep,
):
    """Approve and send all ready notices of a period, within the daily limit (US-20).

    Held notices (a missing rate) and notices without an email address are left out and
    counted. Each notice is committed as it is sent.
    """
    account, adapter = _sender(request, session, tenant_id)
    return service.send_ready(
        session,
        tenant_id,
        data.period_year,
        data.period_month,
        account=account,
        adapter=adapter,
        actor=user.id,
        daily_limit=_daily_limit(request),
    )


@router.get("/notices/{notice_id}", response_model=NoticeDetail)
def get_notice(
    notice_id: uuid.UUID, tenant_id: TenantIdDep, session: SessionDep, user: StaffUserDep
):
    """Return a notice with its full line detail."""
    return service.get_notice(session, tenant_id, notice_id)


# ---------------------------------------------------------------------------
# Admin-ops (DC-61 notice-admin-ops)
# ---------------------------------------------------------------------------


@router.put("/notices/{notice_id}/lines", response_model=NoticeDetail)
def update_notice_lines(
    notice_id: uuid.UUID,
    data: EditNoticeLinesRequest,
    tenant_id: TenantIdDep,
    session: SessionDep,
    user: StaffUserDep,
):
    """Add, update or delete lines on a draft or approved notice (A2).

    Refused for sent or superseded notices. Each kept line's vat_amount defaults to
    billing_vat_percent applied to the amount (rounded half-up); pass vat_amount to override.
    Sets manually_adjusted=True on the notice; re-generating the month's notices skips
    manually-adjusted drafts.
    """
    result = service.update_notice_lines(session, tenant_id, notice_id, data, actor=user.id)
    session.commit()
    return result


@router.post("/notices/{notice_id}/correction", response_model=NoticeDetail, status_code=201)
def create_manual_correction(
    notice_id: uuid.UUID,
    tenant_id: TenantIdDep,
    session: SessionDep,
    user: StaffUserDep,
):
    """Create an editable correction of a sent notice (B1).

    The original must be 'sent'. The correction starts as 'proposed', can be hand-edited via
    PUT /lines (A2), and is approved via POST /corrections/{id}/approve (accounting required,
    same rules as US-14). Sending the approved correction supersedes the original.
    Returns the correction detail. Idempotent: a second call returns the existing correction.
    """
    result = service.create_manual_correction(session, tenant_id, notice_id, actor=user.id)
    session.commit()
    return result


@router.post("/notices/{notice_id}/paid", response_model=NoticeRead)
def mark_paid(
    notice_id: uuid.UUID,
    data: PaidRequest,
    tenant_id: TenantIdDep,
    session: SessionDep,
    user: StaffUserDep,
):
    """Record the date a notice was paid (C1). The notice must be 'sent'."""
    result = service.mark_paid(session, tenant_id, notice_id, paid_on=data.paid_on, actor=user.id)
    session.commit()
    return result


@router.post("/notices/{notice_id}/unpaid", response_model=NoticeRead)
def mark_unpaid(
    notice_id: uuid.UUID,
    tenant_id: TenantIdDep,
    session: SessionDep,
    user: StaffUserDep,
):
    """Clear the payment date on a notice (C1). Refused if the notice is not marked paid."""
    result = service.mark_unpaid(session, tenant_id, notice_id, actor=user.id)
    session.commit()
    return result


@router.post("/notices/{notice_id}/resend", response_model=NoticeRead)
def resend_notice(
    notice_id: uuid.UUID,
    data: ResendRequest,
    request: Request,
    tenant_id: TenantIdDep,
    session: SessionDep,
    user: StaffUserDep,
):
    """Resend a sent notice by email (up to RESEND_LIMIT times).

    Uses a new idempotency key for each resend. If `to` is given in the body, it overrides
    the recipient list for this resend only; the stored email_to is never changed.
    """
    account, adapter = _sender(request, session, tenant_id)
    try:
        result = service.resend_notice(
            session,
            tenant_id,
            notice_id,
            to_override=[str(address) for address in data.to] if data.to else None,
            account=account,
            adapter=adapter,
            actor=user.id,
        )
    except service.ResendFailed:
        # Keep the failed attempt in the send history (and its audit entry), then refuse.
        session.commit()
        raise
    session.commit()
    return result


def _pdf(content: bytes, filename: str, download: bool) -> Response:
    from urllib.parse import quote

    disposition = "attachment" if download else "inline"
    return Response(
        content=content,
        media_type="application/pdf",
        headers={"Content-Disposition": f"{disposition}; filename*=UTF-8''{quote(filename)}"},
    )


@router.get("/notices/{notice_id}/invoice.pdf")
def notice_invoice_pdf(
    notice_id: uuid.UUID,
    tenant_id: TenantIdDep,
    session: SessionDep,
    user: StaffUserDep,
    download: bool = False,
):
    """The PAYMENT REQUEST invoice of a notice, as emailed: built from the stored lines with
    the notice's own invoice and due dates, so it can be viewed or reprinted any time."""
    notice = service.get_notice(session, tenant_id, notice_id)
    _, name = service.notice_pdf_filenames(
        notice.company_name, notice.period_year, notice.period_month
    )
    content = service.build_notice_invoice_pdf(session, tenant_id, notice_id)
    return _pdf(content, f"{notice.notice_number or 'notice'} - {name}", download)


@router.get("/notices/{notice_id}/vehicle-list.pdf")
def notice_vehicle_list_pdf(
    notice_id: uuid.UUID,
    tenant_id: TenantIdDep,
    session: SessionDep,
    user: StaffUserDep,
    download: bool = False,
):
    """The vehicle list of a notice, as emailed: the vehicles its stored lines charge."""
    notice = service.get_notice(session, tenant_id, notice_id)
    name, _ = service.notice_pdf_filenames(
        notice.company_name, notice.period_year, notice.period_month
    )
    content = service.build_notice_vehicle_list_pdf(session, tenant_id, notice_id)
    return _pdf(content, f"{notice.notice_number or 'notice'} - {name}", download)


@router.get("/notices/{notice_id}/sends", response_model=list[NoticeSendRecord])
def list_notice_sends(
    notice_id: uuid.UUID,
    tenant_id: TenantIdDep,
    session: SessionDep,
    user: StaffUserDep,
):
    """Return the full send history of a notice (original send + each resend)."""
    return service.list_notice_sends(session, tenant_id, notice_id)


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
    """Send an approved notice by email from the tenant's parking mailbox, or send a
    failed one again.

    Idempotent: the outbound layer sends one email per notice even if this is called twice.
    """
    account, adapter = _sender(request, session, tenant_id)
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


# ---------------------------------------------------------------------------
# Corrections (US-14)
# ---------------------------------------------------------------------------


def _policy(request: Request) -> service.CorrectionPolicy:
    """Who may approve corrections, from the app settings."""
    return service.CorrectionPolicy.from_settings(request.app.state.settings)


@router.post("/notices/{notice_id}/corrections", response_model=CorrectionRead, status_code=201)
def propose_correction(
    notice_id: uuid.UUID,
    request: Request,
    tenant_id: TenantIdDep,
    session: SessionDep,
    user: StaffUserDep,
):
    """Propose a corrected notice from a mismatch found by the recheck. Nothing is sent.

    Refused when the recheck finds the notice correct; asking twice returns the proposal.
    """
    result = service.propose_correction(session, tenant_id, notice_id, user.id, _policy(request))
    session.commit()
    return result


@router.get("/notices/{notice_id}/correction", response_model=CorrectionRead)
def get_correction(
    notice_id: uuid.UUID,
    request: Request,
    tenant_id: TenantIdDep,
    session: SessionDep,
    user: StaffUserDep,
):
    """The proposed or approved correction of a notice, with old and new totals and the
    reply draft. 404 when the notice has none."""
    return service.get_correction(session, tenant_id, notice_id, _policy(request))


@router.post("/corrections/{correction_id}/approve", response_model=CorrectionRead)
def approve_correction(
    correction_id: uuid.UUID,
    request: Request,
    tenant_id: TenantIdDep,
    session: SessionDep,
    user: StaffUserDep,
):
    """Accounting approves a corrected notice: it replaces the old one, which is kept.

    Refused for staff who are not accounting, and for the proposer when a second approver
    is required. The approved correction is then sent with the notice send route.
    """
    result = service.approve_correction(
        session, tenant_id, correction_id, user.id, user.email, _policy(request)
    )
    session.commit()
    return result


# ---------------------------------------------------------------------------
# Escalation to accounting (US-15)
# ---------------------------------------------------------------------------


@router.get("/notices/{notice_id}/holding-reply", response_model=HoldingReplyRead)
def holding_reply(
    notice_id: uuid.UUID,
    request_id: uuid.UUID,
    request: Request,
    tenant_id: TenantIdDep,
    session: SessionDep,
    user: StaffUserDep,
):
    """The holding reply for the request disputing this notice, in both languages (the
    request's language first), and whether accounting addresses are set up."""
    return service.holding_reply_for(session, tenant_id, notice_id, request_id, _policy(request))


@router.post("/notices/{notice_id}/escalation", response_model=EscalationRead, status_code=201)
def escalate_dispute(
    notice_id: uuid.UUID,
    data: EscalateInput,
    request: Request,
    tenant_id: TenantIdDep,
    session: SessionDep,
    user: StaffUserDep,
):
    """Send the holding reply, assign the request to accounting and email them.

    Only when the recheck cannot tell. Asking again returns the open escalation and sends
    nothing twice."""
    return service.escalate_dispute(
        session,
        tenant_id,
        notice_id,
        request_id=data.request_id,
        idempotency_key=data.idempotency_key,
        actor=user.id,
        policy=_policy(request),
        adapter_for=_mailboxes(request),
        app_base_url=request.app.state.settings.app_base_url,
    )


@router.get("/notices/{notice_id}/escalation", response_model=EscalationRead)
def get_escalation(
    notice_id: uuid.UUID, tenant_id: TenantIdDep, session: SessionDep, user: StaffUserDep
):
    """The latest escalation of a notice. 404 when it was never sent to accounting."""
    return service.get_escalation(session, tenant_id, notice_id)


@router.post("/escalations/{escalation_id}/outcome", response_model=EscalationRead)
def resolve_escalation(
    escalation_id: uuid.UUID,
    data: EscalationOutcomeInput,
    request: Request,
    tenant_id: TenantIdDep,
    session: SessionDep,
    user: StaffUserDep,
):
    """Accounting's outcome: Mismatch, Notice correct, or Hand back (note required). The
    request goes back to staff with a note. Refused for staff who are not accounting."""
    return service.resolve_escalation(
        session,
        tenant_id,
        escalation_id,
        outcome=data.outcome,
        note=data.note,
        actor_id=user.id,
        actor_email=user.email,
        policy=_policy(request),
    )
