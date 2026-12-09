"""Billing service: calculation helpers and notice management for US-20."""

import logging
import uuid
from calendar import monthrange
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import TYPE_CHECKING, Literal

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from deeco.core import audit
from deeco.core.exceptions import BusinessRuleError, NotFoundError
from deeco.modules.billing.models import (
    OFFICE_LINE_TYPES,
    BillingSettings,
    DisputeEscalation,
    Notice,
    NoticeLine,
    NoticeSend,
    RateCard,
)
from deeco.modules.billing.schemas import (
    BillingSettingsRead,
    CorrectionRead,
    EditNoticeLinesRequest,
    EscalationRead,
    HoldingReplyRead,
    NoticeDetail,
    NoticeLineRead,
    NoticeRead,
    NoticeSendRecord,
    RateCardRead,
    RateCardUpsert,
    RecheckLineComparison,
    RecheckResult,
    ReplyDraft,
    SendQuota,
    SendReadyResult,
    SyncFromParkingResult,
)

if TYPE_CHECKING:
    from deeco.modules.parking.schemas import ParkedVehicle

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
        A three-tuple of Decimal values in whole VND:
        - amount:     the original base charge, unchanged.
        - vat_amount: amount * vat_rate, rounded half-up to a whole đồng, per line.
        - total:      amount + vat_amount.

    VAT is rounded on each line, never on the notice total, so the total is always the
    sum of the lines the customer sees (Ti, 28 Nov 2026; DC-61 decision 12).

    Example (full-month scooter from BeBee template):
        >>> calculate_line(Decimal("250000"))
        (Decimal('250000'), Decimal('25000'), Decimal('275000'))
    """
    # VND has no smaller unit: round VAT to a whole đồng, half up.
    vat_amount = (amount * vat_rate).quantize(Decimal("1"), rounding=ROUND_HALF_UP)

    # Total is the exact sum; no additional rounding needed.
    total = amount + vat_amount

    return amount, vat_amount, total


log = logging.getLogger(__name__)

# Maximum number of resends per notice (admin-ops DC-61).
RESEND_LIMIT = 5


def get_vat_percent(session: Session, tenant_id: uuid.UUID) -> int:
    """Return the billing VAT percent for the tenant (DB row, else env fallback).

    If the tenant has no row in billing_settings, returns BILLING_VAT_PERCENT from config
    (default 10). Card-replacement fees are not affected by this setting.
    """
    from deeco.core.config import Settings

    row = session.scalar(select(BillingSettings).where(BillingSettings.tenant_id == tenant_id))
    if row is not None:
        return row.vat_percent
    return Settings().billing_vat_percent


def set_vat_percent(
    session: Session,
    tenant_id: uuid.UUID,
    percent: int,
    actor: str,
) -> BillingSettingsRead:
    """Upsert the billing VAT percent for the tenant.

    Validates that percent is in [0, 100], writes an audit entry, and returns the
    updated settings. Commits are the caller's responsibility.
    """
    if not (0 <= percent <= 100):
        raise BusinessRuleError("VAT percent must be between 0 and 100 (inclusive).")

    row = session.scalar(select(BillingSettings).where(BillingSettings.tenant_id == tenant_id))
    if row is None:
        row = BillingSettings(tenant_id=tenant_id, vat_percent=percent, created_by=actor)
        session.add(row)
    else:
        row.vat_percent = percent
    session.flush()

    audit.record(
        tenant_id=tenant_id,
        actor=actor,
        action="update_billing_settings",
        entity="billing_settings",
        entity_id=row.id,
        changes={"vat_percent": percent},
    )
    return BillingSettingsRead(vat_percent=row.vat_percent)


def _billing_vat_rate(session: Session, tenant_id: uuid.UUID) -> Decimal:
    """Return the tenant's VAT rate for parking allocation fees as a Decimal fraction.

    Reads the per-tenant billing_settings row (editable in Admin > Rates and settings),
    falling back to BILLING_VAT_PERCENT from config (default 10). Card-replacement fees
    keep Parking's own VAT rate and are unaffected.
    """
    return Decimal(get_vat_percent(session, tenant_id)) / 100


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
            amount=int(data.amount),
        )
        session.add(row)
        session.flush()
    else:
        row.amount = int(data.amount)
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
    # issue_date is the calendar date the notice was sent; due_date is 9 days later so the
    # 10-day window is inclusive (sent on the 1st → due on the 10th = 1st + 9 days).
    issue_date: date | None = notice.sent_at.date() if notice.sent_at else None
    due_date: date | None = issue_date + timedelta(days=9) if issue_date else None
    snapshot = notice.input_snapshot or {}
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
        proposed_by=notice.proposed_by,
        proposed_at=notice.proposed_at,
        missing_rates=list(snapshot.get("missing_rates") or []),
        issue_date=issue_date,
        due_date=due_date,
        paid_at=notice.paid_at,
        manually_adjusted=bool(snapshot.get("manual_adjusted", False)),
    )


def _with_summary(
    session: Session, tenant_id: uuid.UUID, reads: list[NoticeRead]
) -> list[NoticeRead]:
    """Fill the company name, line count and total with VAT (US-20 list view), in two
    queries for the whole list."""
    if not reads:
        return reads
    import deeco.modules.directory.service as directory

    sums = {
        notice_id: (count, total)
        for notice_id, count, total in session.execute(
            select(NoticeLine.notice_id, func.count(), func.sum(NoticeLine.total))
            .where(
                NoticeLine.tenant_id == tenant_id,
                NoticeLine.notice_id.in_([r.id for r in reads]),
            )
            .group_by(NoticeLine.notice_id)
        )
    }
    companies = directory.get_companies(
        session, tenant_id, {r.company_id for r in reads if r.company_id}
    )
    out = []
    for r in reads:
        count, total = sums.get(r.id, (0, None))
        company = companies.get(r.company_id) if r.company_id else None
        out.append(
            r.model_copy(
                update={
                    "company_name": company.name if company else None,
                    "line_count": count,
                    "total": Decimal(total or 0),
                }
            )
        )
    return out


def _reads(session: Session, tenant_id: uuid.UUID, notices: list[Notice]) -> list[NoticeRead]:
    """Notices as the API returns them: "Replaced by ...", company, line count, total."""
    reads = [_notice_to_read(n) for n in notices]
    return _with_summary(session, tenant_id, _with_replacements(session, tenant_id, reads))


def _rate_label(key: str) -> str:
    """'car_full_month' -> 'car, full month', for staff messages."""
    vehicle_type, _, unit = key.partition("_")
    return f"{vehicle_type}, {unit.replace('_', ' ')}"


def _with_replacements(
    session: Session, tenant_id: uuid.UUID, reads: list[NoticeRead]
) -> list[NoticeRead]:
    """Fill "Replaced by ..." on notices an approved correction replaced (US-14)."""
    ids = [r.id for r in reads if r.status == "superseded"]
    if not ids:
        return reads
    replacements = {
        old_id: (new_id, number)
        for new_id, number, old_id in session.execute(
            select(Notice.id, Notice.notice_number, Notice.corrects_notice_id).where(
                Notice.tenant_id == tenant_id,
                Notice.corrects_notice_id.in_(ids),
                Notice.status.not_in(("proposed", "superseded")),
            )
        )
    }
    return [
        r.model_copy(
            update={
                "replaced_by_notice_id": replacements[r.id][0],
                "replaced_by_notice_number": replacements[r.id][1],
            }
        )
        if r.id in replacements
        else r
        for r in reads
    ]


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

    One notice per company and period: a company whose notice is approved, sent or
    corrected is skipped. A draft's lines are made again from today's allocations, card
    fees and rates (same notice and number), so fixing the source data or setting a missing
    rate and generating again corrects or completes it; a draft is returned only when its
    lines or snapshot changed. Lines are never edited by hand (DC-61 decision 13).
    A line whose rate card is missing is not made; the notice records the rate in
    `input_snapshot["missing_rates"]` and is held (approve refuses it).
    Same-month allocations (start and end both in the period) are flagged with a
    warning and excluded from automatic calculation; staff review them manually.

    Calls parking.service for allocations and card fees; calls directory.service
    for company email addresses. Never queries those modules' tables directly.
    """
    # Deferred imports to keep module-level imports light and avoid circular deps.
    import deeco.modules.directory.service as directory
    import deeco.modules.parking.service as parking
    from deeco.modules.offices import leases as offices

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
        session,
        tenant_id,
        on_date=billing_month,
        to_date=last_day,
        limit=10_000,
        with_period_plates=True,
    )
    # Card replacement fees for this billing month.
    card_fees = parking.list_card_fee_lines(session, tenant_id, billing_month)
    # DC-78: rent and service charge of the room leases running in the month.
    rent = offices.rent_lines(session, tenant_id, year, month)

    # Group by company.
    by_company: dict[uuid.UUID, list] = defaultdict(list)
    for v in vehicles:
        by_company[v.company_id].append(v)

    card_fees_by_company: dict[uuid.UUID, list] = defaultdict(list)
    for cf in card_fees:
        card_fees_by_company[cf.company_id].append(cf)

    rent_by_company: dict[uuid.UUID, list] = defaultdict(list)
    for line in rent:
        rent_by_company[line.company_id].append(line)

    # A company with only a room lease gets a notice too (DC-78).
    all_company_ids = set(by_company) | set(card_fees_by_company) | set(rent_by_company)
    if not all_company_ids:
        return []

    companies = directory.get_companies(session, tenant_id, all_company_ids)

    # Use the tenant's billing VAT rate for all allocation lines created this run.
    billing_vat = _billing_vat_rate(session, tenant_id)

    created: list[Notice] = []
    for company_id in sorted(all_company_ids, key=lambda c: companies[c].name.lower()):
        # Look for the in-force notice: not proposed (pending correction) and not superseded.
        # This prevents skipping a company whose only notices are proposed/superseded, and
        # avoids picking up a superseded original instead of its in-force draft correction.
        in_force = session.scalar(
            select(Notice).where(
                Notice.tenant_id == tenant_id,
                Notice.company_id == company_id,
                Notice.period_year == year,
                Notice.period_month == month,
                Notice.status.not_in(("proposed", "superseded")),
            )
        )
        if in_force:
            if in_force.status == "draft":
                existing = in_force
                # Not approved yet (US-20): make the lines again from today's allocations,
                # card fees and rates. This is how a draft is corrected (staff fix the
                # source data, never a line) and how a held notice is completed.
                # Exception: a manually-adjusted draft is not regenerated (A2 edits are kept).
                if (existing.input_snapshot or {}).get("manual_adjusted"):
                    # Staff have hand-edited lines; leave them unchanged.
                    continue
                old_lines = session.scalars(
                    select(NoticeLine).where(
                        NoticeLine.tenant_id == tenant_id, NoticeLine.notice_id == existing.id
                    )
                ).all()
                missing_before = (existing.input_snapshot or {}).get("missing_rates")
                before = (_line_keys(old_lines), missing_before)
                for line in old_lines:
                    session.delete(line)
                session.flush()
                missing = _add_lines(
                    session,
                    tenant_id,
                    existing,
                    billing_month,
                    rates,
                    by_company.get(company_id, []),
                    card_fees_by_company.get(company_id, []),
                    billing_vat=billing_vat,
                )
                office = _add_office_lines(
                    session, tenant_id, existing, rent_by_company.get(company_id, [])
                )
                existing.input_snapshot = {
                    "rates": snapshot_rates,
                    "missing_rates": missing,
                    "office": office,
                }
                # Refresh the recipient snapshot: a draft is rebuilt from today's data, so a
                # notice address added since the draft was first made now takes effect.
                existing.email_to = (
                    ", ".join(directory.get_notice_recipients(session, tenant_id, company_id))
                    or None
                )
                session.flush()
                new_lines = session.scalars(
                    select(NoticeLine).where(
                        NoticeLine.tenant_id == tenant_id, NoticeLine.notice_id == existing.id
                    )
                ).all()
                if (_line_keys(new_lines), missing) != before:
                    created.append(existing)  # Returned only when something changed.
                continue
            # approved / sent / failed: already handled; skip.
            log.info(
                "Skipping notice generation for company %s %d-%02d: already in status %s.",
                company_id,
                year,
                month,
                in_force.status,
            )
            continue
        # No in-force notice: check whether there is any notice at all (a proposed/superseded
        # state means a correction is in progress; we do not create a new notice alongside it).
        any_notice = session.scalar(
            select(Notice).where(
                Notice.tenant_id == tenant_id,
                Notice.company_id == company_id,
                Notice.period_year == year,
                Notice.period_month == month,
            )
        )
        if any_notice:
            log.info(
                "Skipping notice generation for company %s %d-%02d: notice in status %s.",
                company_id,
                year,
                month,
                any_notice.status,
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
        missing = _add_lines(
            session,
            tenant_id,
            notice,
            billing_month,
            rates,
            by_company.get(company_id, []),
            card_fees_by_company.get(company_id, []),
            billing_vat=billing_vat,
        )
        office = _add_office_lines(session, tenant_id, notice, rent_by_company.get(company_id, []))
        notice.input_snapshot = {
            "rates": snapshot_rates,
            "missing_rates": missing,
            "office": office,
        }
        created.append(notice)

    session.flush()
    return _reads(session, tenant_id, created)


def _line_keys(lines) -> list[tuple]:
    """What a notice charges, to tell whether making its lines again changed anything."""
    return sorted(
        (
            line.line_type,
            line.vehicle_type or "",
            line.billing_unit or "",
            line.description or "",
            Decimal(line.amount),
            Decimal(line.total),
        )
        for line in lines
    )


def _computed_line_rows(
    tenant_id: uuid.UUID,
    notice_id: uuid.UUID,
    billing_month: date,
    rates: dict[tuple[str, str], Decimal],
    vehicles: list,
    card_fees: list,
    *,
    billing_vat: Decimal,
    notice_number: str | None = None,
) -> tuple[list[NoticeLine], list[str]]:
    """The NoticeLine rows a notice would have for this data, plus the missing rate keys.

    Returns transient NoticeLine objects (NOT added to a session). _add_lines persists them;
    the drift check (notices_out_of_sync) compares their keys without writing. Keeping this one
    computation shared means a stored notice and the drift check can never disagree.

    billing_vat: the configured VAT fraction for parking allocation fees (e.g. Decimal('0.10')).
    Card-replacement fees use Parking's own VAT rate (from the card-replacement record).
    """
    rows: list[NoticeLine] = []
    missing: set[str] = set()
    for v in vehicles:
        basis = fee_basis(billing_month, v.start_date, v.end_date)
        billing_unit = "full_month" if basis == "full" else "half_month"

        rate_key = (v.vehicle_type, billing_unit)
        if rate_key not in rates:
            # Rate not configured yet (e.g. car rate pending BeBee confirmation): the
            # notice is held until it is set.
            log.warning(
                "No rate card for %s / %s: notice %s is held.",
                v.vehicle_type,
                billing_unit,
                notice_number,
            )
            missing.add(f"{v.vehicle_type}_{billing_unit}")
            continue

        # Use the configured billing VAT rate for allocation lines (not the hardcoded 10%).
        amt, vat_amt, total = calculate_line(rates[rate_key], billing_vat)
        # Show a US-10 vehicle change made during the billed month as "old plate -> new plate"
        # (the fee is one month either way); a space with no change keeps its single plate.
        plates = getattr(v, "period_plates", None) or [v.plate]
        desc = f"{' → '.join(plates)} ({v.member_name})"
        if getattr(v, "space_number", None):
            desc += f" · {v.space_number}"
        rows.append(
            NoticeLine(
                tenant_id=tenant_id,
                notice_id=notice_id,
                line_type="allocation",
                vehicle_type=v.vehicle_type,
                billing_unit=billing_unit,
                description=desc,
                amount=int(amt),
                vat_rate=billing_vat,
                vat_amount=int(vat_amt),
                total=int(total),
            )
        )

    for cf in card_fees:
        # A card replacement row IS the card fee line (US-23): take the fee, VAT and total as
        # Parking computed them, so the notice and the replacement never disagree. The card fee
        # carries VAT at Parking's rate (CARD_FEE_VAT_PERCENT); changing it in Parking changes
        # the notice line with it. Card fees are intentionally not subject to billing_vat.
        desc = f"Lost/damaged card: {cf.old_card_code} → {cf.new_card_code}"
        rows.append(
            NoticeLine(
                tenant_id=tenant_id,
                notice_id=notice_id,
                line_type="card_fee",
                description=desc,
                amount=int(cf.fee_amount),
                vat_rate=Decimal(cf.vat_rate_percent) / 100,
                vat_amount=int(cf.vat_amount),
                total=int(cf.total_amount),
            )
        )
    return rows, sorted(missing)


def _add_lines(
    session: Session,
    tenant_id: uuid.UUID,
    notice: Notice,
    billing_month: date,
    rates: dict[tuple[str, str], Decimal],
    vehicles: list,
    card_fees: list,
    *,
    billing_vat: Decimal,
) -> list[str]:
    """Add a notice's allocation and card fee lines; return the rate cards that were
    missing ("car_full_month"), whose lines were not made.

    billing_vat: the configured VAT fraction for parking allocation fees (e.g. Decimal('0.10')).
    Card-replacement fees use Parking's own VAT rate (from the card-replacement record).
    """
    rows, missing = _computed_line_rows(
        tenant_id,
        notice.id,
        billing_month,
        rates,
        vehicles,
        card_fees,
        billing_vat=billing_vat,
        notice_number=notice.notice_number,
    )
    for row in rows:
        session.add(row)
    return missing


# DC-78: office rent and service charge carry 10% VAT. Not the tenant's configured parking VAT
# (`_billing_vat_rate`): that setting is for parking fees.
_OFFICE_VAT_RATE = Decimal("0.10")


def _add_office_lines(
    session: Session, tenant_id: uuid.UUID, notice: Notice, rent_lines: list
) -> dict[str, dict]:
    """DC-78: one rent line per room lease, and a service charge line where the lease has
    one, each with 10% VAT. Amounts come from Office spaces (`rules.prorate`, by day). Returns
    each line's inputs for the snapshot, keyed "<lease id>:<line type>", so the recheck can
    work the amount out again."""
    snapshot: dict[str, dict] = {}
    for rent in rent_lines:
        charges = [("office_rent", rent.monthly_fee, rent.rent)]
        if rent.service is not None:
            charges.append(("office_service", rent.service_fee, rent.service))
        for line_type, fee, base in charges:
            amt, vat_amt, total = calculate_line(Decimal(base), _OFFICE_VAT_RATE)
            session.add(
                NoticeLine(
                    tenant_id=tenant_id,
                    notice_id=notice.id,
                    line_type=line_type,
                    source_id=rent.lease_id,
                    description=office_line_description(rent, line_type),
                    amount=int(amt),
                    vat_rate=_OFFICE_VAT_RATE,
                    vat_amount=int(vat_amt),
                    total=int(total),
                )
            )
            snapshot[f"{rent.lease_id}:{line_type}"] = {
                "fee": fee,
                "days": rent.days,
                "days_in_month": rent.days_in_month,
            }
    return snapshot


def office_line_description(rent, line_type: str) -> str:
    """The text of an office line, English then Vietnamese (customers read it):
    "Office rent: Room 3.02 (1–31 Dec 2026) / Tiền thuê văn phòng: Phòng 3.02 (01/12/2026 –
    31/12/2026)". A part month says the days: "· 17 of 31 days / 17/31 ngày"."""
    first, last = rent.first_day, rent.last_day
    en_period = f"{first.day}–{last.day} {last:%b %Y}"
    vi_period = f"{first:%d/%m/%Y} – {last:%d/%m/%Y}"
    if rent.days < rent.days_in_month:
        en_period += f" · {rent.days} of {rent.days_in_month} days"
        vi_period += f" · {rent.days}/{rent.days_in_month} ngày"
    room = rent.room_name
    if line_type == "office_service":
        area = f"{rent.area_m2.normalize():f}"
        return (
            f"Service charge: Room {room}, {area} m² ({en_period}) / "
            f"Phí quản lý: Phòng {room}, {area} m² ({vi_period})"
        )
    if rent.kind == "cowork":
        return (
            f"Cowork: Room {room}, {rent.seats} seats ({en_period}) / "
            f"Chỗ ngồi chung: Phòng {room}, {rent.seats} chỗ ({vi_period})"
        )
    return (
        f"Office rent: Room {room} ({en_period}) / Tiền thuê văn phòng: Phòng {room} ({vi_period})"
    )


def _vietnamese_part(description: str | None) -> str:
    """The Vietnamese half of a bilingual office line, for the Vietnamese PDF invoice."""
    text = description or ""
    return text.split(" / ", 1)[1] if " / " in text else text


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
    notice_number: str | None = None,
) -> list[NoticeRead]:
    """Return notices for the tenant, optionally filtered by status, company, period or
    notice number (the number a customer quotes in a fee dispute)."""
    query = select(Notice).where(Notice.tenant_id == tenant_id)
    if notice_number:
        query = query.where(Notice.notice_number == notice_number.strip())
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
    return _reads(session, tenant_id, list(session.scalars(query).all()))


def get_notice(session: Session, tenant_id: uuid.UUID, notice_id: uuid.UUID) -> NoticeDetail:
    """Return a notice with all its lines."""
    notice = _get_notice(session, tenant_id, notice_id)
    lines_rows = session.scalars(
        select(NoticeLine)
        .where(NoticeLine.tenant_id == tenant_id, NoticeLine.notice_id == notice_id)
        .order_by(NoticeLine.created_at)
    ).all()
    (read,) = _reads(session, tenant_id, [notice])
    return NoticeDetail(
        **read.model_dump(),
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
    missing = (notice.input_snapshot or {}).get("missing_rates") or []
    if missing:
        # US-20: a notice with a line that has no rate is held, never sent short.
        raise BusinessRuleError(
            "This notice is held: there is no rate for "
            + "; ".join(_rate_label(k) for k in missing)
            + ". Set the rate card, then make the month's notices again."
        )
    notice.status = "approved"
    notice.approved_by = approved_by
    notice.approved_at = datetime.now(UTC)
    if email_to:
        notice.email_to = email_to
    (read,) = _reads(session, tenant_id, [notice])
    return read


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

    The notice must be 'approved', or 'failed' to send it again (US-20), and must have an
    email_to address. Sending again uses the same idempotency key: the outbound layer
    retries the failed message, and never sends one that went out twice.
    Uses channels.outbound.send_new with an idempotency key so a duplicate call
    never sends twice. Sets status to 'sent' or 'failed' and commits.
    """
    # Deferred import to avoid a module-level circular dependency.
    from deeco.modules.channels import outbound
    from deeco.modules.channels.outbound import SendResult
    from deeco.modules.channels.schemas import EmailAttachment

    notice = _get_notice(session, tenant_id, notice_id)
    if notice.status == "proposed":
        # US-14: a corrected amount reaches the customer only after accounting approves it.
        raise BusinessRuleError("Accounting has not approved this corrected notice yet.")
    if notice.status not in ("approved", "failed"):
        raise BusinessRuleError(f"Cannot send a notice with status {notice.status!r}.")
    # If the snapshot has no recipient (e.g. the notice address was added after the notice was
    # made), fill it from the company's current addresses now, so staff need not re-make the
    # notice. Only fill when empty; a stored address is never overwritten (it is the record of
    # where the notice was sent).
    if (not notice.email_to or not notice.email_to.strip()) and notice.company_id is not None:
        import deeco.modules.directory.service as directory

        recipients = directory.get_notice_recipients(session, tenant_id, notice.company_id)
        notice.email_to = ", ".join(recipients) or None
    if not notice.email_to or not notice.email_to.strip():
        raise BusinessRuleError(
            "No email address on this notice. Add a notice address under the company first."
        )

    detail = get_notice(session, tenant_id, notice_id)
    # A corrected notice also states what it replaces and the difference (US-14).
    replaces = (
        get_notice(session, tenant_id, notice.corrects_notice_id)
        if notice.corrects_notice_id
        else None
    )
    subject, body = _build_notice_email(detail, replaces=replaces)

    # Attach two PDFs (US-20): the BIZONE vehicle list and the PAYMENT REQUEST invoice.
    # Both are built fresh at send time; a resend rebuilds them under the same idempotency key.
    attachments: list[EmailAttachment] = []
    if notice.company_id is not None:
        # Strip characters unsafe in file names so the name stays readable everywhere.
        import re

        safe_company = re.sub(r'[\\/:*?"<>|]', "", detail.company_name or "").strip()
        mm = notice.period_month
        yyyy = notice.period_year

        vehicle_list_pdf = build_notice_vehicle_list_pdf(
            session, tenant_id, notice.period_year, notice.period_month, notice.company_id
        )
        attachments.append(
            EmailAttachment(
                filename=f"{safe_company} - DS Gửi xe Tháng {mm:02d} Năm {yyyy}.pdf",
                content=vehicle_list_pdf,
                content_type="application/pdf",
            )
        )

        invoice_pdf = build_notice_invoice_pdf(session, tenant_id, notice_id)
        attachments.append(
            EmailAttachment(
                filename=f"INV_{safe_company}_invoice_primary.pdf",
                content=invoice_pdf,
                content_type="application/pdf",
            )
        )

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
        attachments=attachments,
    )

    # outbound reports the delivery as a status; anything but "sent" is not delivered.
    send_status = "sent" if result.status == "sent" else "failed"
    if send_status == "sent":
        notice.status = "sent"
        notice.sent_at = datetime.now(UTC)
        notice.failed_reason = None
    else:
        notice.status = "failed"
        notice.failed_reason = f"Send status: {result.status}"

    # Log this send in billing_notice_sends so GET /sends returns a complete history.
    _log_notice_send(
        session,
        tenant_id=tenant_id,
        notice=notice,
        to_addresses=[a.strip() for a in notice.email_to.split(",") if a.strip()],
        actor=actor,
        status=send_status,
        kind="original",
    )

    (read,) = _reads(session, tenant_id, [notice])
    return read


# ---------------------------------------------------------------------------
# Batch send (US-20): "Approve and send all ready"
# ---------------------------------------------------------------------------

# Gmail counts its sending limit over a rolling day.
SEND_WINDOW = timedelta(hours=24)
_RATE_LIMITED = "Send status: rate_limited"


def send_quota(
    session: Session, tenant_id: uuid.UUID, limit: int, now: datetime | None = None
) -> SendQuota:
    """How many more notices may be sent: `limit` minus the notices sent in the last 24
    hours. The limit is billing's share of the mailbox (`BILLING_DAILY_SEND_LIMIT`); other
    mail from the mailbox is not counted, and Gmail refusing stops a batch anyway."""
    since = (now or datetime.now(UTC)) - SEND_WINDOW
    sent = (
        session.scalar(
            select(func.count()).where(Notice.tenant_id == tenant_id, Notice.sent_at >= since)
        )
        or 0
    )
    return SendQuota(limit=limit, sent_last_24h=sent, remaining=max(limit - sent, 0))


def send_ready(
    session: Session,
    tenant_id: uuid.UUID,
    year: int,
    month: int,
    *,
    account,
    adapter,
    actor: str,
    daily_limit: int,
) -> SendReadyResult:
    """Approve and send every ready notice of a period, within the daily limit.

    Ready: a draft that is not held and has an email address, or an approved or failed
    notice with one. In notice number order; each draft is approved by `actor` just before
    it is sent. Commits after each notice (the email is already out), so a batch that stops
    half way keeps what was sent; the rest is sent by the next batch. Stops at the daily
    limit or when Gmail refuses more mail.
    """
    candidates = session.scalars(
        select(Notice)
        .where(
            Notice.tenant_id == tenant_id,
            Notice.period_year == year,
            Notice.period_month == month,
            Notice.status.in_(("draft", "approved", "failed")),
        )
        .order_by(Notice.notice_number)
    ).all()
    import deeco.modules.directory.service as directory

    held = no_email = 0
    ready: list[uuid.UUID] = []
    for notice in candidates:
        if notice.status == "draft" and (notice.input_snapshot or {}).get("missing_rates"):
            held += 1
        elif (notice.email_to or "").strip():
            ready.append(notice.id)
        elif notice.company_id is not None and directory.get_notice_recipients(
            session, tenant_id, notice.company_id
        ):
            # Snapshot has no recipient, but the company has an address now: send_notice fills
            # it from the current data, so the notice is ready after all.
            ready.append(notice.id)
        else:
            no_email += 1

    remaining = send_quota(session, tenant_id, daily_limit).remaining
    sent: list[NoticeRead] = []
    failed: list[NoticeRead] = []
    stopped: str | None = None
    for notice_id in ready:
        if remaining <= 0:
            stopped = (
                f"The daily limit of {daily_limit} notices is reached; "
                "the other ready notices are sent by the next batch."
            )
            break
        # Locked, so two batches at once never approve or send the same notice twice.
        notice = session.scalar(
            select(Notice)
            .where(Notice.tenant_id == tenant_id, Notice.id == notice_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if notice is None or notice.status not in ("draft", "approved", "failed"):
            continue  # Another batch handled it meanwhile.
        if notice.status == "draft":
            approve_notice(session, tenant_id, notice_id, approved_by=actor)
        read = send_notice(
            session, tenant_id, notice_id, account=account, adapter=adapter, actor=actor
        )
        session.commit()
        if read.status == "sent":
            sent.append(read)
            remaining -= 1
            continue
        failed.append(read)
        if read.failed_reason == _RATE_LIMITED:
            stopped = (
                "Gmail refused more emails for now (its sending limit); "
                "the other ready notices are sent by the next batch."
            )
            break
    return SendReadyResult(
        sent=sent,
        failed=failed,
        no_email=no_email,
        held=held,
        left_over=len(ready) - len(sent) - len(failed),
        stopped_reason=stopped,
        quota=send_quota(session, tenant_id, daily_limit),
    )


def _vi_number(value: Decimal | int, *, signed: bool = False) -> str:
    """Whole VND the Vietnamese way, with dots between thousands: 605.000, -55.000."""
    text = f"{int(value):+,}" if signed else f"{int(value):,}"
    return text.replace(",", ".")


def _build_notice_email(
    detail: "NoticeDetail", replaces: "NoticeDetail | None" = None
) -> tuple[str, str]:
    """Build the subject and plain-text body for a payment notice email.

    A short notice only: the greeting, the period, the total and a pointer to the attached
    PDF, which carries the per-vehicle breakdown (so the email is not repeated). Vietnamese
    first, English below. A corrected notice (US-14) also states the notice it replaces and
    the difference.
    """
    import calendar

    month = detail.period_month
    year = detail.period_year
    num = detail.notice_number or ""
    company = detail.company_name or "Quý khách"
    total_all = sum(line.total for line in detail.lines)
    month_name = calendar.month_name[month]  # English month name, e.g. "January"

    correction_vi = correction_en = ""
    if replaces is not None:
        old_total = _total(replaces)
        diff = total_all - old_total
        correction_vi = (
            f"Thông báo này thay thế thông báo {replaces.notice_number}. "
            f"Tổng cũ: {_vi_number(old_total)} VND; tổng mới: {_vi_number(total_all)} VND; "
            f"chênh lệch: {_vi_number(diff, signed=True)} VND.\n\n"
        )
        correction_en = (
            f"This notice replaces notice {replaces.notice_number}. "
            f"Old total: {int(old_total):,} VND; new total: {int(total_all):,} VND; "
            f"difference: {int(diff):+,} VND.\n\n"
        )

    # Bold (rendered by rich_text.to_html on send): company name, total, the 7th-of-month date.
    body_vi = (
        f"Kính gửi Quý Công ty **{company}**,\n\n"
        f"Em xin gửi đề nghị thanh toán chi phí gửi xe tháng {month:02d}/{year} "
        f"(số phiếu {num}).\n\n" + correction_vi + f"Tổng cộng: **{_vi_number(total_all)} VND**.\n"
        "Chi tiết danh sách xe và phí có trong các tệp PDF đính kèm.\n\n"
        "Anh/Chị vui lòng kiểm tra giúp em. Trường hợp không có điều chỉnh, bên em sẽ tiến "
        "hành xuất hóa đơn GTGT **trước ngày 07 hàng tháng**.\n"
        "Nếu có thắc mắc, Anh/Chị vui lòng phản hồi email này kèm số phiếu.\n\n"
        "Trân trọng,\nBan quản lý BeBee\n"
    )

    body_en = (
        f"\n---\nDear **{company}**,\n\n"
        f"Please find BeBee's parking fee request for {month:02d}/{year} (notice {num}).\n\n"
        + correction_en
        + f"Total: **{int(total_all):,} VND**.\n"
        "The vehicle list and the fees are in the attached PDFs.\n\n"
        "Please review. If there is nothing to adjust, we will issue the VAT invoice "
        "**before the 7th of the month**.\n"
        "Reply to this email quoting the notice number if you have any questions.\n\n"
        "Best regards,\nBeBee Management\n"
    )

    if replaces is not None:
        subject = f"BeBee Space | Payment Request (Revised) — Due in {month_name} {year}"
    else:
        subject = f"BeBee Space | Payment Request Due in {month_name} {year}"
    return subject, body_vi + body_en


# ---------------------------------------------------------------------------
# Recheck (US-13)
# ---------------------------------------------------------------------------


def recheck_notice(session: Session, tenant_id: uuid.UUID, notice_id: uuid.UUID) -> RecheckResult:
    """Recheck a disputed notice by recomputing each line from the stored snapshot.

    Uses the same calculate_line function that generated the original lines so the
    two can never drift apart. Returns 'correct', 'mismatch' or 'cannot_tell'.
    """
    from deeco.modules.offices import rules as office_rules

    notice = _get_notice(session, tenant_id, notice_id)

    lines_rows = session.scalars(
        select(NoticeLine)
        .where(NoticeLine.tenant_id == tenant_id, NoticeLine.notice_id == notice_id)
        .order_by(NoticeLine.created_at)
    ).all()

    # Cannot tell if the snapshot is missing or malformed. Rates are needed only for parking
    # allocation lines (a notice with only office lines may have none, DC-78).
    snapshot_rates = (notice.input_snapshot or {}).get("rates")
    if not snapshot_rates and any(line.line_type == "allocation" for line in lines_rows):
        return RecheckResult(
            notice_id=notice_id,
            outcome="cannot_tell",
            cannot_tell_reason="Snapshot rates are missing; cannot recompute lines.",
        )

    rates: dict[str, Decimal] = {k: Decimal(v) for k, v in (snapshot_rates or {}).items()}
    office_inputs: dict = (notice.input_snapshot or {}).get("office") or {}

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
        elif line.line_type in OFFICE_LINE_TYPES:
            # DC-78: the lease's fee for the days in the month, with the same rule as when the
            # line was made.
            inputs = office_inputs.get(f"{line.source_id}:{line.line_type}")
            if not inputs:
                return RecheckResult(
                    notice_id=notice_id,
                    outcome="cannot_tell",
                    cannot_tell_reason="Snapshot is missing the inputs of an office line.",
                )
            base = office_rules.prorate(
                int(inputs["fee"]), int(inputs["days"]), int(inputs["days_in_month"])
            )
            computed_amt, computed_vat, computed_total = calculate_line(
                Decimal(base), line.vat_rate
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


# ---------------------------------------------------------------------------
# Corrections (US-14)
# ---------------------------------------------------------------------------
#
# Workflow:
# 1. Staff open the Fee check of a disputed notice. When the recheck (US-13) finds a
#    mismatch, `propose_correction` builds a new notice for the same company and month:
#    every line of the old notice, with the recomputed amounts where the recheck differs.
#    It is `proposed` and points at the old notice (`corrects_notice_id`). Nothing reaches
#    the customer: a proposed notice cannot be sent.
# 2. `approve_correction`: an accounting user approves it. In one transaction the old notice
#    becomes `superseded` (kept, shown as "Replaced by ...") and the correction `approved`.
#    A second approver is required when the proposer may not approve their own correction
#    (setting off) or when the total changes by the limit or more. An audit entry records
#    the approver and the old and new totals.
# 3. The approved correction is sent like any notice (`send_notice`), with the difference.
#    The dispute reply (`ReplyDraft`) is built in code from the same amounts; staff send it
#    from the request (US-17) and may do so before approval, saying a correction is coming.
# Decisions: docs/decisions/DC-55-us-14-correct-wrong-notice.md.


@dataclass(frozen=True)
class CorrectionPolicy:
    """Who may approve a correction, from the settings (US-14)."""

    # Lower-cased emails of BeBee's accounting staff; only they may approve.
    accounting_emails: frozenset[str]
    # Whether the person who proposed a correction may approve it below the limit.
    self_approval: bool
    # A total change of this many VND or more (more or less) always needs a second approver.
    second_approver_from: Decimal

    @classmethod
    def from_settings(cls, settings) -> "CorrectionPolicy":
        emails = {e.strip().lower() for e in settings.billing_accounting_emails.split(",")}
        return cls(
            accounting_emails=frozenset(e for e in emails if e),
            self_approval=settings.billing_correction_self_approval,
            second_approver_from=Decimal(settings.billing_correction_second_approver_from),
        )

    def needs_second_approver(self, difference: Decimal) -> bool:
        return not self.self_approval or abs(difference) >= self.second_approver_from


def _total(notice: NoticeDetail) -> Decimal:
    """A notice's total with VAT: the sum of its line totals."""
    return sum((line.total for line in notice.lines), Decimal(0))


def _open_correction(session: Session, tenant_id: uuid.UUID, notice_id: uuid.UUID):
    """The correction of `notice_id` that is proposed or in force, newest first; or None."""
    return session.scalar(
        select(Notice)
        .where(
            Notice.tenant_id == tenant_id,
            Notice.corrects_notice_id == notice_id,
            Notice.status != "superseded",
        )
        .order_by(Notice.created_at.desc())
        .limit(1)
    )


def propose_correction(
    session: Session,
    tenant_id: uuid.UUID,
    notice_id: uuid.UUID,
    actor: str,
    policy: CorrectionPolicy,
) -> CorrectionRead:
    """Propose a corrected notice from the recheck of `notice_id` (workflow step 1).

    Refused unless the recheck finds a mismatch. Proposing twice returns the open proposal.
    Flushes; the caller commits.
    """
    old = session.scalar(
        select(Notice)
        .where(Notice.tenant_id == tenant_id, Notice.id == notice_id)
        .with_for_update()
    )
    if old is None:
        raise NotFoundError("Notice not found.")
    if old.status in ("proposed", "superseded", "draft"):
        raise BusinessRuleError(
            f"Only a notice that was approved or sent can be corrected; this one is {old.status!r}."
        )
    # A second click (or another staff member) gets the proposal that already exists.
    existing = _open_correction(session, tenant_id, old.id)
    if existing is not None:
        return get_correction(session, tenant_id, old.id, policy)

    # Recompute the old notice (US-13); only a mismatch has something to correct.
    recheck = recheck_notice(session, tenant_id, old.id)
    if recheck.outcome == "cannot_tell":
        raise BusinessRuleError(
            f"The recheck cannot tell: {recheck.cannot_tell_reason} Ask accounting (US-15)."
        )
    if recheck.outcome != "mismatch":
        raise BusinessRuleError("The recheck found the notice correct: nothing to correct.")

    # The correction keeps the old notice's company, month, recipients and snapshot; its
    # number is the old one with a correction suffix (BEE-2026-11-001-C1), so the monthly
    # numbering keeps no gaps.
    corrections_so_far = session.scalar(
        select(func.count()).where(
            Notice.tenant_id == tenant_id, Notice.corrects_notice_id == old.id
        )
    )
    correction = Notice(
        tenant_id=tenant_id,
        company_id=old.company_id,
        period_year=old.period_year,
        period_month=old.period_month,
        notice_number=f"{old.notice_number}-C{corrections_so_far + 1}",
        status="proposed",
        email_to=old.email_to,
        corrects_notice_id=old.id,
        input_snapshot=old.input_snapshot,
        proposed_by=actor,
        proposed_at=datetime.now(UTC),
        created_by=actor,
    )
    session.add(correction)
    session.flush()

    # Every old line is copied; a line the recheck found wrong takes the recomputed amounts.
    old_lines = {
        line.id: line
        for line in session.scalars(
            select(NoticeLine).where(
                NoticeLine.tenant_id == tenant_id, NoticeLine.notice_id == old.id
            )
        )
    }
    for compared in recheck.lines:
        line = old_lines[compared.line_id]
        session.add(
            NoticeLine(
                tenant_id=tenant_id,
                notice_id=correction.id,
                line_type=line.line_type,
                vehicle_type=line.vehicle_type,
                billing_unit=line.billing_unit,
                description=line.description,
                source_id=line.source_id,
                amount=int(compared.computed_amount),
                vat_rate=line.vat_rate,
                vat_amount=int(compared.computed_vat_amount),
                total=int(compared.computed_total),
                created_by=actor,
            )
        )
    try:
        session.flush()
    except IntegrityError:
        # Another proposal for the same notice won the race: show that one instead.
        session.rollback()
        if _open_correction(session, tenant_id, notice_id) is None:
            raise
        return get_correction(session, tenant_id, notice_id, policy)

    result = get_correction(session, tenant_id, old.id, policy)
    audit.record(
        tenant_id=tenant_id,
        actor=actor,
        action="propose_correction",
        entity="notice",
        entity_id=correction.id,
        changes={
            "corrects_notice_id": old.id,
            "old_total": str(result.old_total),
            "new_total": str(result.new_total),
        },
    )
    return result


def get_correction(
    session: Session, tenant_id: uuid.UUID, notice_id: uuid.UUID, policy: CorrectionPolicy
) -> CorrectionRead:
    """The open or approved correction of `notice_id`, with both totals and the reply."""
    correction = _open_correction(session, tenant_id, notice_id)
    if correction is None:
        raise NotFoundError("This notice has no correction.")
    new = get_notice(session, tenant_id, correction.id)
    original = get_notice(session, tenant_id, notice_id)
    old_total, new_total = _total(original), _total(new)
    difference = new_total - old_total
    return CorrectionRead(
        correction=new,
        original=NoticeRead(**original.model_dump(exclude={"lines", "input_snapshot"})),
        old_total=old_total,
        new_total=new_total,
        difference=difference,
        needs_second_approver=policy.needs_second_approver(difference),
        reply_drafts=_reply_drafts(session, tenant_id, original, new, difference),
    )


def approve_correction(
    session: Session,
    tenant_id: uuid.UUID,
    correction_id: uuid.UUID,
    approver_id: str,
    approver_email: str,
    policy: CorrectionPolicy,
) -> CorrectionRead:
    """Accounting approves a proposed correction (workflow step 2). Flushes; the caller
    commits, so superseding the old notice and approving the new one is one transaction."""
    correction = session.scalar(
        select(Notice)
        .where(Notice.tenant_id == tenant_id, Notice.id == correction_id)
        .with_for_update()
    )
    if correction is None or correction.corrects_notice_id is None:
        raise NotFoundError("Correction not found.")
    # Accept both 'proposed' (recheck-based, US-14) and 'draft' (B1 manual correction).
    if correction.status not in ("proposed", "draft"):
        raise BusinessRuleError(f"This correction is already {correction.status!r}.")
    # Only BeBee's accounting staff approve (until Platform has roles: the settings list).
    if approver_email.strip().lower() not in policy.accounting_emails:
        raise BusinessRuleError("Only accounting can approve a corrected notice.")

    current = get_correction(session, tenant_id, correction.corrects_notice_id, policy)
    if current.needs_second_approver and approver_id == correction.proposed_by:
        raise BusinessRuleError(
            "A second accounting user must approve this correction: you proposed it"
            + (
                f" and the total changes by {int(abs(current.difference)):,} VND."
                if abs(current.difference) >= policy.second_approver_from
                else "."
            )
        )

    old = session.scalar(
        select(Notice)
        .where(Notice.tenant_id == tenant_id, Notice.id == correction.corrects_notice_id)
        .with_for_update()
    )
    if old.status == "superseded":
        raise BusinessRuleError("The notice was already replaced by another correction.")
    # The old notice leaves "in force" first, so the one-notice-per-month index allows the
    # correction to take its place.
    old.status = "superseded"
    session.flush()
    correction.status = "approved"
    correction.approved_by = approver_id
    correction.approved_at = datetime.now(UTC)
    session.flush()

    audit.record(
        tenant_id=tenant_id,
        actor=approver_id,
        action="approve_correction",
        entity="notice",
        entity_id=correction.id,
        changes={
            "approver": approver_id,
            "replaces_notice_id": old.id,
            "old_total": str(current.old_total),
            "new_total": str(current.new_total),
            "difference": str(current.difference),
        },
    )
    return get_correction(session, tenant_id, old.id, policy)


def _reply_drafts(
    session: Session,
    tenant_id: uuid.UUID,
    original: NoticeDetail,
    correction: NoticeDetail,
    difference: Decimal,
) -> list[ReplyDraft]:
    """The dispute reply in Vietnamese and English, the company's language first.

    Every amount comes from the saved notices, never from the AI. Before approval it says a
    corrected notice is coming; after approval, that it was approved and is sent by email.
    """
    import deeco.modules.directory.service as directory

    company = (
        directory.get_company(session, tenant_id, original.company_id)
        if original.company_id
        else None
    )
    old, new = int(_total(original)), int(_total(correction))
    diff = int(difference)
    approved = correction.status != "proposed"
    vi_state = (
        f"Kế toán đã duyệt thông báo điều chỉnh {correction.notice_number}; "
        "chúng tôi gửi thông báo này qua một email riêng."
        if approved
        else "Bộ phận kế toán đang duyệt thông báo điều chỉnh; "
        "quý khách sẽ nhận được thông báo này qua email sau khi được duyệt."
    )
    en_state = (
        f"Our accounting team approved the corrected notice {correction.notice_number}; "
        "we are sending it to you in a separate email."
        if approved
        else "Our accounting team is approving a corrected notice; "
        "you will receive it by email once it is approved."
    )
    vi = ReplyDraft(
        language="vi",
        subject=f"Điều chỉnh thông báo phí {original.notice_number}",
        body=(
            "Kính gửi quý khách,\n\n"
            f"Cảm ơn quý khách đã phản hồi. Chúng tôi đã kiểm tra lại thông báo "
            f"{original.notice_number} và thấy có sai sót: số tiền là {_vi_number(old)} VND, "
            f"đúng ra phải là {_vi_number(new)} VND "
            f"(chênh lệch {_vi_number(diff, signed=True)} VND).\n\n"
            f"{vi_state}\n\nTrân trọng,\nBan quản lý BeBee"
        ),
    )
    en = ReplyDraft(
        language="en",
        subject=f"Correction to payment notice {original.notice_number}",
        body=(
            "Dear customer,\n\n"
            f"Thank you for telling us. We checked notice {original.notice_number} and "
            f"found a mistake: it was {old:,} VND and should be {new:,} VND "
            f"(a difference of {diff:+,} VND).\n\n"
            f"{en_state}\n\nBest regards,\nBeBee Building Management"
        ),
    )
    return [en, vi] if company and company.language == "en" else [vi, en]


# ---------------------------------------------------------------------------
# Escalation to accounting (US-15)
# ---------------------------------------------------------------------------
#
# Workflow:
# 1. The recheck (US-13) of a disputed notice cannot tell. Staff open the Fee check, read
#    the holding reply (`holding_replies`: no amount, no judgment on the notice, an answer
#    "within two working days") and press "Send holding reply and ask accounting".
# 2. `escalate_dispute` sends that reply to the customer and assigns the request to
#    accounting (Channels `assignment.assign_to_group`), which also emails accounting the
#    notice number, what the customer says and the recheck result. A dispute row is kept
#    `open`. While assigned, US-18 reminders go to accounting with the usual times.
# 3. Accounting set the outcome (`resolve_escalation`): Mismatch, Notice correct, or Hand
#    back to staff (note required). Each one hands the request back to staff with a note.
#    Accounting's outcome is a human decision; nothing is changed on the notice here.
# Decisions: docs/decisions/DC-56-us-15-escalate-dispute.md.

# Answer time promised in the holding reply (Ti kept the mock's, 28 Nov 2026).
HOLDING_ANSWER_EN = "within two working days"
HOLDING_ANSWER_VI = "trong vòng hai ngày làm việc"

_OUTCOME_NOTES = {
    "mismatch": "Accounting: the notice is wrong. Propose a corrected notice (US-14).",
    "notice_correct": "Accounting: the notice is correct. Reply to the customer.",
    "handed_back": "Accounting handed the dispute back to staff.",
}


def holding_replies(notice: NoticeRead, language: str | None) -> list[ReplyDraft]:
    """The holding reply in both languages, `language` first ('vi' or 'en').

    It says the notice is being checked with accounting and when the answer comes; it
    states no amount and does not say or imply that the notice is right or wrong."""
    month_en = date(notice.period_year, notice.period_month, 1).strftime("%B %Y")
    number = f" {notice.notice_number}" if notice.notice_number else ""
    en = ReplyDraft(
        language="en",
        subject=f"Your parking fee notice{number}",
        body=(
            "Hello, thank you for telling us. We are checking the "
            f"{month_en} notice{number} with our accounting team and will answer "
            f"{HOLDING_ANSWER_EN}."
        ),
    )
    vi = ReplyDraft(
        language="vi",
        subject=f"Phiếu thông báo phí đậu xe{number}",
        body=(
            "Xin chào, cảm ơn quý khách đã báo cho chúng tôi. Chúng tôi đang cùng bộ phận "
            f"kế toán kiểm tra phiếu thông báo phí tháng {notice.period_month}/"
            f"{notice.period_year}{number} và sẽ trả lời {HOLDING_ANSWER_VI}."
        ),
    )
    return [vi, en] if language == "vi" else [en, vi]


def holding_reply_for(
    session: Session,
    tenant_id: uuid.UUID,
    notice_id: uuid.UUID,
    request_id: uuid.UUID,
    policy: "CorrectionPolicy",
) -> HoldingReplyRead:
    """The holding reply for a request about this notice, its language first."""
    from deeco.modules.channels import service as channels

    notice = get_notice(session, tenant_id, notice_id)
    request = channels.get_request(session, tenant_id, request_id)
    language = channels.reply_language(request.language)
    return HoldingReplyRead(
        reply_drafts=holding_replies(notice, language),
        accounting_configured=bool(policy.accounting_emails),
    )


def escalate_dispute(
    session: Session,
    tenant_id: uuid.UUID,
    notice_id: uuid.UUID,
    *,
    request_id: uuid.UUID,
    idempotency_key: str,
    actor: str,
    policy: "CorrectionPolicy",
    adapter_for,  # Callable[[ChannelAccountRead], ChannelAdapter | None]
    app_base_url: str | None = None,
) -> EscalationRead:
    """Send the holding reply, assign the request to accounting and email them (step 2).

    Only for a notice the recheck cannot tell. Asking again returns the open escalation
    and sends nothing twice. Commits."""
    from deeco.modules.channels import assignment
    from deeco.modules.channels import service as channels

    notice = get_notice(session, tenant_id, notice_id)
    existing = _open_escalation(session, tenant_id, request_id, notice_id)
    recheck = recheck_notice(session, tenant_id, notice_id)
    if existing is None and recheck.outcome != "cannot_tell":
        raise BusinessRuleError(
            "The recheck can tell for this notice: "
            + (
                "propose a correction instead."
                if recheck.outcome == "mismatch"
                else "it is correct, so reply to the customer instead."
            )
        )
    recipients = sorted(policy.accounting_emails)
    if not recipients:
        raise BusinessRuleError(
            "No accounting email is set up (BILLING_ACCOUNTING_EMAILS), so accounting "
            "cannot be asked."
        )
    request = channels.get_request(session, tenant_id, request_id)
    language = channels.reply_language(request.language)
    reply = holding_replies(notice, language)[0]
    reason = existing.recheck_reason if existing else recheck.cannot_tell_reason
    subject, body = _accounting_email(notice, request, reason, app_base_url)
    # Commits: the reply is sent once per key, the request assigned, accounting emailed.
    assignment.assign_to_group(
        session,
        tenant_id,
        request_id,
        group=assignment.ACCOUNTING,
        holding_reply=reply.body,
        idempotency_key=idempotency_key,
        recipients=recipients,
        email_subject=subject,
        email_body=body,
        actor=actor,
        adapter_for=adapter_for,
    )
    if existing is not None:
        return _escalation_read(existing)
    row = DisputeEscalation(
        tenant_id=tenant_id,
        request_id=request_id,
        notice_id=notice_id,
        status="open",
        recheck_reason=reason,
        created_by=actor,
    )
    session.add(row)
    try:
        session.flush()
    except IntegrityError:
        # Asked at the same moment from another screen: that one is the escalation.
        session.rollback()
        row = _open_escalation(session, tenant_id, request_id, notice_id)
        assert row is not None
        return _escalation_read(row)
    audit.record(
        tenant_id=tenant_id,
        actor=actor,
        action="escalate_dispute",
        entity="billing_dispute_escalation",
        entity_id=row.id,
        changes={"notice_id": notice_id, "request_id": request_id},
    )
    session.commit()
    return _escalation_read(row)


def get_escalation(session: Session, tenant_id: uuid.UUID, notice_id: uuid.UUID) -> EscalationRead:
    """The latest escalation of a notice. 404 when it has none."""
    row = session.scalar(
        select(DisputeEscalation)
        .where(DisputeEscalation.tenant_id == tenant_id, DisputeEscalation.notice_id == notice_id)
        .order_by(DisputeEscalation.created_at.desc())
        .limit(1)
    )
    if row is None:
        raise NotFoundError("This notice was not sent to accounting.")
    return _escalation_read(row)


def resolve_escalation(
    session: Session,
    tenant_id: uuid.UUID,
    escalation_id: uuid.UUID,
    *,
    outcome: str,
    note: str | None,
    actor_id: str,
    actor_email: str,
    policy: "CorrectionPolicy",
) -> EscalationRead:
    """Accounting's outcome (step 3): the request goes back to staff with a note. Commits."""
    from deeco.modules.channels import assignment

    if outcome not in _OUTCOME_NOTES:
        raise BusinessRuleError(f"Unknown outcome: {outcome}")
    if actor_email.strip().lower() not in policy.accounting_emails:
        raise BusinessRuleError("Only accounting can set the outcome of a dispute.")
    note = (note or "").strip()
    if outcome == "handed_back" and not note:
        raise BusinessRuleError("Write a short note for staff when you hand the dispute back.")
    row = session.scalar(
        select(DisputeEscalation)
        .where(DisputeEscalation.tenant_id == tenant_id, DisputeEscalation.id == escalation_id)
        .with_for_update()
    )
    if row is None:
        raise NotFoundError("Escalation not found.")
    if row.status != "open":
        session.rollback()
        raise BusinessRuleError("Accounting already set the outcome of this dispute.")
    handback = _OUTCOME_NOTES[outcome] + (f" Note: {note}" if note else "")
    # Flush-only; committed with the outcome below.
    assignment.hand_back(
        session,
        tenant_id,
        row.request_id,
        group=assignment.ACCOUNTING,
        note=handback[: assignment.MAX_NOTE],
        actor=actor_id,
    )
    row.status = outcome
    row.outcome_note = note or None
    row.resolved_by = actor_id
    row.resolved_at = datetime.now(UTC)
    audit.record(
        tenant_id=tenant_id,
        actor=actor_id,
        action="resolve_dispute_escalation",
        entity="billing_dispute_escalation",
        entity_id=row.id,
        changes={"outcome": outcome, "note_length": len(note)},
    )
    session.commit()
    return _escalation_read(row)


def _open_escalation(
    session: Session, tenant_id: uuid.UUID, request_id: uuid.UUID, notice_id: uuid.UUID
) -> DisputeEscalation | None:
    return session.scalar(
        select(DisputeEscalation).where(
            DisputeEscalation.tenant_id == tenant_id,
            DisputeEscalation.request_id == request_id,
            DisputeEscalation.notice_id == notice_id,
            DisputeEscalation.status == "open",
        )
    )


def _escalation_read(row: DisputeEscalation) -> EscalationRead:
    return EscalationRead(
        id=row.id,
        request_id=row.request_id,
        notice_id=row.notice_id,
        status=row.status,
        recheck_reason=row.recheck_reason,
        outcome_note=row.outcome_note,
        resolved_by=row.resolved_by,
        resolved_at=row.resolved_at,
        created_by=row.created_by,
        created_at=row.created_at,
    )


def _accounting_email(
    notice: NoticeDetail, request, reason: str | None, app_base_url: str | None
) -> tuple[str, str]:
    """The email to accounting, English (internal): the notice, what the customer says and
    the recheck result. No customer address or email text (PDPL)."""
    number = notice.notice_number or "without a number"
    subject = f"Fee dispute for accounting: notice {number} (request #{request.request_number})"
    claim = request.summary_en or request.summary or "see the request"
    lines = [
        "The recheck cannot settle this fee dispute. Staff sent the customer a holding reply "
        f"(an answer {HOLDING_ANSWER_EN}) and assigned the request to accounting.",
        "",
        f"Notice: {number}",
        f"Company: {request.company_name or 'not known'}",
        f"Period: {notice.period_month:02d}/{notice.period_year}",
        f"Total: {int(_total(notice)):,} VND",
        "",
        f"What the customer says: {claim}",
        f"Recheck: cannot tell. {reason or ''}".rstrip(),
        "",
        "Set the outcome on the Fee check: Mismatch, Notice correct, or Hand back to staff.",
    ]
    if app_base_url:
        base = app_base_url.rstrip("/")
        lines += ["", f"Open the fee check: {base}/requests/fee-check?request={request.id}"]
    return subject, "\n".join(lines)


# ---------------------------------------------------------------------------
# Monthly parking list export (US-20)
# ---------------------------------------------------------------------------


def _priced_monthly_vehicles(
    session: Session,
    tenant_id: uuid.UUID,
    year: int,
    month: int,
    company_id: uuid.UUID | None = None,
) -> tuple[date, list[tuple["ParkedVehicle", str, int, int, int, bool]]]:
    """Vehicles holding a space in the billing month, each priced from the current rate cards.

    Shared by the XLSX and PDF monthly-list exports (US-20) so the fee calculation lives in one
    place. Returns (billing_month, rows), where each row is
    (vehicle, basis, amount, vat_amount, total, rate_missing) with whole-VND integer amounts.
    """
    import deeco.modules.parking.service as parking

    billing_month = date(year, month, 1)
    last_day = date(year, month, monthrange(year, month)[1])

    rates: dict[tuple[str, str], Decimal] = {
        (rc.vehicle_type, rc.billing_unit): rc.amount
        for rc in session.scalars(select(RateCard).where(RateCard.tenant_id == tenant_id)).all()
    }

    vehicles = parking.list_vehicles(
        session,
        tenant_id,
        on_date=billing_month,
        to_date=last_day,
        with_period_plates=True,
        company_id=company_id,
        limit=10_000,
    )

    billing_vat = _billing_vat_rate(session, tenant_id)
    rows: list[tuple[ParkedVehicle, str, int, int, int, bool]] = []
    for v in vehicles:
        basis = fee_basis(billing_month, v.start_date, v.end_date)
        billing_unit = "full_month" if basis == "full" else "half_month"
        rate = rates.get((v.vehicle_type, billing_unit))
        if rate is not None:
            amt, vat_amt, line_total = calculate_line(rate, billing_vat)
        else:
            amt = vat_amt = line_total = Decimal(0)
        rows.append((v, basis, int(amt), int(vat_amt), int(line_total), rate is None))
    return billing_month, rows


def export_monthly_list(
    session: Session,
    tenant_id: uuid.UUID,
    year: int,
    month: int,
    company_id: uuid.UUID | None = None,
) -> bytes:
    """Export the monthly parking registration list as an XLSX file in BeBee's template.

    Columns match BeBee's "Danh sách đăng ký đậu xe tháng" template (DC-26 import).
    Each row is one vehicle holding a space in the billing period, with the fee basis,
    amount, VAT and total calculated from the current rate cards.
    When company_id is given, only that company's rows are exported.
    """
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    _, priced = _priced_monthly_vehicles(session, tenant_id, year, month, company_id)

    wb = Workbook()
    ws = wb.active
    ws.title = f"Tháng {month:02d}-{year}"

    header_font = Font(bold=True, size=11)
    title_font = Font(bold=True, size=14)
    border = Border(
        left=Side(style="thin"),
        right=Side(style="thin"),
        top=Side(style="thin"),
        bottom=Side(style="thin"),
    )
    header_fill = PatternFill(start_color="D9E1F2", end_color="D9E1F2", fill_type="solid")
    center = Alignment(horizontal="center", vertical="center", wrap_text=True)
    right_align = Alignment(horizontal="right", vertical="center")

    ws.merge_cells("A1:P1")
    ws["A1"] = f"DANH SÁCH ĐĂNG KÝ ĐẬU XE THÁNG {month:02d}/{year}"
    ws["A1"].font = title_font
    ws["A1"].alignment = Alignment(horizontal="center")

    headers_row1 = [
        "STT",
        "Tên CTY",
        "Mã Thẻ\n(Tòa nhà cấp)",
        "Chủ xe",
        "Số xe",
        "Loại nhãn hiệu xe",
        "Xe 04 bánh",
        "Xe 02 bánh",
        "Ngày bắt đầu",
        "Ngày kết thúc",
        "Tính Phí",
        "",
        "Thành tiền",
        "Thuế (10%)",
        "Tổng cộng",
        "Ghi chú",
    ]
    sub_headers = {11: "1 Tháng", 12: "1/2 Tháng"}

    for col_idx, text in enumerate(headers_row1, 1):
        cell = ws.cell(row=3, column=col_idx, value=text)
        cell.font = header_font
        cell.fill = header_fill
        cell.border = border
        cell.alignment = center
    ws.merge_cells("K3:L3")

    for col_idx, text in sub_headers.items():
        cell = ws.cell(row=4, column=col_idx, value=text)
        cell.font = header_font
        cell.fill = header_fill
        cell.border = border
        cell.alignment = center
    for col_idx in range(1, 17):
        if col_idx not in sub_headers:
            ws.merge_cells(start_row=3, start_column=col_idx, end_row=4, end_column=col_idx)
            ws.cell(row=4, column=col_idx).border = border

    row_num = 5
    total_amount = 0
    total_vat = 0
    total_all = 0

    for idx, (v, basis, amt, vat_amt, line_total, rate_missing) in enumerate(priced, 1):
        total_amount += amt
        total_vat += vat_amt
        total_all += line_total

        values = [
            idx,
            v.company_name,
            v.card_code or "",
            v.member_name,
            v.plate,
            v.brand_model or "",
            "✓" if v.vehicle_type == "car" else "",
            "✓" if v.vehicle_type == "scooter" else "",
            v.start_date.strftime("%d/%m/%Y"),
            v.end_date.strftime("%d/%m/%Y") if v.end_date else "",
            "✓" if basis == "full" else "",
            "✓" if basis == "half" else "",
            amt,
            vat_amt,
            line_total,
            "Chưa có giá" if rate_missing else "",
        ]
        for col_idx, val in enumerate(values, 1):
            cell = ws.cell(row=row_num, column=col_idx, value=val)
            cell.border = border
            if col_idx >= 13 and col_idx <= 15:
                cell.alignment = right_align
                cell.number_format = "#,##0"
            elif col_idx in (7, 8, 11, 12):
                cell.alignment = center
        row_num += 1

    ws.cell(row=row_num, column=1, value="TỔNG").font = header_font
    ws.merge_cells(start_row=row_num, start_column=1, end_row=row_num, end_column=12)
    for col_idx, val in [(13, int(total_amount)), (14, int(total_vat)), (15, int(total_all))]:
        cell = ws.cell(row=row_num, column=col_idx, value=val)
        cell.font = header_font
        cell.border = border
        cell.alignment = right_align
        cell.number_format = "#,##0"
    for col_idx in range(1, 17):
        ws.cell(row=row_num, column=col_idx).border = border

    col_widths = [5, 20, 15, 18, 14, 18, 10, 10, 12, 12, 10, 10, 14, 14, 14, 14]
    for i, w in enumerate(col_widths, 1):
        ws.column_dimensions[get_column_letter(i)].width = w

    from io import BytesIO

    output = BytesIO()
    wb.save(output)
    return output.getvalue()


def export_monthly_list_pdf(
    session: Session,
    tenant_id: uuid.UUID,
    year: int,
    month: int,
    company_id: uuid.UUID | None = None,
) -> bytes:
    """Render the monthly parking list as a PDF (US-20), optionally for one company.

    Same data and template columns as `export_monthly_list`, laid out bilingually for the
    customer. US-20 attaches this (per company) to the payment-notice email.
    """
    from deeco.modules.billing import notice_pdf

    def money(value: int) -> str:
        # Whole VND the Vietnamese way, dots between thousands: 250.000.
        return f"{value:,}".replace(",", ".")

    _, priced = _priced_monthly_vehicles(session, tenant_id, year, month, company_id)

    rows: list[list[str]] = []
    total_amount = 0
    total_vat = 0
    total_all = 0
    for idx, (v, basis, amt, vat_amt, line_total, rate_missing) in enumerate(priced, 1):
        total_amount += amt
        total_vat += vat_amt
        total_all += line_total
        rows.append(
            [
                str(idx),
                v.company_name,
                v.card_code or "",
                v.member_name,
                v.plate,
                v.brand_model or "",
                "✓" if v.vehicle_type == "car" else "",
                "✓" if v.vehicle_type == "scooter" else "",
                v.start_date.strftime("%d/%m/%Y"),
                v.end_date.strftime("%d/%m/%Y") if v.end_date else "",
                "✓" if basis == "full" else "",
                "✓" if basis == "half" else "",
                money(amt),
                money(vat_amt),
                money(line_total),
                "Chưa có giá" if rate_missing else "",
            ]
        )

    return notice_pdf.render_monthly_list_pdf(
        year=year,
        month=month,
        rows=rows,
        totals=(money(total_amount), money(total_vat), money(total_all)),
    )


# ---------------------------------------------------------------------------
# Invoice PDF helpers (US-20): BIZONE vehicle list + PAYMENT REQUEST invoice
# ---------------------------------------------------------------------------


def _build_invoice_lines(
    priced_rows: list[tuple],
    card_fees: list,
    year: int,
    month: int,
    office_lines: list | tuple = (),
    vat_percent: int = 10,
) -> tuple[list[tuple], dict]:
    """Group priced vehicle rows + card fees into invoice lines and totals.

    Groups rows by (vehicle_type, basis): one invoice line per group, then one
    line per card fee. Empty groups are omitted. Order: scooter full, scooter
    half, car full, car half, then card fees.

    `vat_percent` is the allocation-fee VAT rate as a whole integer (e.g. 10 for 10%);
    it comes from the tenant's billing settings. Card-fee VAT is taken from each
    card_fee record (Parking's own rate) and is not affected by this parameter.

    Returns (lines, totals) where each line is a tuple:
      (description, qty, unit_price, vat_pct, amount, vat_amount, total)
    and totals is a dict with keys {subtotal, discount, taxable, vat8, vat10,
    total, due} all as integers (VND).  vat8 is always 0 (parking allocation fees
    use the tenant-configured rate; vat10 collects that rate's amount).
    """
    last_day = monthrange(year, month)[1]
    full_period = f"từ ngày 01/{month:02d}/{year} đến ngày {last_day:02d}/{month:02d}/{year}"

    desc_map = {
        ("scooter", "full"): f"Phí gửi xe máy {full_period}",
        ("scooter", "half"): f"Phí gửi xe máy (nửa tháng) Tháng {month:02d}/{year}",
        ("car", "full"): f"Phí gửi ô tô {full_period}",
        ("car", "half"): f"Phí gửi ô tô (nửa tháng) Tháng {month:02d}/{year}",
    }
    order = [("scooter", "full"), ("scooter", "half"), ("car", "full"), ("car", "half")]

    # Group vehicles by (vehicle_type, basis): one line per group.
    # unit_price = per-vehicle basis-adjusted rate (same for all in the group).
    groups: dict[tuple[str, str], dict] = {}
    for v, basis, amount, vat_amount, total, rate_missing in priced_rows:
        if rate_missing:
            continue  # Rows with no rate are omitted (the notice itself is held).
        key = (v.vehicle_type, basis)
        g = groups.setdefault(key, {"qty": 0, "unit": amount, "amount": 0, "vat": 0, "total": 0})
        g["qty"] += 1
        g["amount"] += amount
        g["vat"] += vat_amount
        g["total"] += total

    lines: list[tuple] = []
    for key in order:
        if key not in groups:
            continue
        g = groups[key]
        # VAT % for parking allocation fees is the tenant-configured rate.
        lines.append(
            (desc_map[key], g["qty"], g["unit"], vat_percent, g["amount"], g["vat"], g["total"])
        )

    # Card fees: one separate line per replacement, verbatim from parking.
    for cf in card_fees:
        desc = f"Phí cấp lại thẻ xe (mất/hỏng): {cf.old_card_code} → {cf.new_card_code}"
        lines.append(
            (
                desc,
                1,
                int(cf.fee_amount),
                cf.vat_rate_percent,
                int(cf.fee_amount),
                int(cf.vat_amount),
                int(cf.total_amount),
            )
        )

    # DC-78: office rent and service charge, one line each, as stored on the notice.
    for line in office_lines:
        lines.append(
            (
                _vietnamese_part(line.description),
                1,
                int(line.amount),
                int(Decimal(line.vat_rate) * 100),
                int(line.amount),
                int(line.vat_amount),
                int(line.total),
            )
        )

    subtotal = sum(line[4] for line in lines)
    vat8 = 0  # Parking fees are 10 %; the 8 % row is kept per template but always 0.
    vat10 = sum(line[5] for line in lines)
    total_all = subtotal + vat8 + vat10
    totals = {
        "subtotal": subtotal,
        "discount": 0,
        "taxable": subtotal,
        "vat8": vat8,
        "vat10": vat10,
        "total": total_all,
        "due": total_all,
    }
    return lines, totals


def _build_invoice_lines_from_notice(
    notice_lines: list[NoticeLine],
    year: int,
    month: int,
) -> tuple[list[tuple], dict]:
    """Build invoice lines and totals from a notice's STORED lines (US-20 / DC-61).

    The invoice is the money document, so it must match exactly what the notice charges,
    including any manual edits (A2: changed amounts, a per-line VAT percent, added or deleted
    lines). It is therefore built from the saved notice lines, not recomputed from parking.

    Allocation lines are grouped by (vehicle_type, billing_unit) into the four standard rows;
    a manually added allocation line that fits none of them is shown on its own; card-fee
    lines are shown one each. The per-line VAT percent and every amount come from the stored
    lines; the 8%/10% total rows are split by each line's actual rate.

    Returns (lines, totals); each line is a tuple:
      (description, qty, unit_price, vat_pct, amount, vat_amount, total).
    """
    last_day = monthrange(year, month)[1]
    full_period = f"từ ngày 01/{month:02d}/{year} đến ngày {last_day:02d}/{month:02d}/{year}"
    desc_map = {
        ("scooter", "full_month"): f"Phí gửi xe máy {full_period}",
        ("scooter", "half_month"): f"Phí gửi xe máy (nửa tháng) Tháng {month:02d}/{year}",
        ("car", "full_month"): f"Phí gửi ô tô {full_period}",
        ("car", "half_month"): f"Phí gửi ô tô (nửa tháng) Tháng {month:02d}/{year}",
    }
    order = [
        ("scooter", "full_month"),
        ("scooter", "half_month"),
        ("car", "full_month"),
        ("car", "half_month"),
    ]

    def _pct(rate: Decimal) -> int:
        return int((rate * 100).to_integral_value(rounding=ROUND_HALF_UP))

    groups: dict[tuple[str, str], dict] = {}
    extra_allocation: list[tuple] = []  # allocation lines outside the four standard groups
    card_lines: list[tuple] = []
    office_lines: list[tuple] = []  # DC-78: office rent and service charge, one line each
    for line in notice_lines:
        pct = _pct(line.vat_rate)
        if line.line_type in OFFICE_LINE_TYPES:
            office_lines.append(
                (
                    _vietnamese_part(line.description),
                    1,
                    int(line.amount),
                    pct,
                    int(line.amount),
                    int(line.vat_amount),
                    int(line.total),
                )
            )
            continue
        if line.line_type == "card_fee":
            card_lines.append(
                (
                    line.description or "Phí cấp lại thẻ xe",
                    1,
                    int(line.amount),
                    pct,
                    int(line.amount),
                    int(line.vat_amount),
                    int(line.total),
                )
            )
            continue
        key = (line.vehicle_type, line.billing_unit)
        if key in desc_map:
            g = groups.setdefault(
                key,
                {"qty": 0, "unit": int(line.amount), "amount": 0, "vat": 0, "total": 0, "pct": pct},
            )
            g["qty"] += 1
            g["amount"] += int(line.amount)
            g["vat"] += int(line.vat_amount)
            g["total"] += int(line.total)
        else:
            extra_allocation.append(
                (
                    line.description or "Phí gửi xe",
                    1,
                    int(line.amount),
                    pct,
                    int(line.amount),
                    int(line.vat_amount),
                    int(line.total),
                )
            )

    lines: list[tuple] = []
    for key in order:
        if key not in groups:
            continue
        g = groups[key]
        lines.append(
            (desc_map[key], g["qty"], g["unit"], g["pct"], g["amount"], g["vat"], g["total"])
        )
    lines.extend(extra_allocation)
    lines.extend(card_lines)
    lines.extend(office_lines)

    subtotal = sum(line[4] for line in lines)
    total_vat = sum(line[5] for line in lines)
    # Split the two template rows by each line's actual rate: 8% in the 8% row, the rest
    # (10% allocation VAT and the card fees' 10%) in the 10% row, so they always sum to the
    # total VAT whatever rate the notice uses.
    vat8 = sum(line[5] for line in lines if line[3] == 8)
    vat10 = total_vat - vat8
    total_all = subtotal + total_vat
    totals = {
        "subtotal": subtotal,
        "discount": 0,
        "taxable": subtotal,
        "vat8": vat8,
        "vat10": vat10,
        "total": total_all,
        "due": total_all,
    }
    return lines, totals


def build_notice_vehicle_list_pdf(
    session: Session,
    tenant_id: uuid.UUID,
    year: int,
    month: int,
    company_id: uuid.UUID,
) -> bytes:
    """Build the BIZONE-style vehicle list PDF for one company (US-20).

    Gathers data via _priced_monthly_vehicles and directory.get_companies,
    formats each row for display, then delegates rendering to invoice_pdf.py.
    """
    import deeco.modules.directory.service as directory
    from deeco.modules.billing.invoice_pdf import VehicleListRow, render_parking_vehicle_list_pdf

    _, priced = _priced_monthly_vehicles(session, tenant_id, year, month, company_id)

    # Full-month rates for the "Đơn giá" (unit price) column — always the full rate even
    # for half-month vehicles, matching the BIZONE template.
    full_month_rates: dict[str, int] = {
        rc.vehicle_type: int(rc.amount)
        for rc in list_rate_cards(session, tenant_id)
        if rc.billing_unit == "full_month"
    }

    companies = directory.get_companies(session, tenant_id, {company_id})
    company = companies.get(company_id)
    company_name = company.name if company else ""

    def _fmt(v: int) -> str:
        """Whole VND, dotted the Vietnamese way: 2750000 → 2.750.000."""
        return f"{v:,}".replace(",", ".")

    rows: list[VehicleListRow] = []
    scooter_factor = 0.0
    car_factor = 0.0
    company_fee = 0

    for v, basis, amt, _vat_amt, _total, _rate_missing in priced:
        unit_rate = full_month_rates.get(v.vehicle_type, 0)
        rows.append(
            VehicleListRow(
                card_code=v.card_code or "",
                member_name=v.member_name,
                plate=v.plate,
                vehicle_type_vi="Ô tô" if v.vehicle_type == "car" else "Xe máy",
                brand_model=v.brand_model or "",
                start_date=v.start_date.strftime("%d/%m/%Y"),
                end_date=v.end_date.strftime("%d/%m/%Y") if v.end_date else "",
                card_status="Đang dùng",
                factor="1.0" if basis == "full" else "0.5",
                unit_rate=_fmt(unit_rate),
                amount=_fmt(amt),
                note="",
            )
        )
        if v.vehicle_type == "scooter":
            scooter_factor += 1.0 if basis == "full" else 0.5
        else:
            car_factor += 1.0 if basis == "full" else 0.5
        company_fee += amt

    return render_parking_vehicle_list_pdf(
        company_name=company_name,
        year=year,
        month=month,
        rows=rows,
        scooter_factor=scooter_factor,
        car_factor=car_factor,
        company_fee=company_fee,
    )


def build_notice_invoice_pdf(
    session: Session,
    tenant_id: uuid.UUID,
    notice_id: uuid.UUID,
) -> bytes:
    """Build the PAYMENT REQUEST invoice PDF for a notice (US-20).

    Uses the notice's period, company and notice_number to gather data.
    Invoice date = 1st of the month after the billing month.
    Due date = 10th of that same month.
    Issuer and bank details come from config defaults (billing_invoice_* settings).
    """
    import deeco.modules.directory.service as directory
    from deeco.core.config import Settings
    from deeco.modules.billing.invoice_pdf import (
        BankInfo,
        IssuerInfo,
        render_payment_request_pdf,
    )

    notice = _get_notice(session, tenant_id, notice_id)
    year = notice.period_year
    month = notice.period_month

    # Invoice Date = the date the PDF is built, which is the send date (or today for
    # a preview). Due Date = Invoice Date + 9 days (10-day inclusive window: sent on the
    # 1st → due on the 10th). Replaces the old "1st of next month / 10th" rule (DC-61).
    today = date.today()
    invoice_date = today.strftime("%d/%m/%Y")
    due_date = (today + timedelta(days=9)).strftime("%d/%m/%Y")

    # Buyer company from directory.
    buyer_name = ""
    buyer_address = ""
    buyer_tax = ""
    if notice.company_id is not None:
        companies = directory.get_companies(session, tenant_id, {notice.company_id})
        company = companies.get(notice.company_id)
        if company:
            buyer_name = company.name
            buyer_address = company.billing_address or ""
            buyer_tax = company.tax_code or ""

    # Build the invoice from the notice's STORED lines so it matches exactly what the notice
    # charges, including manual edits (A2: amounts, per-line VAT, added/deleted lines). It is
    # not recomputed from parking, which would ignore those edits.
    notice_lines = session.scalars(
        select(NoticeLine).where(
            NoticeLine.tenant_id == tenant_id, NoticeLine.notice_id == notice_id
        )
    ).all()
    lines, totals = _build_invoice_lines_from_notice(notice_lines, year, month)

    # Fixed issuer / bank from config — override via BILLING_INVOICE_* env vars if needed.
    s = Settings()
    issuer = IssuerInfo(
        name=s.billing_invoice_issuer_name,
        address=s.billing_invoice_issuer_address,
        city=s.billing_invoice_issuer_city,
        tax=s.billing_invoice_issuer_tax,
    )
    bank = BankInfo(
        payee_name=s.billing_invoice_payee_name,
        bank_name=s.billing_invoice_bank_name,
        bank_account=s.billing_invoice_bank_account,
        reg_footer=s.billing_invoice_reg_footer,
    )

    return render_payment_request_pdf(
        buyer_name=buyer_name,
        buyer_address=buyer_address,
        buyer_tax=buyer_tax,
        invoice_number=notice.notice_number or "",
        invoice_date=invoice_date,
        due_date=due_date,
        lines=lines,
        totals=totals,
        issuer=issuer,
        bank=bank,
    )


# ---------------------------------------------------------------------------
# Admin-ops helpers (DC-61 notice-admin-ops)
# ---------------------------------------------------------------------------


def _log_notice_send(
    session: Session,
    *,
    tenant_id: uuid.UUID,
    notice: Notice,
    to_addresses: list[str],
    actor: str,
    status: str,
    kind: str,
) -> NoticeSend:
    """Insert a row into billing_notice_sends for one send attempt."""
    row = NoticeSend(
        tenant_id=tenant_id,
        notice_id=notice.id,
        to_addresses=to_addresses,
        kind=kind,
        status=status,
        created_by=actor,
    )
    session.add(row)
    return row


# ---------------------------------------------------------------------------
# A2 — Edit notice lines
# ---------------------------------------------------------------------------


def update_notice_lines(
    session: Session,
    tenant_id: uuid.UUID,
    notice_id: uuid.UUID,
    data: EditNoticeLinesRequest,
    actor: str,
) -> NoticeDetail:
    """Add, update or delete lines on a draft or approved notice (A2).

    Refused for sent or superseded notices. Each kept line's VAT rate is the request's
    `vat_percent` (a whole number, e.g. 10) if given, otherwise billing_vat_percent; the VAT
    amount and total are computed from the line amount and that rate (rounded half-up).
    Sets input_snapshot["manual_adjusted"]=True and records an audit entry.
    """
    notice = _get_notice(session, tenant_id, notice_id)
    # Allow editing draft, proposed (B1 manual corrections), and approved notices.
    # Sent and superseded notices are immutable.
    if notice.status in ("sent", "superseded"):
        raise BusinessRuleError(
            f"Cannot edit lines on a {notice.status!r} notice; only draft, proposed or approved "
            "notices can be adjusted."
        )

    billing_vat = _billing_vat_rate(session, tenant_id)
    billing_vat_pct = int(billing_vat * 100)

    # Build a map of existing lines by id for updates / deletes.
    existing_lines: dict[uuid.UUID, NoticeLine] = {
        line.id: line
        for line in session.scalars(
            select(NoticeLine).where(
                NoticeLine.tenant_id == tenant_id, NoticeLine.notice_id == notice_id
            )
        )
    }

    added = updated = deleted = 0
    for item in data.lines:
        if item.id is not None and item.id not in existing_lines:
            raise NotFoundError(f"Line {item.id} not found on notice {notice_id}.")

        if item.delete:
            if item.id is None:
                raise BusinessRuleError("Specify `id` to delete an existing line.")
            session.delete(existing_lines[item.id])
            deleted += 1
            continue

        # VAT rate as a whole percent (e.g. 10); default is the configured billing VAT.
        pct = item.vat_percent if item.vat_percent is not None else billing_vat_pct
        rate = Decimal(pct) / 100
        raw_vat = int((Decimal(item.amount) * rate).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
        total = item.amount + raw_vat

        if item.id is not None:
            # Update an existing line.
            line = existing_lines[item.id]
            line.line_type = item.line_type
            line.vehicle_type = item.vehicle_type
            line.billing_unit = item.billing_unit
            line.description = item.description
            line.amount = item.amount
            line.vat_rate = rate
            line.vat_amount = raw_vat
            line.total = total
            updated += 1
        else:
            # Add a new line.
            session.add(
                NoticeLine(
                    tenant_id=tenant_id,
                    notice_id=notice_id,
                    line_type=item.line_type,
                    vehicle_type=item.vehicle_type,
                    billing_unit=item.billing_unit,
                    description=item.description,
                    amount=item.amount,
                    vat_rate=rate,
                    vat_amount=raw_vat,
                    total=total,
                    created_by=actor,
                )
            )
            added += 1

    # Mark the notice as manually adjusted so re-generation skips it and callers can tell.
    snapshot = dict(notice.input_snapshot or {})
    snapshot["manual_adjusted"] = True
    notice.input_snapshot = snapshot
    session.flush()

    audit.record(
        tenant_id=tenant_id,
        actor=actor,
        action="update_notice_lines",
        entity="notice",
        entity_id=notice_id,
        changes={"added": added, "updated": updated, "deleted": deleted},
    )
    return get_notice(session, tenant_id, notice_id)


# ---------------------------------------------------------------------------
# B1 — Manual correction of a sent notice
# ---------------------------------------------------------------------------


def create_manual_correction(
    session: Session,
    tenant_id: uuid.UUID,
    notice_id: uuid.UUID,
    actor: str,
) -> NoticeDetail:
    """Create an editable draft correction of a sent notice (B1).

    The original notice must have status 'sent'. The correction starts as 'proposed' (so the
    period unique index lets it coexist with the sent original) and can be hand-edited via
    update_notice_lines (A2) before accounting approves it via approve_correction. If an open
    correction already exists, return its detail instead of creating a second one.

    The correction is a full copy of the original's lines. Staff edit it, accounting approves
    it, and sending the approved correction supersedes the original (same approve_correction
    flow as US-14).
    """
    old = session.scalar(
        select(Notice)
        .where(Notice.tenant_id == tenant_id, Notice.id == notice_id)
        .with_for_update()
    )
    if old is None:
        raise NotFoundError("Notice not found.")
    if old.status != "sent":
        raise BusinessRuleError(
            f"Only a sent notice can have a correction created this way; "
            f"this one is {old.status!r}."
        )

    # Return the open correction if one already exists (idempotent second click).
    open_correction = session.scalar(
        select(Notice).where(
            Notice.tenant_id == tenant_id,
            Notice.corrects_notice_id == notice_id,
            Notice.status.not_in(("superseded",)),
        )
    )
    if open_correction is not None:
        return get_notice(session, tenant_id, open_correction.id)

    # Number a manual correction the same way as recheck-based ones: BEE-YYYY-MM-NNN-C1.
    corrections_so_far = session.scalar(
        select(func.count()).where(
            Notice.tenant_id == tenant_id, Notice.corrects_notice_id == notice_id
        )
    )
    correction = Notice(
        tenant_id=tenant_id,
        company_id=old.company_id,
        period_year=old.period_year,
        period_month=old.period_month,
        notice_number=f"{old.notice_number}-C{corrections_so_far + 1}",
        # B1 manual corrections use 'proposed' (like recheck-based corrections) so the
        # partial unique index allows the correction to coexist with the original 'sent'
        # notice. The proposed status is excluded from the period uniqueness constraint.
        status="proposed",
        email_to=old.email_to,
        corrects_notice_id=old.id,
        input_snapshot=dict(old.input_snapshot or {}),
        proposed_by=actor,
        proposed_at=datetime.now(UTC),
        created_by=actor,
    )
    session.add(correction)
    session.flush()

    # Copy every line of the original into the correction.
    old_lines = session.scalars(
        select(NoticeLine).where(NoticeLine.tenant_id == tenant_id, NoticeLine.notice_id == old.id)
    ).all()
    for line in old_lines:
        session.add(
            NoticeLine(
                tenant_id=tenant_id,
                notice_id=correction.id,
                line_type=line.line_type,
                vehicle_type=line.vehicle_type,
                billing_unit=line.billing_unit,
                description=line.description,
                amount=line.amount,
                vat_rate=line.vat_rate,
                vat_amount=line.vat_amount,
                total=line.total,
                created_by=actor,
            )
        )
    session.flush()

    audit.record(
        tenant_id=tenant_id,
        actor=actor,
        action="create_manual_correction",
        entity="notice",
        entity_id=correction.id,
        changes={"corrects_notice_id": str(old.id)},
    )
    return get_notice(session, tenant_id, correction.id)


# ---------------------------------------------------------------------------
# Sync a whole month's notices to current parking data (DC-61)
# ---------------------------------------------------------------------------


def sync_month_from_parking(
    session: Session,
    tenant_id: uuid.UUID,
    year: int,
    month: int,
    actor: str,
) -> SyncFromParkingResult:
    """Re-sync a whole month's notices to today's parking data (DC-61).

    Workflow overview:
      1. Drafts and newly-active companies are rebuilt from parking by generate_notices
         (which skips approved/sent/corrected notices and A2-hand-edited drafts).
      2. Each sent or approved notice is recomputed from today's parking: if the result
         differs from what was sent, a 'proposed' correction is filled from parking for
         staff to review and accounting to approve (US-14); a notice that still matches is
         left untouched. An already-open correction is re-filled instead of adding another,
         so running the sync twice does not pile up corrections.

    A sent/approved notice is never changed in place: a sent notice is already with the
    customer, so the change has to go through the correction flow. This runs in the caller's
    transaction (flush only; the router commits once).
    """
    import deeco.modules.parking.service as parking

    billing_month = date(year, month, 1)
    last_day = date(year, month, monthrange(year, month)[1])

    # Step 1: drafts and new companies. generate_notices already rebuilds them from parking.
    drafts = generate_notices(session, tenant_id, year, month, actor)
    drafts_synced = len(drafts)

    # Step 2: sent/approved notices -> corrections where parking no longer matches.
    rates: dict[tuple[str, str], Decimal] = {
        (rc.vehicle_type, rc.billing_unit): rc.amount
        for rc in session.scalars(select(RateCard).where(RateCard.tenant_id == tenant_id)).all()
    }
    snapshot_rates = {f"{vt}_{bu}": str(amt) for (vt, bu), amt in rates.items()}
    billing_vat = _billing_vat_rate(session, tenant_id)

    vehicles = parking.list_vehicles(
        session,
        tenant_id,
        on_date=billing_month,
        to_date=last_day,
        limit=10_000,
        with_period_plates=True,
    )
    card_fees = parking.list_card_fee_lines(session, tenant_id, billing_month)
    vehicles_by_company: dict[uuid.UUID, list] = defaultdict(list)
    for v in vehicles:
        vehicles_by_company[v.company_id].append(v)
    fees_by_company: dict[uuid.UUID, list] = defaultdict(list)
    for cf in card_fees:
        fees_by_company[cf.company_id].append(cf)

    locked = session.scalars(
        select(Notice).where(
            Notice.tenant_id == tenant_id,
            Notice.period_year == year,
            Notice.period_month == month,
            Notice.status.in_(("sent", "approved")),
        )
    ).all()

    corrections_created = 0
    corrections_updated = 0
    unchanged = 0
    for notice in locked:
        # What the sent/approved notice currently charges, to tell whether parking changed.
        original_keys = _line_keys(
            session.scalars(
                select(NoticeLine).where(
                    NoticeLine.tenant_id == tenant_id, NoticeLine.notice_id == notice.id
                )
            ).all()
        )

        # Reuse an open correction so a repeat sync does not create a second one.
        correction = session.scalar(
            select(Notice).where(
                Notice.tenant_id == tenant_id,
                Notice.corrects_notice_id == notice.id,
                Notice.status.not_in(("superseded",)),
            )
        )
        newly_created = correction is None
        if correction is None:
            corrections_so_far = session.scalar(
                select(func.count()).where(
                    Notice.tenant_id == tenant_id, Notice.corrects_notice_id == notice.id
                )
            )
            correction = Notice(
                tenant_id=tenant_id,
                company_id=notice.company_id,
                period_year=notice.period_year,
                period_month=notice.period_month,
                notice_number=f"{notice.notice_number}-C{corrections_so_far + 1}",
                # 'proposed' so the period unique index lets it coexist with the original.
                status="proposed",
                email_to=notice.email_to,
                corrects_notice_id=notice.id,
                input_snapshot={"rates": snapshot_rates},
                proposed_by=actor,
                proposed_at=datetime.now(UTC),
                created_by=actor,
            )
            session.add(correction)
            session.flush()

        # Fill (or refill) the correction's lines from today's parking.
        for line in session.scalars(
            select(NoticeLine).where(
                NoticeLine.tenant_id == tenant_id, NoticeLine.notice_id == correction.id
            )
        ).all():
            session.delete(line)
        session.flush()
        missing = _add_lines(
            session,
            tenant_id,
            correction,
            billing_month,
            rates,
            vehicles_by_company.get(notice.company_id, []),
            fees_by_company.get(notice.company_id, []),
            billing_vat=billing_vat,
        )
        correction.input_snapshot = {"rates": snapshot_rates, "missing_rates": missing}
        session.flush()

        new_keys = _line_keys(
            session.scalars(
                select(NoticeLine).where(
                    NoticeLine.tenant_id == tenant_id, NoticeLine.notice_id == correction.id
                )
            ).all()
        )

        if newly_created and new_keys == original_keys:
            # Parking still matches the sent/approved notice: no correction is needed, so
            # drop the one we just built (never touch a correction that already existed).
            for line in session.scalars(
                select(NoticeLine).where(
                    NoticeLine.tenant_id == tenant_id, NoticeLine.notice_id == correction.id
                )
            ).all():
                session.delete(line)
            session.delete(correction)
            session.flush()
            unchanged += 1
            continue

        action = "created" if newly_created else "updated"
        if newly_created:
            corrections_created += 1
        else:
            corrections_updated += 1
        audit.record(
            tenant_id=tenant_id,
            actor=actor,
            action="sync_notice_from_parking",
            entity="notice",
            entity_id=correction.id,
            changes={"corrects_notice_id": str(notice.id), action: True},
        )

    session.flush()
    return SyncFromParkingResult(
        period_year=year,
        period_month=month,
        drafts_synced=drafts_synced,
        corrections_created=corrections_created,
        corrections_updated=corrections_updated,
        unchanged=unchanged,
    )


def notices_out_of_sync(
    session: Session,
    tenant_id: uuid.UUID,
    year: int,
    month: int,
) -> list[uuid.UUID]:
    """Read-only: ids of sent/approved notices whose stored lines no longer match a fresh
    recompute from current data — parking allocations, rate cards AND the billing VAT.

    Writes nothing: it builds the expected lines in memory (transient, never added to the
    session) and compares their keys to the stored lines. The notices list uses this to flag
    "out of sync" rows, so staff see when to Sync from parking without having to guess. Drafts
    are excluded: they are rebuilt from current data on every load, so they are never stale.
    """
    import deeco.modules.parking.service as parking

    billing_month = date(year, month, 1)
    last_day = date(year, month, monthrange(year, month)[1])

    rates: dict[tuple[str, str], Decimal] = {
        (rc.vehicle_type, rc.billing_unit): rc.amount
        for rc in session.scalars(select(RateCard).where(RateCard.tenant_id == tenant_id)).all()
    }
    billing_vat = _billing_vat_rate(session, tenant_id)
    vehicles = parking.list_vehicles(
        session,
        tenant_id,
        on_date=billing_month,
        to_date=last_day,
        limit=10_000,
        with_period_plates=True,
    )
    card_fees = parking.list_card_fee_lines(session, tenant_id, billing_month)
    vehicles_by_company: dict[uuid.UUID, list] = defaultdict(list)
    for v in vehicles:
        vehicles_by_company[v.company_id].append(v)
    fees_by_company: dict[uuid.UUID, list] = defaultdict(list)
    for cf in card_fees:
        fees_by_company[cf.company_id].append(cf)

    locked = session.scalars(
        select(Notice).where(
            Notice.tenant_id == tenant_id,
            Notice.period_year == year,
            Notice.period_month == month,
            Notice.status.in_(("sent", "approved")),
        )
    ).all()

    out: list[uuid.UUID] = []
    for notice in locked:
        stored = _line_keys(
            session.scalars(
                select(NoticeLine).where(
                    NoticeLine.tenant_id == tenant_id, NoticeLine.notice_id == notice.id
                )
            ).all()
        )
        fresh_rows, _missing = _computed_line_rows(
            tenant_id,
            notice.id,
            billing_month,
            rates,
            vehicles_by_company.get(notice.company_id, []),
            fees_by_company.get(notice.company_id, []),
            billing_vat=billing_vat,
            notice_number=notice.notice_number,
        )
        if _line_keys(fresh_rows) != stored:
            out.append(notice.id)
    return out


# ---------------------------------------------------------------------------
# C1 — Paid / unpaid
# ---------------------------------------------------------------------------


def mark_paid(
    session: Session,
    tenant_id: uuid.UUID,
    notice_id: uuid.UUID,
    paid_on: date,
    actor: str,
) -> NoticeRead:
    """Record the date a notice was paid (C1). The notice must be sent."""
    notice = _get_notice(session, tenant_id, notice_id)
    if notice.status != "sent":
        raise BusinessRuleError(
            f"Only a sent notice can be marked paid; this one is {notice.status!r}."
        )
    notice.paid_at = paid_on
    session.flush()
    audit.record(
        tenant_id=tenant_id,
        actor=actor,
        action="mark_notice_paid",
        entity="notice",
        entity_id=notice_id,
        changes={"paid_at": str(paid_on)},
    )
    (read,) = _reads(session, tenant_id, [notice])
    return read


def mark_unpaid(
    session: Session,
    tenant_id: uuid.UUID,
    notice_id: uuid.UUID,
    actor: str,
) -> NoticeRead:
    """Clear the payment date on a notice (C1)."""
    notice = _get_notice(session, tenant_id, notice_id)
    if notice.paid_at is None:
        raise BusinessRuleError("This notice is not marked as paid.")
    notice.paid_at = None
    session.flush()
    audit.record(
        tenant_id=tenant_id,
        actor=actor,
        action="mark_notice_unpaid",
        entity="notice",
        entity_id=notice_id,
        changes={},
    )
    (read,) = _reads(session, tenant_id, [notice])
    return read


# ---------------------------------------------------------------------------
# Resend
# ---------------------------------------------------------------------------


def resend_notice(
    session: Session,
    tenant_id: uuid.UUID,
    notice_id: uuid.UUID,
    to_override: list[str] | None,
    account,
    adapter,
    actor: str,
) -> NoticeRead:
    """Resend a sent notice to its recipients (or to a custom `to_override` list).

    Allowed only when status == 'sent', and at most RESEND_LIMIT times per notice.
    Uses a unique idempotency key `notice:{id}:resend:{n}` so each resend is tracked
    separately. The stored email_to is never overwritten.
    """
    from deeco.modules.channels import outbound
    from deeco.modules.channels.schemas import EmailAttachment

    notice = _get_notice(session, tenant_id, notice_id)
    if notice.status != "sent":
        raise BusinessRuleError(f"Only a sent notice can be resent; this one is {notice.status!r}.")

    # Count previous resends (kind='resend') to enforce the limit.
    resend_count = (
        session.scalar(
            select(func.count()).where(
                NoticeSend.tenant_id == tenant_id,
                NoticeSend.notice_id == notice_id,
                NoticeSend.kind == "resend",
            )
        )
        or 0
    )
    if resend_count >= RESEND_LIMIT:
        raise BusinessRuleError(
            f"This notice has already been resent {resend_count} times (limit is {RESEND_LIMIT})."
        )

    # Decide recipients: override if given, else stored email_to.
    if to_override:
        recipients = [a.strip() for a in to_override if a.strip()]
    elif notice.email_to:
        recipients = [a.strip() for a in notice.email_to.split(",") if a.strip()]
    else:
        raise BusinessRuleError(
            "No email address on this notice; provide `to` in the request body."
        )

    detail = get_notice(session, tenant_id, notice_id)
    replaces = (
        get_notice(session, tenant_id, notice.corrects_notice_id)
        if notice.corrects_notice_id
        else None
    )
    subject, body = _build_notice_email(detail, replaces=replaces)

    attachments: list[EmailAttachment] = []
    if notice.company_id is not None:
        import re

        safe_company = re.sub(r'[\\/:*?"<>|]', "", detail.company_name or "").strip()
        mm = notice.period_month
        yyyy = notice.period_year

        vehicle_list_pdf = build_notice_vehicle_list_pdf(
            session, tenant_id, notice.period_year, notice.period_month, notice.company_id
        )
        attachments.append(
            EmailAttachment(
                filename=f"{safe_company} - DS Gửi xe Tháng {mm:02d} Năm {yyyy}.pdf",
                content=vehicle_list_pdf,
                content_type="application/pdf",
            )
        )
        invoice_pdf = build_notice_invoice_pdf(session, tenant_id, notice_id)
        attachments.append(
            EmailAttachment(
                filename=f"INV_{safe_company}_invoice_primary.pdf",
                content=invoice_pdf,
                content_type="application/pdf",
            )
        )

    n = resend_count + 1
    idempotency_key = f"notice:{notice_id}:resend:{n}"

    result = outbound.send_new(
        session,
        account,
        adapter,
        to=recipients,
        subject=subject,
        body=body,
        idempotency_key=idempotency_key,
        actor=actor,
        attachments=attachments,
    )

    send_status = "sent" if result.status == "sent" else "failed"
    _log_notice_send(
        session,
        tenant_id=tenant_id,
        notice=notice,
        to_addresses=recipients,
        actor=actor,
        status=send_status,
        kind="resend",
    )

    audit.record(
        tenant_id=tenant_id,
        actor=actor,
        action="resend_notice",
        entity="notice",
        entity_id=notice_id,
        changes={"resend_n": n, "status": send_status},
    )

    if send_status == "failed":
        raise BusinessRuleError(f"Resend {n} failed: {result.status}")

    (read,) = _reads(session, tenant_id, [notice])
    return read


def list_notice_sends(
    session: Session,
    tenant_id: uuid.UUID,
    notice_id: uuid.UUID,
) -> list[NoticeSendRecord]:
    """Return the full send history of a notice (original + resends), oldest first."""
    # Ensure the notice exists and belongs to this tenant.
    _get_notice(session, tenant_id, notice_id)
    rows = session.scalars(
        select(NoticeSend)
        .where(NoticeSend.tenant_id == tenant_id, NoticeSend.notice_id == notice_id)
        .order_by(NoticeSend.created_at)
    ).all()
    return [
        NoticeSendRecord(
            to=row.to_addresses,
            sent_at=row.created_at,
            actor=row.created_by,
            status=row.status,
            kind=row.kind,
        )
        for row in rows
    ]
