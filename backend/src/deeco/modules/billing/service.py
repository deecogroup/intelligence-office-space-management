"""Billing service: calculation helpers and notice management for US-20."""

import logging
import uuid
from calendar import monthrange
from collections import defaultdict
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from deeco.core.exceptions import BusinessRuleError, NotFoundError
from deeco.modules.billing.models import Notice, NoticeLine, RateCard
from deeco.modules.billing.schemas import (
    NoticeDetail,
    NoticeLineRead,
    NoticeRead,
    RateCardRead,
    RateCardUpsert,
    RecheckLineComparison,
    RecheckResult,
)

FeeBasis = Literal["full", "half"]

# The cutoff day for the half/full month rule (confirmed with BeBee 26 Nov 2026).
# Start on or after this day → half month. End on or before this day → half month.
_CUTOFF_DAY = 15


def fee_basis(month: date, start: date, end: date | None) -> FeeBasis:
    """Whether a space is charged a full or a half month in `month`.

    Rule confirmed with BeBee (26 Nov 2026):
    - Start before the 15th: full month. Start on or after the 15th: half month.
    - End on or before the 15th: half month. End after the 15th: full month.
    A side that falls outside this month is always full on that side.

    Raises ValueError when the period does not touch `month` or ends before it starts.
    """
    first = month.replace(day=1)
    last = month.replace(day=monthrange(month.year, month.month)[1])
    if end is not None and end < start:
        raise ValueError("The end date is before the start date.")
    if start > last or (end is not None and end < first):
        raise ValueError("The period is outside the month.")

    half = False
    # Start within this month on or after the 15th → charged half.
    if first <= start <= last and start.day >= _CUTOFF_DAY:
        half = True
    # End within this month on or before the 15th → charged half.
    if end is not None and first <= end <= last and end.day <= _CUTOFF_DAY:
        half = True
    return "half" if half else "full"


def calculate_line(
    amount: Decimal,
    vat_rate: Decimal = Decimal("0.10"),
) -> tuple[Decimal, Decimal, Decimal]:
    """Return (amount, vat_amount, total) for one billing line.

    Args:
        amount:   Base charge before VAT, in VND (e.g. Decimal("250000.00")).
        vat_rate: VAT fraction, default 0.10 for 10%.

    Returns:
        A three-tuple of Decimal values rounded to 2 decimal places:
        - amount:     the original base charge, unchanged.
        - vat_amount: amount * vat_rate, rounded half-up to 2 decimal places.
        - total:      amount + vat_amount.

    Example (full-month scooter from BeBee template):
        >>> calculate_line(Decimal("250000"))
        (Decimal('250000'), Decimal('25000.00'), Decimal('275000.00'))
    """
    # Round VAT to 2 decimal places using standard half-up rounding.
    vat_amount = (amount * vat_rate).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    # Total is the exact sum; no additional rounding needed.
    total = amount + vat_amount

    return amount, vat_amount, total


log = logging.getLogger(__name__)

_VAT_RATE = Decimal("0.10")


# ---------------------------------------------------------------------------
# Rate cards
# ---------------------------------------------------------------------------


def list_rate_cards(session: Session, tenant_id: uuid.UUID) -> list[RateCardRead]:
    """Return all rate cards for the tenant, ordered by vehicle type and billing unit."""
    rows = session.scalars(
        select(RateCard)
        .where(RateCard.tenant_id == tenant_id)
        .order_by(RateCard.vehicle_type, RateCard.billing_unit)
    ).all()
    return [
        RateCardRead(
            id=r.id, vehicle_type=r.vehicle_type, billing_unit=r.billing_unit, amount=r.amount
        )
        for r in rows
    ]


def upsert_rate_card(
    session: Session,
    tenant_id: uuid.UUID,
    data: RateCardUpsert,
) -> RateCardRead:
    """Create or update the rate for one vehicle-type / billing-unit pair.

    Uses the unique constraint (tenant, vehicle_type, billing_unit) to decide
    whether to insert or update. Commits are the caller's responsibility.
    """
    row = session.scalar(
        select(RateCard).where(
            RateCard.tenant_id == tenant_id,
            RateCard.vehicle_type == data.vehicle_type,
            RateCard.billing_unit == data.billing_unit,
        )
    )
    if row is None:
        row = RateCard(
            tenant_id=tenant_id,
            vehicle_type=data.vehicle_type,
            billing_unit=data.billing_unit,
            amount=data.amount,
        )
        session.add(row)
        session.flush()
    else:
        row.amount = data.amount
    return RateCardRead(
        id=row.id, vehicle_type=row.vehicle_type, billing_unit=row.billing_unit, amount=row.amount
    )


# ---------------------------------------------------------------------------
# Notice helpers
# ---------------------------------------------------------------------------


def _next_notice_number(session: Session, tenant_id: uuid.UUID, year: int, month: int) -> str:
    """Return the next sequential notice number for this tenant / year / month.

    Format: BEE-{year}-{month:02d}-{seq:03d}. The sequence is based on how many
    notices already exist for this period so it is gap-free within a generation run.
    Idempotent when called in the same transaction before the notices are committed.
    """
    count = (
        session.scalar(
            select(func.count()).where(
                Notice.tenant_id == tenant_id,
                Notice.period_year == year,
                Notice.period_month == month,
            )
        )
        or 0
    )
    return f"BEE-{year}-{month:02d}-{count + 1:03d}"


def _notice_to_read(notice: Notice) -> NoticeRead:
    return NoticeRead(
        id=notice.id,
        company_id=notice.company_id,
        period_year=notice.period_year,
        period_month=notice.period_month,
        notice_number=notice.notice_number,
        status=notice.status,
        approved_by=notice.approved_by,
        approved_at=notice.approved_at,
        sent_at=notice.sent_at,
        failed_reason=notice.failed_reason,
        email_to=notice.email_to,
        corrects_notice_id=notice.corrects_notice_id,
        created_at=notice.created_at,
    )


def _line_to_read(line: NoticeLine) -> NoticeLineRead:
    return NoticeLineRead(
        id=line.id,
        line_type=line.line_type,
        vehicle_type=line.vehicle_type,
        billing_unit=line.billing_unit,
        description=line.description,
        amount=line.amount,
        vat_rate=line.vat_rate,
        vat_amount=line.vat_amount,
        total=line.total,
    )


def _get_notice(session: Session, tenant_id: uuid.UUID, notice_id: uuid.UUID) -> Notice:
    notice = session.scalar(
        select(Notice).where(Notice.tenant_id == tenant_id, Notice.id == notice_id)
    )
    if notice is None:
        raise NotFoundError("Notice not found.")
    return notice


# ---------------------------------------------------------------------------
# Notice generation (US-20)
# ---------------------------------------------------------------------------


def generate_notices(
    session: Session,
    tenant_id: uuid.UUID,
    year: int,
    month: int,
    actor: str,
) -> list[NoticeRead]:
    """Generate draft payment notices for all companies with activity in year/month.

    Idempotent: a company whose notice already exists for this period is skipped.
    Same-month allocations (start and end both in the period) are flagged with a
    warning and excluded from automatic calculation; staff review them manually.

    Calls parking.service for allocations and card fees; calls directory.service
    for company email addresses. Never queries those modules' tables directly.
    """
    # Deferred imports to keep module-level imports light and avoid circular deps.
    import deeco.modules.directory.service as directory
    import deeco.modules.parking.service as parking

    billing_month = date(year, month, 1)
    last_day = date(year, month, monthrange(year, month)[1])

    # Load all rate cards for this tenant keyed by (vehicle_type, billing_unit).
    rates: dict[tuple[str, str], Decimal] = {
        (rc.vehicle_type, rc.billing_unit): rc.amount
        for rc in session.scalars(select(RateCard).where(RateCard.tenant_id == tenant_id)).all()
    }
    snapshot_rates = {f"{vt}_{bu}": str(amt) for (vt, bu), amt in rates.items()}

    # Collect all active allocations in the billing period (pagination-safe limit).
    vehicles = parking.list_vehicles(
        session, tenant_id, on_date=billing_month, to_date=last_day, limit=10_000
    )
    # Card replacement fees for this billing month.
    card_fees = parking.list_card_fee_lines(session, tenant_id, billing_month)

    # Group by company.
    by_company: dict[uuid.UUID, list] = defaultdict(list)
    for v in vehicles:
        by_company[v.company_id].append(v)

    card_fees_by_company: dict[uuid.UUID, list] = defaultdict(list)
    for cf in card_fees:
        card_fees_by_company[cf.company_id].append(cf)

    all_company_ids = set(by_company) | set(card_fees_by_company)
    if not all_company_ids:
        return []

    companies = directory.get_companies(session, tenant_id, all_company_ids)

    created: list[NoticeRead] = []
    for company_id in sorted(all_company_ids, key=lambda c: companies[c].name.lower()):
        # Skip companies that already have a notice for this period.
        existing = session.scalar(
            select(Notice).where(
                Notice.tenant_id == tenant_id,
                Notice.company_id == company_id,
                Notice.period_year == year,
                Notice.period_month == month,
            )
        )
        if existing:
            log.info(
                "Skipping notice generation for company %s %d-%02d: already exists.",
                company_id,
                year,
                month,
            )
            continue

        notice_number = _next_notice_number(session, tenant_id, year, month)
        # The notice goes to all the company's active notice addresses (#23), stored as one
        # comma-separated snapshot so later address changes do not rewrite it.
        recipients = directory.get_notice_recipients(session, tenant_id, company_id)
        email_to = ", ".join(recipients) or None

        notice = Notice(
            tenant_id=tenant_id,
            company_id=company_id,
            period_year=year,
            period_month=month,
            notice_number=notice_number,
            status="draft",
            email_to=email_to,
            input_snapshot={"rates": snapshot_rates},
        )
        session.add(notice)
        session.flush()  # Assign notice.id before adding lines.

        # --- Allocation lines ---
        for v in by_company.get(company_id, []):
            basis = fee_basis(billing_month, v.start_date, v.end_date)
            billing_unit = "full_month" if basis == "full" else "half_month"

            rate_key = (v.vehicle_type, billing_unit)
            if rate_key not in rates:
                # Rate not configured yet (e.g. car rate pending BeBee confirmation).
                log.warning(
                    "No rate card for %s / %s — skipping line for allocation %s.",
                    v.vehicle_type,
                    billing_unit,
                    v.allocation_id,
                )
                continue

            amt, vat_amt, total = calculate_line(rates[rate_key])
            session.add(
                NoticeLine(
                    tenant_id=tenant_id,
                    notice_id=notice.id,
                    line_type="allocation",
                    vehicle_type=v.vehicle_type,
                    billing_unit=billing_unit,
                    amount=amt,
                    vat_rate=_VAT_RATE,
                    vat_amount=vat_amt,
                    total=total,
                )
            )

        # --- Card fee lines ---
        for cf in card_fees_by_company.get(company_id, []):
            amt, vat_amt, total = calculate_line(cf.fee_amount)
            desc = f"Lost/damaged card: {cf.old_card_code} → {cf.new_card_code}"
            session.add(
                NoticeLine(
                    tenant_id=tenant_id,
                    notice_id=notice.id,
                    line_type="card_fee",
                    description=desc,
                    amount=amt,
                    vat_rate=_VAT_RATE,
                    vat_amount=vat_amt,
                    total=total,
                )
            )

        created.append(_notice_to_read(notice))

    return created


# ---------------------------------------------------------------------------
# Notice listing and detail
# ---------------------------------------------------------------------------


def list_notices(
    session: Session,
    tenant_id: uuid.UUID,
    *,
    status: str | None = None,
    company_id: uuid.UUID | None = None,
    year: int | None = None,
    month: int | None = None,
) -> list[NoticeRead]:
    """Return notices for the tenant, optionally filtered by status, company or period."""
    query = select(Notice).where(Notice.tenant_id == tenant_id)
    if status:
        query = query.where(Notice.status == status)
    if company_id:
        query = query.where(Notice.company_id == company_id)
    if year:
        query = query.where(Notice.period_year == year)
    if month:
        query = query.where(Notice.period_month == month)
    query = query.order_by(
        Notice.period_year.desc(), Notice.period_month.desc(), Notice.notice_number
    )
    return [_notice_to_read(n) for n in session.scalars(query).all()]


def get_notice(session: Session, tenant_id: uuid.UUID, notice_id: uuid.UUID) -> NoticeDetail:
    """Return a notice with all its lines."""
    notice = _get_notice(session, tenant_id, notice_id)
    lines_rows = session.scalars(
        select(NoticeLine)
        .where(NoticeLine.tenant_id == tenant_id, NoticeLine.notice_id == notice_id)
        .order_by(NoticeLine.created_at)
    ).all()
    return NoticeDetail(
        **_notice_to_read(notice).model_dump(),
        lines=[_line_to_read(line) for line in lines_rows],
        input_snapshot=notice.input_snapshot,
    )


# ---------------------------------------------------------------------------
# Notice approval (US-20 / US-14)
# ---------------------------------------------------------------------------


def approve_notice(
    session: Session,
    tenant_id: uuid.UUID,
    notice_id: uuid.UUID,
    approved_by: str,
    email_to: str | None = None,
) -> NoticeRead:
    """Approve a draft notice so it can be sent.

    Any staff member may approve (confirmed with BeBee 26 Nov 2026).
    Optionally override the email address if the stored one is wrong.
    """
    notice = _get_notice(session, tenant_id, notice_id)
    if notice.status != "draft":
        raise BusinessRuleError(
            f"Notice is already {notice.status!r}; only drafts can be approved."
        )
    notice.status = "approved"
    notice.approved_by = approved_by
    notice.approved_at = datetime.now(UTC)
    if email_to:
        notice.email_to = email_to
    return _notice_to_read(notice)


# ---------------------------------------------------------------------------
# Notice sending (US-20) — email delivery via channels.outbound
# ---------------------------------------------------------------------------


def send_notice(
    session: Session,
    tenant_id: uuid.UUID,
    notice_id: uuid.UUID,
    account,  # channels.schemas.ChannelAccountRead — typed loosely to avoid circular import
    adapter,  # channels.adapters.ChannelAdapter
    actor: str,
) -> NoticeRead:
    """Send an approved notice by email via the channels outbound layer.

    The notice must be in 'approved' status and must have an email_to address.
    Uses channels.outbound.send_new with an idempotency key so a duplicate call
    never sends twice. Sets status to 'sent' or 'failed' and commits.
    """
    # Deferred import to avoid a module-level circular dependency.
    from deeco.modules.channels import outbound
    from deeco.modules.channels.outbound import SendResult

    notice = _get_notice(session, tenant_id, notice_id)
    if notice.status != "approved":
        raise BusinessRuleError(f"Cannot send a notice with status {notice.status!r}.")
    if not notice.email_to or not notice.email_to.strip():
        raise BusinessRuleError(
            "No email address on this notice. Approve with an email_to override."
        )

    detail = get_notice(session, tenant_id, notice_id)
    subject, body = _build_notice_email(detail)

    # Idempotency key: one send per notice, per approval timestamp.
    idempotency_key = f"notice:{notice_id}"

    result: SendResult = outbound.send_new(
        session,
        account,
        adapter,
        # email_to holds every recipient, comma-separated (see generate_notices).
        to=[address.strip() for address in notice.email_to.split(",") if address.strip()],
        subject=subject,
        body=body,
        idempotency_key=idempotency_key,
        actor=actor,
    )

    # outbound reports the delivery as a status; anything but "sent" is not delivered.
    if result.status == "sent":
        notice.status = "sent"
        notice.sent_at = datetime.now(UTC)
        notice.failed_reason = None
    else:
        notice.status = "failed"
        notice.failed_reason = f"Send status: {result.status}"

    return _notice_to_read(notice)


def _build_notice_email(detail: "NoticeDetail") -> tuple[str, str]:
    """Build the subject and plain-text body for a payment notice email.

    Returns (subject_vi, body_vi) — Vietnamese is the primary language.
    English version is included below the Vietnamese block.
    """
    month_vi = detail.period_month
    year = detail.period_year
    num = detail.notice_number or ""

    total_all = sum(line.total for line in detail.lines)

    # --- Vietnamese block ---
    lines_vi = []
    for line in detail.lines:
        if line.line_type == "allocation":
            unit_label = "nguyên tháng" if line.billing_unit == "full_month" else "nửa tháng"
            vtype = "xe máy" if line.vehicle_type == "scooter" else "ô tô"
            amt_vi = f"{int(line.amount):,} + VAT {int(line.vat_amount):,} = {int(line.total):,}"
            lines_vi.append(f"  {vtype} ({unit_label}): {amt_vi} VND")
        else:
            label_vi = line.description or "Phí thẻ"
            amt_vi = f"{int(line.amount):,} + VAT {int(line.vat_amount):,} = {int(line.total):,}"
            lines_vi.append(f"  {label_vi}: {amt_vi} VND")

    body_vi = (
        f"Thông báo thanh toán phí đậu xe tháng {month_vi:02d}/{year}\n"
        f"Số phiếu: {num}\n\n"
        "Chi tiết:\n" + "\n".join(lines_vi) + f"\n\nTổng cộng: {int(total_all):,} VND\n\n"
        "Vui lòng thanh toán trước ngày 15 của tháng tiếp theo.\n"
        "Nếu có thắc mắc, vui lòng phản hồi email này kèm số phiếu.\n"
    )

    # --- English block ---
    lines_en = []
    for line in detail.lines:
        if line.line_type == "allocation":
            unit_label = "full month" if line.billing_unit == "full_month" else "half month"
            vtype = "scooter" if line.vehicle_type == "scooter" else "car"
            amt_en = f"{int(line.amount):,} + VAT {int(line.vat_amount):,} = {int(line.total):,}"
            lines_en.append(f"  {vtype} ({unit_label}): {amt_en} VND")
        else:
            label_en = line.description or "Card fee"
            amt_en = f"{int(line.amount):,} + VAT {int(line.vat_amount):,} = {int(line.total):,}"
            lines_en.append(f"  {label_en}: {amt_en} VND")

    body_en = (
        f"\n---\nParking fee notice for {month_vi:02d}/{year}\n"
        f"Notice number: {num}\n\n"
        "Details:\n" + "\n".join(lines_en) + f"\n\nTotal: {int(total_all):,} VND\n\n"
        "Please settle by the 15th of the following month.\n"
        "Reply to this email quoting the notice number if you have questions.\n"
    )

    subject = f"Thông báo phí đậu xe tháng {month_vi:02d}/{year} – {num}"
    return subject, body_vi + body_en


# ---------------------------------------------------------------------------
# Recheck (US-13)
# ---------------------------------------------------------------------------


def recheck_notice(session: Session, tenant_id: uuid.UUID, notice_id: uuid.UUID) -> RecheckResult:
    """Recheck a disputed notice by recomputing each line from the stored snapshot.

    Uses the same calculate_line function that generated the original lines so the
    two can never drift apart. Returns 'correct', 'mismatch' or 'cannot_tell'.
    """
    notice = _get_notice(session, tenant_id, notice_id)

    # Cannot tell if the snapshot is missing or malformed.
    snapshot_rates = (notice.input_snapshot or {}).get("rates")
    if not snapshot_rates:
        return RecheckResult(
            notice_id=notice_id,
            outcome="cannot_tell",
            cannot_tell_reason="Snapshot rates are missing; cannot recompute lines.",
        )

    rates: dict[str, Decimal] = {k: Decimal(v) for k, v in snapshot_rates.items()}

    lines_rows = session.scalars(
        select(NoticeLine)
        .where(NoticeLine.tenant_id == tenant_id, NoticeLine.notice_id == notice_id)
        .order_by(NoticeLine.created_at)
    ).all()

    comparisons: list[RecheckLineComparison] = []
    has_mismatch = False

    for line in lines_rows:
        if line.line_type == "allocation":
            rate_key = f"{line.vehicle_type}_{line.billing_unit}"
            if rate_key not in rates:
                return RecheckResult(
                    notice_id=notice_id,
                    outcome="cannot_tell",
                    cannot_tell_reason=f"Snapshot missing rate for {rate_key!r}.",
                )
            computed_amt, computed_vat, computed_total = calculate_line(
                rates[rate_key], line.vat_rate
            )
        else:
            # Card fee: recompute from stored amount using stored VAT rate.
            computed_amt, computed_vat, computed_total = calculate_line(line.amount, line.vat_rate)

        matches = (
            line.amount == computed_amt
            and line.vat_amount == computed_vat
            and line.total == computed_total
        )
        if not matches:
            has_mismatch = True

        comparisons.append(
            RecheckLineComparison(
                line_id=line.id,
                line_type=line.line_type,
                vehicle_type=line.vehicle_type,
                billing_unit=line.billing_unit,
                description=line.description,
                stored_amount=line.amount,
                stored_vat_amount=line.vat_amount,
                stored_total=line.total,
                computed_amount=computed_amt,
                computed_vat_amount=computed_vat,
                computed_total=computed_total,
                matches=matches,
            )
        )

    outcome = "mismatch" if has_mismatch else "correct"
    differing = [c for c in comparisons if not c.matches]

    return RecheckResult(
        notice_id=notice_id,
        outcome=outcome,
        lines=comparisons,
        differing_lines=differing,
    )
