"""Billing service: calculation helpers and notice management for US-20."""

import logging
import re
import uuid
from calendar import monthrange
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, timezone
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
    SyncPreview,
    SyncPreviewChange,
    SyncPreviewNotice,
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


# Vietnam has no daylight saving: a fixed UTC+7 needs no time zone database.
VN_TZ = timezone(timedelta(hours=7), "Asia/Ho_Chi_Minh")
# Days from the invoice date to the due date (10-day inclusive window: 1st -> 10th).
DUE_DAYS = 9


def vn_date(moment: datetime) -> date:
    """The Vietnam calendar date of a moment (stored moments are UTC)."""
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(VN_TZ).date()


def vn_today() -> date:
    return datetime.now(VN_TZ).date()


def _issue_dates(notice: Notice) -> tuple[date | None, date | None]:
    """Invoice date and due date. Fixed when the notice is first sent (`issued_on`, `due_on`,
    migration 0044); before that, None."""
    if notice.issued_on is not None:
        return notice.issued_on, notice.due_on or notice.issued_on + timedelta(days=DUE_DAYS)
    if notice.sent_at is not None:  # sent before migration 0044 and not backfilled
        issued = vn_date(notice.sent_at)
        return issued, issued + timedelta(days=DUE_DAYS)
    return None, None


def _lock_numbering(session: Session, tenant_id: uuid.UUID, key: str) -> None:
    """Hold a transaction-scoped lock on one numbering sequence (PostgreSQL), so two
    "Make notices" or corrections at once cannot take the same number. The unique index on
    (tenant_id, notice_number) is the backstop."""
    if session.get_bind().dialect.name == "postgresql":
        session.execute(select(func.pg_advisory_xact_lock(func.hashtext(f"{tenant_id}:{key}"))))


def _next_notice_number(session: Session, tenant_id: uuid.UUID, year: int, month: int) -> str:
    """Return the next notice number for this tenant / year / month: BEE-2026-11-008.

    One more than the highest regular number of the period. Corrections (BEE-2026-11-001-C1)
    do not count, so they no longer push the next regular number up and leave gaps; a number
    is never taken twice (lock and unique index).
    """
    prefix = f"BEE-{year}-{month:02d}-"
    _lock_numbering(session, tenant_id, prefix)
    numbers = session.scalars(
        select(Notice.notice_number).where(
            Notice.tenant_id == tenant_id,
            Notice.period_year == year,
            Notice.period_month == month,
            Notice.notice_number.like(f"{prefix}%"),
        )
    ).all()
    seqs = [int(n[len(prefix) :]) for n in numbers if n and n[len(prefix) :].isdigit()]
    return f"{prefix}{max(seqs, default=0) + 1:03d}"


def _correction_number(session: Session, tenant_id: uuid.UUID, notice: Notice) -> str:
    """Number of a new correction of `notice`: the root number with the next -Cn
    (BEE-2026-11-001-C2 when C1 exists), also for a correction of a correction, which used
    to come out as BEE-2026-11-001-C1-C1."""
    root = re.sub(r"(-C\d+)+$", "", notice.notice_number or "")
    _lock_numbering(session, tenant_id, root)
    numbers = session.scalars(
        select(Notice.notice_number).where(
            Notice.tenant_id == tenant_id, Notice.notice_number.like(f"{root}-C%")
        )
    ).all()
    pattern = re.compile(re.escape(root) + r"-C(\d+)")
    seqs = [int(m.group(1)) for n in numbers if n and (m := pattern.fullmatch(n))]
    return f"{root}-C{max(seqs, default=0) + 1}"


def _notice_to_read(notice: Notice) -> NoticeRead:
    # Invoice date and due date, fixed at the first send (Vietnam date); due 9 days later so
    # the 10-day window is inclusive (sent on the 1st → due on the 10th).
    issue_date, due_date = _issue_dates(notice)
    overdue = (
        notice.status == "sent"
        and notice.paid_at is None
        and due_date is not None
        and vn_today() > due_date
    )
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
        overdue=overdue,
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
    """Link corrections and the notices they replace (US-14, DC-61 review 4.3 and 4.4).

    A superseded notice gets "Replaced by ..." and whether that correction has been sent
    (accounting's approval supersedes the old notice, but the customer holds the old one
    until the correction goes out). A correction gets the replaced notice's number, total
    and paid date, so staff see the difference and that the old amount was already paid.
    """
    ids = [r.id for r in reads if r.status == "superseded"]
    replacements = (
        {
            old_id: (new_id, number, status)
            for new_id, number, old_id, status in session.execute(
                select(
                    Notice.id, Notice.notice_number, Notice.corrects_notice_id, Notice.status
                ).where(
                    Notice.tenant_id == tenant_id,
                    Notice.corrects_notice_id.in_(ids),
                    Notice.status.not_in(("proposed", "superseded")),
                )
            )
        }
        if ids
        else {}
    )
    old_ids = {r.corrects_notice_id for r in reads if r.corrects_notice_id}
    originals = {}
    if old_ids:
        totals = dict(
            session.execute(
                select(NoticeLine.notice_id, func.sum(NoticeLine.total))
                .where(NoticeLine.tenant_id == tenant_id, NoticeLine.notice_id.in_(old_ids))
                .group_by(NoticeLine.notice_id)
            ).all()
        )
        originals = {
            n.id: (n.notice_number, Decimal(totals.get(n.id) or 0), n.paid_at)
            for n in session.scalars(
                select(Notice).where(Notice.tenant_id == tenant_id, Notice.id.in_(old_ids))
            )
        }
    out = []
    for r in reads:
        update: dict = {}
        if r.id in replacements:
            new_id, number, status = replacements[r.id]
            update |= {
                "replaced_by_notice_id": new_id,
                "replaced_by_notice_number": number,
                "replacement_sent": status == "sent",
            }
        if r.corrects_notice_id in originals:
            number, total, paid_at = originals[r.corrects_notice_id]
            update |= {
                "replaces_notice_number": number,
                "replaces_total": total,
                "replaces_paid_at": paid_at,
            }
        out.append(r.model_copy(update=update) if update else r)
    return out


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
        source_id=line.source_id,
        details=line.details,
    )


def _ordered_lines(session: Session, tenant_id: uuid.UUID, notice_id: uuid.UUID) -> list:
    """A notice's lines in the order they were made (`position`; lines of one notice share
    one created_at, so ordering by it alone was random)."""
    return list(
        session.scalars(
            select(NoticeLine)
            .where(NoticeLine.tenant_id == tenant_id, NoticeLine.notice_id == notice_id)
            .order_by(
                NoticeLine.position.is_(None),
                NoticeLine.position,
                NoticeLine.created_at,
                NoticeLine.description,
                NoticeLine.id,
            )
        ).all()
    )


def _next_position(session: Session, tenant_id: uuid.UUID, notice_id: uuid.UUID) -> int:
    session.flush()
    top = session.scalar(
        select(func.max(NoticeLine.position)).where(
            NoticeLine.tenant_id == tenant_id, NoticeLine.notice_id == notice_id
        )
    )
    return (top or 0) + 1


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
    *,
    keep_hand_edits: bool = False,
) -> list[NoticeRead]:
    """Generate draft payment notices for all companies with activity in year/month.

    One notice per company and period: a company whose notice is approved, sent or
    corrected is skipped. A draft's lines are made again from today's allocations, card
    fees and rates (same notice and number), so fixing the source data or setting a missing
    rate and generating again corrects or completes it; a draft is returned only when its
    lines or snapshot changed. Staff may edit a draft's lines by hand (decision 13, amended).
    A line whose rate card is missing is not made; the notice records the rate in
    `input_snapshot["missing_rates"]` and is held (approve refuses it).
    A space held for part of one month only (start and end both in the period) is billed
    like any other: half a month when it starts on or after the 15th or ends on or before
    the 15th (`fee_basis`), so a stay of a few days is usually half a month. Its line says
    so ("đăng ký trong tháng") so staff can check it before approving (DC-61 review 6.3).
    Lines a hand edit added or changed (`manual_adjusted`) are kept: such a draft is not
    made again (decision 13, as amended 10 Dec 2026). Sync passes `keep_hand_edits`: a
    hand-edited draft is then made again around staff's edits (`_plan_around_hand_edits`,
    BeBee, 13 Dec 2026).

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
    month_data: _MonthData | None = None  # loaded once, for a hand-edited draft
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
                # Exception: a manually-adjusted draft is not regenerated (A2 edits are kept),
                # except by Sync, which makes it again around staff's edits.
                if (existing.input_snapshot or {}).get("manual_adjusted"):
                    if keep_hand_edits:
                        old_lines = _ordered_lines(session, tenant_id, existing.id)
                        before = (
                            _line_keys(old_lines),
                            (existing.input_snapshot or {}).get("missing_rates"),
                        )
                        if month_data is None:
                            month_data = _month_data(session, tenant_id, year, month)
                        plan, missing = _target_lines(tenant_id, existing, old_lines, month_data)
                        kept = {id(line) for kind, line in plan if kind != "new"}
                        for line in old_lines:
                            if id(line) not in kept:
                                session.delete(line)
                        session.flush()
                        for position, (kind, line) in enumerate(plan):
                            line.position = position
                            if kind == "new":
                                session.add(line)
                        _, office = _office_line_rows(
                            tenant_id, existing.id, rent_by_company.get(company_id, [])
                        )
                        existing.input_snapshot = {
                            **(existing.input_snapshot or {}),
                            "rates": snapshot_rates,
                            "missing_rates": missing,
                            "office": office,
                        }
                        session.flush()
                        if (
                            _line_keys(_ordered_lines(session, tenant_id, existing.id)),
                            missing,
                        ) != before:
                            created.append(existing)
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
        first, last = (
            billing_month,
            billing_month.replace(day=monthrange(billing_month.year, billing_month.month)[1]),
        )
        same_month = first <= v.start_date and v.end_date is not None and v.end_date <= last
        if same_month:
            desc += " · đăng ký trong tháng / registered within the month"
        full_rate = rates.get((v.vehicle_type, "full_month"))
        details = {
            "plates": plates,
            "plate": v.plate,
            "member_name": v.member_name,
            "brand_model": getattr(v, "brand_model", None),
            "card_code": getattr(v, "card_code", None),
            "card_status": getattr(v, "card_status", None),
            "space_number": getattr(v, "space_number", None),
            "start_date": v.start_date.isoformat(),
            "end_date": v.end_date.isoformat() if v.end_date else None,
            "unit_rate": int(full_rate) if full_rate is not None else None,
            "allocation_id": str(v.allocation_id) if getattr(v, "allocation_id", None) else None,
            "same_month": same_month,
        }
        rows.append(
            NoticeLine(
                tenant_id=tenant_id,
                notice_id=notice_id,
                line_type="allocation",
                vehicle_type=v.vehicle_type,
                billing_unit=billing_unit,
                description=desc,
                details=details,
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
        rows.append(
            NoticeLine(
                tenant_id=tenant_id,
                notice_id=notice_id,
                line_type="card_fee",
                description=card_fee_description(
                    getattr(cf, "reason", None), cf.old_card_code, cf.new_card_code
                ),
                source_id=getattr(cf, "replacement_id", None),
                details={
                    "old_card_code": cf.old_card_code,
                    "new_card_code": cf.new_card_code,
                    "reason": getattr(cf, "reason", None),
                    "replaced_on": cf.replaced_on.isoformat()
                    if getattr(cf, "replaced_on", None)
                    else None,
                },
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
    position = _next_position(session, tenant_id, notice.id)
    for i, row in enumerate(rows):
        row.position = position + i
        session.add(row)
    return missing


def card_fee_description(reason: str | None, old_code: str, new_code: str) -> str:
    """A card fee line, English then Vietnamese (customers read the Vietnamese half on the
    invoice): "Lost card: 0001 → 0101 / Phí cấp lại thẻ xe (mất thẻ): 0001 → 0101"."""
    en, vi = {
        "lost": ("Lost card", "mất thẻ"),
        "damaged": ("Damaged card", "thẻ hỏng"),
    }.get(reason or "", ("Lost/damaged card", "mất/hỏng thẻ"))
    return f"{en}: {old_code} → {new_code} / Phí cấp lại thẻ xe ({vi}): {old_code} → {new_code}"


# DC-78: office rent and service charge carry 10% VAT. Not the tenant's configured parking VAT
# (`_billing_vat_rate`): that setting is for parking fees.
_OFFICE_VAT_RATE = Decimal("0.10")


def _add_office_lines(
    session: Session, tenant_id: uuid.UUID, notice: Notice, rent_lines: list
) -> dict[str, dict]:
    """Add a notice's office lines (`_office_line_rows`); return their snapshot."""
    rows, snapshot = _office_line_rows(tenant_id, notice.id, rent_lines)
    position = _next_position(session, tenant_id, notice.id)
    for i, row in enumerate(rows):
        row.position = position + i
        session.add(row)
    return snapshot


def _office_line_rows(
    tenant_id: uuid.UUID, notice_id: uuid.UUID, rent_lines: list
) -> tuple[list[NoticeLine], dict[str, dict]]:
    """DC-78: one rent line per room lease, and a service charge line where the lease has
    one, each with 10% VAT. Amounts come from Office spaces (`rules.prorate`, by day). Returns
    each line's inputs for the snapshot, keyed "<lease id>:<line type>", so the recheck can
    work the amount out again."""
    rows: list[NoticeLine] = []
    snapshot: dict[str, dict] = {}
    for rent in rent_lines:
        charges = [("office_rent", rent.monthly_fee, rent.rent)]
        if rent.service is not None:
            charges.append(("office_service", rent.service_fee, rent.service))
        for line_type, fee, base in charges:
            amt, vat_amt, total = calculate_line(Decimal(base), _OFFICE_VAT_RATE)
            rows.append(
                NoticeLine(
                    tenant_id=tenant_id,
                    notice_id=notice_id,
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
    return rows, snapshot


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
    """The Vietnamese half of a bilingual line, for the Vietnamese PDF invoice. A card fee
    line made before the bilingual text ("Lost/damaged card: A → B") is put in Vietnamese."""
    text = description or ""
    if " / " in text:
        return text.split(" / ", 1)[1]
    if text.startswith("Lost/damaged card: "):
        return "Phí cấp lại thẻ xe (mất/hỏng thẻ): " + text.removeprefix("Lost/damaged card: ")
    return text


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
    lines_rows = _ordered_lines(session, tenant_id, notice_id)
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


def _pending_correction(session: Session, tenant_id: uuid.UUID, notice: Notice) -> Notice | None:
    """A correction of this notice that is not approved yet (proposed, or a draft made by
    hand), if any."""
    return session.scalar(
        select(Notice).where(
            Notice.tenant_id == tenant_id,
            Notice.corrects_notice_id == notice.id,
            Notice.status.in_(("proposed", "draft")),
        )
    )


def _refuse_with_open_correction(session: Session, tenant_id: uuid.UUID, notice: Notice) -> None:
    """A notice with a correction waiting for approval is not sent or resent: the customer
    would get what staff already know is to be replaced (BeBee, 13 Dec 2026)."""
    correction = _pending_correction(session, tenant_id, notice)
    if correction is not None:
        raise BusinessRuleError(
            f"{correction.notice_number} corrects this notice and is waiting for approval. "
            "Check and approve it first."
        )


def _refuse_missing_rates(notice: Notice) -> None:
    """A notice whose lines were made without a rate card is held: approving or sending it
    would bill the customer short (US-20; corrections made by Sync too)."""
    missing = (notice.input_snapshot or {}).get("missing_rates") or []
    if missing:
        raise BusinessRuleError(
            f"{notice.notice_number} is held: set the rate for {', '.join(missing)} and sync again."
        )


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

    notice = _get_notice(session, tenant_id, notice_id)
    if notice.status == "proposed":
        # US-14: a corrected amount reaches the customer only after accounting approves it.
        raise BusinessRuleError("Accounting has not approved this corrected notice yet.")
    if notice.status not in ("approved", "failed"):
        raise BusinessRuleError(f"Cannot send a notice with status {notice.status!r}.")
    _refuse_with_open_correction(session, tenant_id, notice)
    _refuse_missing_rates(notice)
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
    # The invoice date is fixed by the first successful send (Vietnam date); a failed
    # notice sent again later takes the date it actually goes out.
    if notice.issued_on is None:
        notice.issued_on = vn_today()
        notice.due_on = notice.issued_on + timedelta(days=DUE_DAYS)
    subject, body = _build_notice_email(detail, replaces=replaces, due_on=notice.due_on)

    # Attach two PDFs (US-20): the BIZONE vehicle list and the PAYMENT REQUEST invoice, both
    # built from the notice's stored lines and fixed dates, so a resend attaches the same.
    attachments = notice_attachments(session, tenant_id, notice, detail.company_name)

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
        notice.issued_on = notice.due_on = None  # not issued: dated when it goes out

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
    """How many more notices may be sent: `limit` minus the emails billing sent in the last
    24 hours, first sends and resends alike (`billing_notice_sends`; counting notices by
    `sent_at` missed resends). The limit is billing's share of the mailbox
    (`BILLING_DAILY_SEND_LIMIT`); other mail from the mailbox is not counted, and Gmail
    refusing stops a batch anyway."""
    since = (now or datetime.now(UTC)) - SEND_WINDOW
    sent = (
        session.scalar(
            select(func.count()).where(
                NoticeSend.tenant_id == tenant_id,
                NoticeSend.status == "sent",
                NoticeSend.created_at >= since,
            )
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
    notice with one, and no correction waiting for approval (`awaiting_correction`). In
    notice number order; each draft is approved by `actor` just before it is sent. Commits
    after each notice (the email is already out), so a batch that stops half way keeps what
    was sent; the rest is sent by the next batch. Stops at the daily limit or when Gmail
    refuses more mail.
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

    held = no_email = awaiting = 0
    ready: list[uuid.UUID] = []
    for notice in candidates:
        if notice.status == "draft" and (notice.input_snapshot or {}).get("missing_rates"):
            held += 1
        elif _pending_correction(session, tenant_id, notice) is not None:
            awaiting += 1  # a correction waits for approval: it replaces this notice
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
        awaiting_correction=awaiting,
        left_over=len(ready) - len(sent) - len(failed),
        stopped_reason=stopped,
        quota=send_quota(session, tenant_id, daily_limit),
    )


def _vi_number(value: Decimal | int, *, signed: bool = False) -> str:
    """Whole VND the Vietnamese way, with dots between thousands: 605.000, -55.000."""
    text = f"{int(value):+,}" if signed else f"{int(value):,}"
    return text.replace(",", ".")


def _build_notice_email(
    detail: "NoticeDetail", replaces: "NoticeDetail | None" = None, due_on: date | None = None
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
        f"(số phiếu {num}).\n\n"
        + correction_vi
        + f"Tổng cộng: **{_vi_number(total_all)} VND**.\n"
        + (f"Hạn thanh toán: **{due_on:%d/%m/%Y}**.\n" if due_on else "")
        + "Chi tiết danh sách xe và phí có trong các tệp PDF đính kèm.\n\n"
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
        + (f"Payment due: **{due_on:%d/%m/%Y}**.\n" if due_on else "")
        + "The vehicle list and the fees are in the attached PDFs.\n\n"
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

    A parking line whose start and end dates were frozen with it (`details`, migration 0044)
    is also checked for full or half month: the unit is worked out again from those dates
    (`fee_basis`), so a line charged a full month for a half-month stay is a mismatch, not
    only a line whose arithmetic is wrong. A line staff set by hand (`details["manual"]`) has
    no rate to check against: only its VAT and total are worked out again from its amount.
    """
    from deeco.modules.offices import rules as office_rules

    notice = _get_notice(session, tenant_id, notice_id)

    lines_rows = _ordered_lines(session, tenant_id, notice_id)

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

    billing_month = date(notice.period_year, notice.period_month, 1)
    for line in lines_rows:
        details = line.details or {}
        unit = line.billing_unit
        if (
            line.line_type == "allocation"
            and details.get("start_date")
            and not details.get("manual")
        ):
            start = date.fromisoformat(details["start_date"])
            end = date.fromisoformat(details["end_date"]) if details.get("end_date") else None
            try:
                basis = fee_basis(billing_month, start, end)
                unit = "full_month" if basis == "full" else "half_month"
            except ValueError:
                pass  # dates outside the month: keep the stored unit
        if details.get("manual") or line.line_type not in ("allocation", *OFFICE_LINE_TYPES):
            # Hand-set line or card fee / other: recompute VAT and total from the amount.
            computed_amt, computed_vat, computed_total = calculate_line(line.amount, line.vat_rate)
        elif line.line_type == "allocation":
            rate_key = f"{line.vehicle_type}_{unit}"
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

        matches = (
            line.amount == computed_amt
            and line.vat_amount == computed_vat
            and line.total == computed_total
            and unit == line.billing_unit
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
                computed_billing_unit=unit,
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
    correction = Notice(
        tenant_id=tenant_id,
        company_id=old.company_id,
        period_year=old.period_year,
        period_month=old.period_month,
        notice_number=_correction_number(session, tenant_id, old),
        status="proposed",
        email_to=old.email_to,
        corrects_notice_id=old.id,
        input_snapshot=_snapshot_for_staff(old.input_snapshot),
        proposed_by=actor,
        proposed_at=datetime.now(UTC),
        created_by=actor,
    )
    session.add(correction)
    session.flush()

    # Every old line is copied; a line the recheck found wrong takes the recomputed amounts
    # (and the full or half month worked out from its dates).
    old_lines = {line.id: line for line in _ordered_lines(session, tenant_id, old.id)}
    for position, compared in enumerate(recheck.lines, start=1):
        line = old_lines[compared.line_id]
        session.add(
            NoticeLine(
                tenant_id=tenant_id,
                notice_id=correction.id,
                line_type=line.line_type,
                vehicle_type=line.vehicle_type,
                billing_unit=compared.computed_billing_unit or line.billing_unit,
                description=line.description,
                source_id=line.source_id,
                details=line.details,
                position=position,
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

    # The latest correction is accounting's to make right: approving it is their decision,
    # even when it charges what the notice it replaces did (BeBee, 13 Dec 2026).
    _refuse_missing_rates(correction)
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
        # Approved before, then edited (which sends it back for approval): it is still the
        # notice that replaced `old`, unless another notice is in force for the month.
        other = session.scalar(
            select(Notice.notice_number).where(
                Notice.tenant_id == tenant_id,
                Notice.company_id == correction.company_id,
                Notice.period_year == correction.period_year,
                Notice.period_month == correction.period_month,
                Notice.status.not_in(("proposed", "superseded")),
                Notice.id != correction.id,
            )
        )
        if other is not None:
            raise BusinessRuleError(f"The notice was already replaced by {other}.")
    else:
        # The old notice leaves "in force" first, so the one-notice-per-month index allows
        # the correction to take its place.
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

    The export uses it only for companies that have no notice for the month yet. Returns
    (billing_month, rows), each row (vehicle, basis, amount, vat_amount, total, rate_missing).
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


_STATUS_VI = {
    "draft": "Nháp",
    "approved": "Đã duyệt, chưa gửi",
    "sent": "Đã gửi",
    "failed": "Gửi lỗi",
    "proposed": "Điều chỉnh chờ duyệt",
    "superseded": "Đã thay thế",
}
_LINE_TYPE_VI = {
    "card_fee": "Phí cấp lại thẻ",
    "office_rent": "Thuê văn phòng",
    "office_service": "Phí quản lý",
    "other": "Phí khác",
}


# The notice list's status filter (US-20): the same keys on the screen and in the export,
# so the file holds the notices staff see. "All" lists every version of each notice on screen;
# its export holds each notice's latest version only, a correction waiting for approval in
# place of the notice it corrects, so no total counts twice. Each PDF is built from its own
# notice's stored lines, so an older version prints as it was.
EXPORT_STATUS_FILTERS: dict[str, str] = {
    "all": "Tất cả phiếu (bản mới nhất)",
    "ready": "Chờ duyệt",
    "held": "Tạm giữ: thiếu giá",
    "approved": "Đã duyệt, chưa gửi",
    "sent_unpaid": "Đã gửi, chưa thanh toán",
    "paid": "Đã thanh toán",
    "failed": "Gửi lỗi",
    "proposed": "Điều chỉnh chờ duyệt",
    "superseded": "Đã thay thế",
}


def notice_matches_filter(notice: Notice, status: str) -> bool:
    """Whether a notice falls under a status filter key (`EXPORT_STATUS_FILTERS`)."""
    held = bool((notice.input_snapshot or {}).get("missing_rates"))
    return {
        "all": notice.status not in ("proposed", "superseded"),
        "ready": notice.status == "draft" and not held,
        "held": notice.status == "draft" and held,
        "approved": notice.status == "approved",
        "sent_unpaid": notice.status == "sent" and notice.paid_at is None,
        "paid": notice.paid_at is not None and notice.status not in ("proposed", "superseded"),
        "failed": notice.status == "failed",
        "proposed": notice.status == "proposed",
        "superseded": notice.status == "superseded",
    }.get(status, False)


def _matches_number(search: str | None, notice_number: str | None) -> bool:
    """Notice number search: part of the number, any case."""
    return (search or "").strip().lower() in (notice_number or "").lower()


def _status_group(notice: Notice) -> str:
    """The status a notice counts under in the export's totals by status."""
    if notice.paid_at is not None:
        return "Đã thanh toán"
    if notice.status == "sent":
        return "Đã gửi, chưa thanh toán"
    if notice.status == "draft" and (notice.input_snapshot or {}).get("missing_rates"):
        return "Tạm giữ: thiếu giá"
    return _STATUS_VI.get(notice.status, notice.status)


def _export_rows(
    session: Session,
    tenant_id: uuid.UUID,
    year: int,
    month: int,
    company_id: uuid.UUID | None,
    status: str = "all",
    search: str | None = None,
) -> list[dict]:
    """One row per line of the month's notices under the status filter (`status`; the
    default holds each notice's latest version, a pending correction in place of the
    notice it corrects) and the notice number search: what the notices
    charge, card fees and office lines included, with the notice number, status and payment.
    With no filter and no search, a company that has no notice yet is listed from parking,
    priced from today's rates, marked "Chưa lập phiếu"."""
    import deeco.modules.directory.service as directory

    query = select(Notice).where(
        Notice.tenant_id == tenant_id,
        Notice.period_year == year,
        Notice.period_month == month,
    )
    if company_id is not None:
        query = query.where(Notice.company_id == company_id)
    in_month = session.scalars(query).all()
    companies = directory.get_companies(
        session, tenant_id, {n.company_id for n in in_month if n.company_id}
    )
    if status == "all":
        # The latest version of each notice (BeBee, 13 Dec 2026): a correction waiting for
        # approval stands in for the notice it corrects, so each company counts once.
        replaced = {
            n.corrects_notice_id
            for n in in_month
            if n.corrects_notice_id and n.status in ("proposed", "draft")
        }
        latest = [n for n in in_month if n.status != "superseded" and n.id not in replaced]
    else:
        latest = [n for n in in_month if notice_matches_filter(n, status)]
    notices = [n for n in latest if _matches_number(search, n.notice_number)]
    notices = sorted(
        notices,
        key=lambda n: (
            (companies[n.company_id].name if n.company_id in companies else "").lower(),
            n.notice_number or "",
        ),
    )
    rows: list[dict] = []
    for notice in notices:
        company = companies.get(notice.company_id)
        label = _STATUS_VI.get(notice.status, notice.status)
        if notice.status == "sent":
            label += f" {_issue_dates(notice)[0]:%d/%m/%Y}" if _issue_dates(notice)[0] else ""
        paid = f"{notice.paid_at:%d/%m/%Y}" if notice.paid_at else ""
        for line in _ordered_lines(session, tenant_id, notice.id):
            d = line.details or {}
            is_parking = line.line_type == "allocation"
            if is_parking and (d.get("plates") or d.get("member_name")):
                plate = " → ".join(d.get("plates") or [d.get("plate") or ""])
                member = d.get("member_name") or ""
                what = d.get("brand_model") or ""
            elif is_parking:
                text = (line.description or "").split(" · ", 1)[0]
                plate, _, rest = text.partition(" (")
                member, what = rest.rstrip(")"), ""
            else:
                plate, member = "", ""
                what = _vietnamese_part(line.description) or _LINE_TYPE_VI.get(line.line_type, "")
            notes = []
            if d.get("manual"):
                notes.append("Điều chỉnh thủ công")
            if d.get("same_month"):
                notes.append("Đăng ký trong tháng")
            rows.append(
                {
                    "number": notice.notice_number or "",
                    "group": _status_group(notice),
                    "status": label,
                    "company": company.name if company else "",
                    "kind": "Gửi xe" if is_parking else _LINE_TYPE_VI.get(line.line_type, ""),
                    "card": d.get("card_code") or "",
                    "member": member,
                    "plate": plate,
                    "what": what,
                    "car": is_parking and line.vehicle_type == "car",
                    "scooter": is_parking and line.vehicle_type == "scooter",
                    "start": d.get("start_date"),
                    "end": d.get("end_date"),
                    "full": is_parking and line.billing_unit == "full_month",
                    "half": is_parking and line.billing_unit == "half_month",
                    "amount": int(line.amount),
                    "vat_pct": int((Decimal(line.vat_rate) * 100).to_integral_value()),
                    "vat": int(line.vat_amount),
                    "total": int(line.total),
                    "paid": paid,
                    "note": "; ".join(notes),
                }
            )
    if status != "all" or (search or "").strip():
        return rows  # the filter asks for notices: companies without one are not listed
    billed = {n.company_id for n in notices}
    _, priced = _priced_monthly_vehicles(session, tenant_id, year, month, company_id)
    for v, basis, amt, vat_amt, line_total, rate_missing in priced:
        if v.company_id in billed:
            continue
        rows.append(
            {
                "number": "",
                "group": "Chưa lập phiếu",
                "status": "Chưa lập phiếu",
                "company": v.company_name,
                "kind": "Gửi xe",
                "card": v.card_code or "",
                "member": v.member_name,
                "plate": " → ".join(getattr(v, "period_plates", None) or [v.plate]),
                "what": v.brand_model or "",
                "car": v.vehicle_type == "car",
                "scooter": v.vehicle_type == "scooter",
                "start": v.start_date.isoformat(),
                "end": v.end_date.isoformat() if v.end_date else None,
                "full": basis == "full",
                "half": basis == "half",
                "amount": amt,
                "vat_pct": int(_billing_vat_rate(session, tenant_id) * 100),
                "vat": vat_amt,
                "total": line_total,
                "paid": "",
                "note": "Chưa có giá" if rate_missing else "",
            }
        )
    return rows


def export_monthly_list(
    session: Session,
    tenant_id: uuid.UUID,
    year: int,
    month: int,
    company_id: uuid.UUID | None = None,
    status: str = "all",
    search: str | None = None,
) -> bytes:
    """Export the month's billing list as an XLSX file in BeBee's template (US-20).

    It holds what the notice list shows: the month, the status filter (`status`, a key of
    `EXPORT_STATUS_FILTERS`) and the search, all written under the title so the file says
    which notices it holds. Each notice ends with its own total ("Cộng <number>"), and the
    file with TỔNG and, when it holds more than one status, a total per status.

    Built from the month's notices in force, line by line, so it charges exactly what the
    notices charge: hand edits, card fees and office rent included, frozen when the notice
    was made (it used to be priced again from today's parking and rates, with parking only).
    Each row says its notice number, status and paid date; the VAT header says the rate the
    lines use ("Thuế (8%)", or "Thuế (VAT)" with a rate column when they differ). A company
    with no notice yet is listed from parking. When company_id is given, only that company.
    """
    from io import BytesIO

    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    rows = _export_rows(session, tenant_id, year, month, company_id, status, search)
    rates_used = {r["vat_pct"] for r in rows} or {int(_billing_vat_rate(session, tenant_id) * 100)}
    vat_header = f"Thuế ({rates_used.pop()}%)" if len(rates_used) == 1 else "Thuế (VAT)"

    wb = Workbook()
    ws = wb.active
    ws.title = f"Tháng {month:02d}-{year}"
    header_font = Font(bold=True, size=11)
    side = Side(style="thin")
    border = Border(left=side, right=side, top=side, bottom=side)
    header_fill = PatternFill(start_color="D9E1F2", end_color="D9E1F2", fill_type="solid")
    center = Alignment(horizontal="center", vertical="center", wrap_text=True)
    right_align = Alignment(horizontal="right", vertical="center")

    headers = [
        "STT",
        "Số phiếu",
        "Trạng thái",
        "Tên CTY",
        "Loại phí",
        "Mã Thẻ\n(Tòa nhà cấp)",
        "Chủ xe",
        "Số xe",
        "Loại nhãn hiệu xe / Nội dung",
        "Xe 04 bánh",
        "Xe 02 bánh",
        "Ngày bắt đầu",
        "Ngày kết thúc",
        "Tính Phí",
        "",
        "Thành tiền",
        "VAT %",
        vat_header,
        "Tổng cộng",
        "Đã thanh toán",
        "Ghi chú",
    ]
    ncols = len(headers)
    last_col = get_column_letter(ncols)
    ws.merge_cells(f"A1:{last_col}1")
    ws["A1"] = f"BẢNG KÊ PHÍ THÁNG {month:02d}/{year}"
    ws["A1"].font = Font(bold=True, size=14)
    ws["A1"].alignment = Alignment(horizontal="center")
    scope = [f"Trạng thái: {EXPORT_STATUS_FILTERS.get(status, status)}"]
    if company_id is not None:
        import deeco.modules.directory.service as directory

        company = directory.get_companies(session, tenant_id, {company_id}).get(company_id)
        scope.append(f"Công ty: {company.name if company else company_id}")
    if (search or "").strip():
        scope.append(f"Số phiếu: “{search.strip()}”")
    ws.merge_cells(f"A2:{last_col}2")
    ws["A2"] = " · ".join(scope)
    ws["A2"].font = Font(italic=True, size=10)
    ws["A2"].alignment = Alignment(horizontal="center")
    sub_headers = {14: "1 Tháng", 15: "1/2 Tháng"}
    for col_idx, text in enumerate(headers, 1):
        cell = ws.cell(row=3, column=col_idx, value=text)
        cell.font, cell.fill, cell.border, cell.alignment = header_font, header_fill, border, center
    ws.merge_cells("N3:O3")
    for col_idx, text in sub_headers.items():
        cell = ws.cell(row=4, column=col_idx, value=text)
        cell.font, cell.fill, cell.border, cell.alignment = header_font, header_fill, border, center
    for col_idx in range(1, ncols + 1):
        if col_idx not in sub_headers:
            ws.merge_cells(start_row=3, start_column=col_idx, end_row=4, end_column=col_idx)
            ws.cell(row=4, column=col_idx).border = border

    def _d(iso: str | None) -> str:
        return date.fromisoformat(iso).strftime("%d/%m/%Y") if iso else ""

    sub_fill = PatternFill(start_color="F2F2F2", end_color="F2F2F2", fill_type="solid")

    def _total_row(row: int, label: str, amounts: list[int], start_col: int = 1) -> None:
        ws.cell(row=row, column=start_col, value=label).font = header_font
        ws.merge_cells(start_row=row, start_column=start_col, end_row=row, end_column=15)
        for col_idx, val in [(16, amounts[0]), (18, amounts[1]), (19, amounts[2])]:
            cell = ws.cell(row=row, column=col_idx, value=val)
            cell.font, cell.alignment, cell.number_format = header_font, right_align, "#,##0"
        for col_idx in range(1, ncols + 1):
            ws.cell(row=row, column=col_idx).border = border

    row_num = 5
    sums = [0, 0, 0]
    by_status: dict[str, list[int]] = {}
    group_sums = [0, 0, 0]
    for idx, r in enumerate(rows, 1):
        sums[0] += r["amount"]
        sums[1] += r["vat"]
        sums[2] += r["total"]
        g = by_status.setdefault(r["group"], [0, 0, 0])
        g[0], g[1], g[2] = g[0] + r["amount"], g[1] + r["vat"], g[2] + r["total"]
        group_sums = [
            group_sums[0] + r["amount"],
            group_sums[1] + r["vat"],
            group_sums[2] + r["total"],
        ]
        values = [
            idx,
            r["number"],
            r["status"],
            r["company"],
            r["kind"],
            r["card"],
            r["member"],
            r["plate"],
            r["what"],
            "✓" if r["car"] else "",
            "✓" if r["scooter"] else "",
            _d(r["start"]),
            _d(r["end"]),
            "✓" if r["full"] else "",
            "✓" if r["half"] else "",
            r["amount"],
            r["vat_pct"],
            r["vat"],
            r["total"],
            r["paid"],
            r["note"],
        ]
        for col_idx, val in enumerate(values, 1):
            cell = ws.cell(row=row_num, column=col_idx, value=val)
            cell.border = border
            if col_idx in (16, 18, 19):
                cell.alignment = right_align
                cell.number_format = "#,##0"
            elif col_idx in (10, 11, 14, 15, 17):
                cell.alignment = center
        row_num += 1
        # The notice (or, before a notice is made, the company) ends here: its own total.
        nxt = rows[idx] if idx < len(rows) else None
        key = (r["number"], r["company"])
        if nxt is None or (nxt["number"], nxt["company"]) != key:
            label = (
                f"Cộng {r['number']} · {r['company']}" if r["number"] else f"Cộng {r['company']}"
            )
            _total_row(row_num, label, group_sums, start_col=2)
            for col_idx in range(1, ncols + 1):
                ws.cell(row=row_num, column=col_idx).fill = sub_fill
            row_num += 1
            group_sums = [0, 0, 0]

    _total_row(row_num, "TỔNG", sums)
    if len(by_status) > 1:
        for name in (
            "Chưa lập phiếu",
            "Tạm giữ: thiếu giá",
            "Nháp",
            "Đã duyệt, chưa gửi",
            "Gửi lỗi",
            "Đã gửi, chưa thanh toán",
            "Đã thanh toán",
            "Điều chỉnh chờ duyệt",
            "Đã thay thế",
        ):
            if name in by_status:
                row_num += 1
                _total_row(row_num, f"Trong đó — {name}", by_status[name])

    widths = [5, 18, 16, 22, 14, 12, 18, 16, 26, 8, 8, 12, 12, 8, 8, 14, 7, 13, 14, 13, 18]
    for i, w in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(i)].width = w

    output = BytesIO()
    wb.save(output)
    return output.getvalue()


# ---------------------------------------------------------------------------
# Invoice PDF helpers (US-20): BIZONE vehicle list + PAYMENT REQUEST invoice
# ---------------------------------------------------------------------------


def _build_invoice_lines_from_notice(
    notice_lines: list[NoticeLine],
    year: int,
    month: int,
) -> tuple[list[tuple], dict]:
    """Build invoice lines and totals from a notice's STORED lines (US-20 / DC-61).

    The invoice is the money document, so it must match exactly what the notice charges,
    including any manual edits (A2: changed amounts, a per-line VAT percent, added or deleted
    lines). It is therefore built from the saved notice lines, not recomputed from parking.

    Parking lines are one row per vehicle type, full or half month, and VAT rate, and card
    fees one row, "Phí cấp lại thẻ xe" x the number of cards, per VAT rate, whatever each
    line costs (BeBee, 12 Dec 2026): the row gives the count and the total. Its unit price is
    None when its lines cost different amounts; the invoice prints no unit price. Office and
    other lines are shown one each, in Vietnamese.
    The totals hold one VAT row per rate used (`vat_by_rate`, e.g. {8: ..., 10: ...}).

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
    order = list(desc_map)

    def _pct(rate: Decimal) -> int:
        return int((Decimal(rate) * 100).to_integral_value(rounding=ROUND_HALF_UP))

    def _single(desc: str, line: NoticeLine) -> tuple:
        return (
            desc,
            1,
            int(line.amount),
            _pct(line.vat_rate),
            int(line.amount),
            int(line.vat_amount),
            int(line.total),
        )

    groups: dict[tuple, dict] = {}
    card_fees: dict[int, dict] = {}  # VAT % -> sums
    singles: list[tuple] = []  # hand-changed or non-standard allocation lines
    others: list[tuple[int, tuple]] = []  # card fee, office and other lines, one each
    for line in notice_lines:
        if line.line_type == "card_fee":
            c = card_fees.setdefault(
                _pct(line.vat_rate),
                {"qty": 0, "amount": 0, "vat": 0, "total": 0, "prices": set()},
            )
            c["prices"].add(int(line.amount))
            c["qty"] += 1
            c["amount"] += int(line.amount)
            c["vat"] += int(line.vat_amount)
            c["total"] += int(line.total)
            continue
        if line.line_type != "allocation":
            rank = {"office_rent": 1, "office_service": 1}.get(line.line_type, 2)
            others.append((rank, _single(_vietnamese_part(line.description) or "Phí khác", line)))
            continue
        key = (line.vehicle_type, line.billing_unit)
        # A hand-set line is grouped like any other: one at a new price is its own group,
        # since the group key holds the unit price.
        if key not in desc_map:
            singles.append(_single(_vietnamese_part(line.description) or "Phí gửi xe", line))
            continue
        gkey = (key, _pct(line.vat_rate))
        g = groups.setdefault(gkey, {"qty": 0, "amount": 0, "vat": 0, "total": 0, "prices": set()})
        g["prices"].add(int(line.amount))
        g["qty"] += 1
        g["amount"] += int(line.amount)
        g["vat"] += int(line.vat_amount)
        g["total"] += int(line.total)

    lines: list[tuple] = []

    def _unit(prices: set[int]) -> int | None:
        return next(iter(prices)) if len(prices) == 1 else None

    for (key, pct), g in sorted(
        groups.items(), key=lambda item: (order.index(item[0][0]), item[0][1])
    ):
        lines.append(
            (desc_map[key], g["qty"], _unit(g["prices"]), pct, g["amount"], g["vat"], g["total"])
        )
    lines.extend(singles)
    for pct, c in sorted(card_fees.items()):
        lines.append(
            (
                "Phí cấp lại thẻ xe",
                c["qty"],
                _unit(c["prices"]),
                pct,
                c["amount"],
                c["vat"],
                c["total"],
            )
        )
    lines.extend(
        row for _, row in sorted(others, key=lambda item: item[0])
    )  # then office lines, then other charges (stored order)

    subtotal = sum(line[4] for line in lines)
    total_vat = sum(line[5] for line in lines)
    vat_by_rate: dict[int, int] = {}
    for line in lines:
        vat_by_rate[line[3]] = vat_by_rate.get(line[3], 0) + line[5]
    total_all = subtotal + total_vat
    totals = {
        "subtotal": subtotal,
        "discount": 0,
        "taxable": subtotal,
        "vat_by_rate": dict(sorted(vat_by_rate.items())),
        # Kept for callers that read the two template rows.
        "vat8": vat_by_rate.get(8, 0),
        "vat10": vat_by_rate.get(10, 0),
        "total": total_all,
        "due": total_all,
    }
    return lines, totals


# Card status as the vehicle list prints it (Parking's card statuses).
_CARD_STATUS_VI = {
    "active": "Đang dùng",
    "in_stock": "Trong kho",
    "locked": "Đã khoá",
    "lost": "Mất thẻ",
    "damaged": "Thẻ hỏng",
    "retired": "Đã thu hồi",
}


def _fmt_vnd(value: int) -> str:
    """Whole VND, dotted the Vietnamese way: 2750000 → 2.750.000."""
    return f"{value:,}".replace(",", ".")


def _vehicle_rows_from_lines(
    notice: Notice, lines: list[NoticeLine]
) -> tuple[list, float, float, int]:
    """Vehicle list rows from a notice's stored allocation lines and their frozen details
    (migration 0044); a line made before that is read from its description. Returns (rows,
    scooter factor, car factor, fee before VAT)."""
    from deeco.modules.billing.invoice_pdf import VehicleListRow

    rates = (notice.input_snapshot or {}).get("rates") or {}
    rows = []
    factors = {"scooter": 0.0, "car": 0.0}
    fee = 0
    for line in lines:
        if line.line_type != "allocation":
            continue
        d = line.details or {}
        factor = 1.0 if line.billing_unit == "full_month" else 0.5
        factors[line.vehicle_type or "scooter"] = factors.get(line.vehicle_type, 0.0) + factor
        fee += int(line.amount)
        unit = d.get("unit_rate") or rates.get(f"{line.vehicle_type}_full_month")
        if d.get("plates") or d.get("member_name"):
            plate = " → ".join(d.get("plates") or [d.get("plate") or ""])
            member = d.get("member_name") or ""
        else:  # older line: "51A-123.45 (Nguyễn Văn Anh) · S1-01"
            text = (line.description or "").split(" · ", 1)[0]
            plate, _, rest = text.partition(" (")
            member = rest.rstrip(")")
        start = d.get("start_date")
        end = d.get("end_date")
        notes = []
        if d.get("manual"):
            notes.append("Điều chỉnh thủ công")
        if d.get("same_month"):
            notes.append("Đăng ký trong tháng")
        rows.append(
            VehicleListRow(
                card_code=d.get("card_code") or "",
                member_name=member,
                plate=plate,
                vehicle_type_vi="Ô tô" if line.vehicle_type == "car" else "Xe máy",
                brand_model=d.get("brand_model") or "",
                start_date=date.fromisoformat(start).strftime("%d/%m/%Y") if start else "",
                end_date=date.fromisoformat(end).strftime("%d/%m/%Y") if end else "",
                card_status=_CARD_STATUS_VI.get(d.get("card_status") or "", "")
                if d.get("card_code")
                else "",
                factor=f"{factor:.1f}",
                unit_rate=_fmt_vnd(int(Decimal(unit))) if unit is not None else "",
                amount=_fmt_vnd(int(line.amount)),
                note="; ".join(notes),
            )
        )
    return rows, factors.get("scooter", 0.0), factors.get("car", 0.0), fee


def build_notice_vehicle_list_pdf(
    session: Session,
    tenant_id: uuid.UUID,
    notice_id: uuid.UUID,
) -> bytes:
    """Build the BIZONE-style vehicle list PDF of one notice (US-20).

    Built from the notice's stored allocation lines (plates, owner, card, dates frozen when
    the lines were made), not from today's parking data, so it lists exactly the vehicles
    the notice charges, also for a hand-edited notice or a correction, and a reprint months
    later shows the same list.
    """
    import deeco.modules.directory.service as directory
    from deeco.modules.billing.invoice_pdf import render_parking_vehicle_list_pdf

    notice = _get_notice(session, tenant_id, notice_id)
    company_name = ""
    if notice.company_id is not None:
        company = directory.get_companies(session, tenant_id, {notice.company_id}).get(
            notice.company_id
        )
        company_name = company.name if company else ""
    lines = _ordered_lines(session, tenant_id, notice_id)
    rows, scooter, car, fee = _vehicle_rows_from_lines(notice, lines)
    card_fees, card_fee_total = _card_fee_rows_from_lines(lines)
    return render_parking_vehicle_list_pdf(
        company_name=company_name,
        year=notice.period_year,
        month=notice.period_month,
        rows=rows,
        scooter_factor=scooter,
        car_factor=car,
        company_fee=fee,
        card_fees=card_fees,
        card_fee_total=card_fee_total,
    )


def _card_fee_rows_from_lines(lines: list[NoticeLine]) -> tuple[list, int]:
    """The card replacements a notice charges, for the top of its vehicle list: date,
    reason, old and new card, and the vehicle (from the parking line that carries either
    card). Returns (rows, total before VAT)."""
    from deeco.modules.billing.invoice_pdf import CardFeeRow

    vehicles: dict[str, tuple[str, str]] = {}
    for line in lines:
        d = getattr(line, "details", None) or {}
        if line.line_type == "allocation" and d.get("card_code"):
            plate = " → ".join(d.get("plates") or [d.get("plate") or ""])
            vehicles[d["card_code"]] = (d.get("member_name") or "", plate)
    rows, total = [], 0
    for line in lines:
        if line.line_type != "card_fee":
            continue
        d = getattr(line, "details", None) or {}
        old, new = d.get("old_card_code") or "", d.get("new_card_code") or ""
        member, plate = vehicles.get(new) or vehicles.get(old) or ("", "")
        on = d.get("replaced_on")
        total += int(line.amount)
        rows.append(
            CardFeeRow(
                replaced_on=date.fromisoformat(on).strftime("%d/%m/%Y") if on else "",
                reason={"lost": "Mất thẻ", "damaged": "Thẻ hỏng"}.get(d.get("reason") or "", ""),
                cards=f"{old} → {new}" if old or new else _vietnamese_part(line.description),
                member_name=member,
                plate=plate,
                amount=_fmt_vnd(int(line.amount)),
            )
        )
    return rows, total


def build_notice_invoice_pdf(
    session: Session,
    tenant_id: uuid.UUID,
    notice_id: uuid.UUID,
) -> bytes:
    """Build the PAYMENT REQUEST invoice PDF for a notice (US-20).

    Invoice date and due date are the notice's own, fixed at the first send (`issued_on`,
    `due_on`, Vietnam dates), so a resend or a reprint shows the dates the customer got.
    A notice not sent yet (a preview) shows today's Vietnam date and today + 9 days.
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
    issued, due = _issue_dates(notice)
    if issued is None:
        issued = vn_today()
        due = issued + timedelta(days=DUE_DAYS)

    buyer_name = buyer_address = buyer_tax = ""
    if notice.company_id is not None:
        company = directory.get_companies(session, tenant_id, {notice.company_id}).get(
            notice.company_id
        )
        if company:
            buyer_name = company.name
            buyer_address = company.billing_address or ""
            buyer_tax = company.tax_code or ""

    # Built from the notice's STORED lines so it matches exactly what the notice charges,
    # including manual edits; never recomputed from parking.
    lines, totals = _build_invoice_lines_from_notice(
        _ordered_lines(session, tenant_id, notice_id), notice.period_year, notice.period_month
    )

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
        invoice_date=issued.strftime("%d/%m/%Y"),
        due_date=due.strftime("%d/%m/%Y"),
        lines=lines,
        totals=totals,
        issuer=issuer,
        bank=bank,
    )


def export_filename(
    session: Session,
    tenant_id: uuid.UUID,
    year: int,
    month: int,
    company_id: uuid.UUID | None,
    status: str,
) -> str:
    """The export's file name: `bang_ke_phi_<year>_<month>`, then the company's name when the
    export is for one company (BeBee, 13 Dec 2026), then the status filter unless "all"."""
    name = f"bang_ke_phi_{year}_{month:02d}"
    if company_id is not None:
        import deeco.modules.directory.service as directory

        company = directory.get_companies(session, tenant_id, {company_id}).get(company_id)
        safe = re.sub(r'[\\/:*?"<>|]', "", company.name if company else "").strip()
        if safe:
            name += f"_{safe}"
    return name + ("" if status == "all" else f"_{status}") + ".xlsx"


def notice_pdf_filenames(company_name: str | None, year: int, month: int) -> tuple[str, str]:
    """File names of the vehicle list and the invoice, as attached to the email."""
    safe = re.sub(r'[\\/:*?"<>|]', "", company_name or "").strip()
    return (
        f"{safe} - DS Gửi xe Tháng {month:02d} Năm {year}.pdf",
        f"INV_{safe}_invoice_primary.pdf",
    )


def notice_attachments(
    session: Session, tenant_id: uuid.UUID, notice: Notice, company_name: str | None
) -> list:
    """The two PDFs a notice email carries: the vehicle list and the invoice. Both come from
    the stored notice, so the first send, a resend and a download give the same documents."""
    from deeco.modules.channels.schemas import EmailAttachment

    if notice.company_id is None:
        return []
    list_name, invoice_name = notice_pdf_filenames(
        company_name, notice.period_year, notice.period_month
    )
    return [
        EmailAttachment(
            filename=list_name,
            content=build_notice_vehicle_list_pdf(session, tenant_id, notice.id),
            content_type="application/pdf",
        ),
        EmailAttachment(
            filename=invoice_name,
            content=build_notice_invoice_pdf(session, tenant_id, notice.id),
            content_type="application/pdf",
        ),
    ]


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
    """Add, update or delete lines on a notice not sent yet (A2; decision 13, amended
    10 Dec 2026).

    Refused for sent or superseded notices. An approved or failed notice that is edited goes
    back for approval: a notice to 'draft', a correction to 'proposed' (its approval cleared),
    so nothing is sent that no one approved. A line's VAT rate is the request's `vat_percent`
    (a whole number, e.g. 10); without it an edited line keeps its rate and a new line takes
    billing_vat_percent. VAT and total are computed from the amount (rounded half up). Edited
    and added lines carry details["manual"]; the notice gets input_snapshot["manual_adjusted"]
    (generating again leaves it alone) and an audit entry.
    """
    notice = _get_notice(session, tenant_id, notice_id)
    if notice.status in ("sent", "superseded"):
        raise BusinessRuleError(
            f"Cannot edit lines on a {notice.status!r} notice. Create a correction of a sent "
            "notice and edit that."
        )
    status_before = notice.status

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

    added = updated = deleted = changed = 0
    removed_sources = set((notice.input_snapshot or {}).get("removed_sources") or [])
    for item in data.lines:
        if item.id is not None and item.id not in existing_lines:
            raise NotFoundError(f"Line {item.id} not found on notice {notice_id}.")

        if item.delete:
            if item.id is None:
                raise BusinessRuleError("Specify `id` to delete an existing line.")
            # Remember what the line charged for, so Sync does not bring it back.
            gone = existing_lines[item.id]
            if (src := _line_source(gone)) is not None:
                removed_sources.add(src)
            elif _is_legacy_parking(gone) and (plate := _plate_source(gone)) is not None:
                removed_sources.add(plate)
            session.delete(existing_lines[item.id])
            deleted += 1
            continue

        # VAT rate as a whole percent (e.g. 10). Without one an edited line keeps its own
        # rate and a new line takes the configured billing VAT.
        if item.vat_percent is not None:
            rate = Decimal(item.vat_percent) / 100
        elif item.id is not None:
            rate = Decimal(existing_lines[item.id].vat_rate)
        else:
            rate = Decimal(billing_vat_pct) / 100
        raw_vat = int((Decimal(item.amount) * rate).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
        total = item.amount + raw_vat

        if item.id is not None:
            # Update an existing line.
            line = existing_lines[item.id]
            # Save sends every line of the notice, changed or not. A new amount or VAT rate
            # makes a line hand-set (`details["manual"]`), parking and card lines included:
            # the recheck and Sync then keep it as staff set it. A new text alone does not.
            # The invoice groups lines whether hand-set or not.
            money_changed = int(line.amount) != item.amount or Decimal(line.vat_rate).quantize(
                Decimal("0.0001")
            ) != rate.quantize(Decimal("0.0001"))
            if (
                money_changed
                or (item.description is not None and item.description != line.description)
                or (
                    item.line_type is not None
                    and (item.line_type, item.vehicle_type, item.billing_unit)
                    != (line.line_type, line.vehicle_type, line.billing_unit)
                )
            ):
                changed += 1
            if item.line_type is not None:
                line.line_type = item.line_type
                line.vehicle_type = item.vehicle_type
                line.billing_unit = item.billing_unit
            if item.description is not None:
                line.description = item.description
            line.amount = item.amount
            line.vat_rate = rate
            line.vat_amount = raw_vat
            line.total = total
            if money_changed:
                line.details = {**(line.details or {}), "manual": True}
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
                    details={"manual": True},
                    position=_next_position(session, tenant_id, notice_id),
                    amount=item.amount,
                    vat_rate=rate,
                    vat_amount=raw_vat,
                    total=total,
                    created_by=actor,
                )
            )
            added += 1

    if not (added or deleted or changed):
        # Saved with nothing changed: the notice stays as it was, approval included.
        session.flush()
        return get_notice(session, tenant_id, notice_id)
    # Mark the notice as manually adjusted so re-generation skips it and callers can tell.
    snapshot = _snapshot_for_staff(notice.input_snapshot)
    snapshot["manual_adjusted"] = True
    if removed_sources:
        snapshot["removed_sources"] = sorted(removed_sources)
    notice.input_snapshot = snapshot
    # An approved (or failed) notice was approved with other lines: approve it again.
    if notice.status in ("approved", "failed"):
        notice.status = "proposed" if notice.corrects_notice_id else "draft"
        notice.approved_by = None
        notice.approved_at = None
        notice.failed_reason = None
    session.flush()
    remaining = session.scalar(
        select(func.count()).where(
            NoticeLine.tenant_id == tenant_id, NoticeLine.notice_id == notice_id
        )
    )
    if not remaining:
        raise BusinessRuleError("A notice needs at least one line.")

    audit.record(
        tenant_id=tenant_id,
        actor=actor,
        action="update_notice_lines",
        entity="notice",
        entity_id=notice_id,
        changes={
            "added": added,
            "updated": updated,
            "deleted": deleted,
            "status": [status_before, notice.status],
        },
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
    correction = Notice(
        tenant_id=tenant_id,
        company_id=old.company_id,
        period_year=old.period_year,
        period_month=old.period_month,
        notice_number=_correction_number(session, tenant_id, old),
        # B1 manual corrections use 'proposed' (like recheck-based corrections) so the
        # partial unique index allows the correction to coexist with the original 'sent'
        # notice. The proposed status is excluded from the period uniqueness constraint.
        status="proposed",
        email_to=old.email_to,
        corrects_notice_id=old.id,
        input_snapshot=_snapshot_for_staff(old.input_snapshot),
        proposed_by=actor,
        proposed_at=datetime.now(UTC),
        created_by=actor,
    )
    session.add(correction)
    session.flush()

    # Copy every line of the original into the correction, with what it was made from (the
    # lease or card replacement, the frozen details) and its place on the notice.
    for position, line in enumerate(_ordered_lines(session, tenant_id, old.id), start=1):
        session.add(
            NoticeLine(
                tenant_id=tenant_id,
                notice_id=correction.id,
                line_type=line.line_type,
                vehicle_type=line.vehicle_type,
                billing_unit=line.billing_unit,
                description=line.description,
                source_id=line.source_id,
                details=line.details,
                position=position,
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


# Notices whose content is fixed (approved or later): Sync and Out of sync compare these.
_LOCKED_STATUSES = ("sent", "approved", "failed")


@dataclass
class _MonthData:
    """Today's source data for one month, grouped by company, plus rates and VAT."""

    billing_month: date
    rates: dict[tuple[str, str], Decimal]
    snapshot_rates: dict[str, str]
    billing_vat: Decimal
    vehicles: dict[uuid.UUID, list]
    card_fees: dict[uuid.UUID, list]
    rent: dict[uuid.UUID, list]


def _month_data(session: Session, tenant_id: uuid.UUID, year: int, month: int) -> _MonthData:
    import deeco.modules.parking.service as parking
    from deeco.modules.offices import leases as offices

    billing_month = date(year, month, 1)
    last_day = date(year, month, monthrange(year, month)[1])
    rates: dict[tuple[str, str], Decimal] = {
        (rc.vehicle_type, rc.billing_unit): rc.amount
        for rc in session.scalars(select(RateCard).where(RateCard.tenant_id == tenant_id)).all()
    }
    vehicles: dict[uuid.UUID, list] = defaultdict(list)
    for v in parking.list_vehicles(
        session,
        tenant_id,
        on_date=billing_month,
        to_date=last_day,
        limit=10_000,
        with_period_plates=True,
    ):
        vehicles[v.company_id].append(v)
    fees: dict[uuid.UUID, list] = defaultdict(list)
    for cf in parking.list_card_fee_lines(session, tenant_id, billing_month):
        fees[cf.company_id].append(cf)
    rent: dict[uuid.UUID, list] = defaultdict(list)
    for line in offices.rent_lines(session, tenant_id, year, month):
        rent[line.company_id].append(line)
    return _MonthData(
        billing_month=billing_month,
        rates=rates,
        snapshot_rates={f"{vt}_{bu}": str(amt) for (vt, bu), amt in rates.items()},
        billing_vat=_billing_vat_rate(session, tenant_id),
        vehicles=vehicles,
        card_fees=fees,
        rent=rent,
    )


def _expected_rows(
    tenant_id: uuid.UUID, notice: Notice, data: _MonthData
) -> tuple[list[NoticeLine], list[str]]:
    """Every line a notice of this company would have today (parking, card fees AND office
    rent), transient. Out of sync used to leave office lines out, so every notice with a
    lease looked out of sync."""
    rows, missing = _computed_line_rows(
        tenant_id,
        notice.id,
        data.billing_month,
        data.rates,
        data.vehicles.get(notice.company_id, []),
        data.card_fees.get(notice.company_id, []),
        billing_vat=data.billing_vat,
        notice_number=notice.notice_number,
    )
    office_rows, _ = _office_line_rows(tenant_id, notice.id, data.rent.get(notice.company_id, []))
    return rows + office_rows, missing


def _line_source(line: NoticeLine) -> str | None:
    """What a line charges for, to match a stored line with one made from today's data: the
    parking allocation, the card replacement or the room lease (with the line type). None
    for a line added by hand."""
    if line.line_type == "allocation":
        allocation_id = (getattr(line, "details", None) or {}).get("allocation_id")
        return f"allocation:{allocation_id}" if allocation_id else None
    return f"{line.line_type}:{line.source_id}" if line.source_id is not None else None


def _plate_source(line: NoticeLine) -> str | None:
    """A parking line's plate as a source ("plate:59X210753"), from the start of its text
    ("59-X2 107.53 (owner) · space"). Matches the lines of notices made before lines kept
    their allocation (migration 0044), which `_line_source` cannot match."""
    if line.line_type != "allocation" or not line.description:
        return None
    head = line.description.split(" (")[0].split(" · ")[0]
    plate = "".join(ch for ch in head if ch.isalnum()).upper()
    return f"plate:{plate}" if plate else None


def _is_legacy_parking(line: NoticeLine) -> bool:
    """A parking line made before lines kept their allocation."""
    return line.line_type == "allocation" and _line_source(line) is None


def _plan_around_hand_edits(
    old_lines: list[NoticeLine], fresh_rows: list[NoticeLine], removed: set[str]
) -> list[tuple[str, NoticeLine]]:
    """The lines of a new version of a hand-edited notice (BeBee, 13 Dec 2026), in order:
    ("kept", line) for a line staff set or added by hand (`details["manual"]`), kept as it
    is, in the place of the line made today for the same allocation, card or lease;
    ("new", row) for every other line, made from today's data. What staff deleted
    (`removed`, `input_snapshot["removed_sources"]`) is not made again. Kept lines with no
    line made today come last: ("kept", line) for one added by hand, ("orphan", line) for
    one whose allocation, card or lease is gone today, still charged as staff set it (the
    Sync preview warns about it). A parking line made before lines kept their allocation is
    matched by its plate (`_plate_source`)."""
    kept = sorted(
        (line for line in old_lines if (getattr(line, "details", None) or {}).get("manual")),
        key=lambda line: (line.position is None, line.position or 0),
    )
    kept_by_source = {src: line for line in kept if (src := _line_source(line)) is not None}
    kept_by_plate = {
        src: line
        for line in kept
        if _is_legacy_parking(line) and (src := _plate_source(line)) is not None
    }
    plan: list[tuple[str, NoticeLine]] = []
    used: set[int] = set()
    for row in fresh_rows:
        src, plate = _line_source(row), _plate_source(row)
        match = kept_by_source.get(src) if src is not None else None
        if match is None and plate is not None:
            match = kept_by_plate.get(plate)
        if match is not None and id(match) not in used:
            plan.append(("kept", match))
            used.add(id(match))
        elif (src is None or src not in removed) and (plate is None or plate not in removed):
            plan.append(("new", row))
    for line in kept:
        if id(line) in used:
            continue
        sourced = _line_source(line) is not None or (
            _is_legacy_parking(line) and _plate_source(line) is not None
        )
        plan.append(("orphan" if sourced else "kept", line))
    return plan


def _target_lines(
    tenant_id: uuid.UUID, notice: Notice, old_lines: list[NoticeLine], data: "_MonthData"
) -> tuple[list[tuple[str, NoticeLine]], list[str]]:
    """What a notice's next version holds after Sync: today's lines, or, for a hand-edited
    notice, today's lines around staff's edits (`_plan_around_hand_edits`)."""
    fresh, missing = _expected_rows(tenant_id, notice, data)
    if not _hand_edited(notice):
        return [("new", row) for row in fresh], missing
    removed = set((notice.input_snapshot or {}).get("removed_sources") or [])
    return _plan_around_hand_edits(old_lines, fresh, removed), missing


def _copy_line(line: NoticeLine, notice_id: uuid.UUID, position: int) -> NoticeLine:
    """A copy of a line for another version of the notice, hand-set flag included."""
    return NoticeLine(
        tenant_id=line.tenant_id,
        notice_id=notice_id,
        line_type=line.line_type,
        vehicle_type=line.vehicle_type,
        billing_unit=line.billing_unit,
        description=line.description,
        source_id=line.source_id,
        details=dict(line.details or {}),
        position=position,
        amount=line.amount,
        vat_rate=line.vat_rate,
        vat_amount=line.vat_amount,
        total=line.total,
    )


def _money_keys(lines) -> list[tuple]:
    """What a notice charges, line by line, for Sync and Out of sync: kind, vehicle type,
    unit, what it charges for, amount, VAT rate and total. The wording is left out, so
    rewording a line (e.g. the card fee text, now bilingual) is not a difference."""
    return sorted(
        (
            line.line_type,
            line.vehicle_type or "",
            line.billing_unit or "",
            str(line.source_id or "") if line.line_type in OFFICE_LINE_TYPES else "",
            int(line.amount),
            Decimal(line.vat_rate).quantize(Decimal("0.0001")),
            int(line.total),
        )
        for line in lines
    )


def _snapshot_for_staff(snapshot: dict | None) -> dict:
    """A notice's snapshot for a correction staff make, or a notice staff edit: without
    "source": "sync", so Sync never takes it for one of its own and overwrites it."""
    return {k: v for k, v in (snapshot or {}).items() if k != "source"}


def _hand_edited(notice: Notice) -> bool:
    """Lines changed by hand (A2 edit, B1 manual correction): Sync keeps the lines staff
    set or added (`details["manual"]`) and makes the rest from today's data."""
    return bool((notice.input_snapshot or {}).get("manual_adjusted"))


def _preview_changes(
    old_lines: list[NoticeLine], plan: list[tuple[str, NoticeLine]]
) -> list[SyncPreviewChange]:
    """The lines a new version adds, drops or prices anew, compared with the old one by what
    each line charges for (`_line_source`, or the plate for older parking lines). Kept
    hand-set lines are not changes; one whose source is gone ("orphan") is listed, as it is
    still charged."""
    old_by_source = {src: line for line in old_lines if (src := _line_source(line)) is not None}
    old_by_plate = {
        src: line
        for line in old_lines
        if _is_legacy_parking(line) and (src := _plate_source(line)) is not None
    }
    in_plan = {id(line) for _, line in plan}
    changes: list[SyncPreviewChange] = []
    matched: set[int] = set()
    for kind, line in plan:
        if kind == "orphan":
            changes.append(
                SyncPreviewChange(
                    kind="orphan", description=line.description, after=int(line.total)
                )
            )
            continue
        if kind == "kept":
            continue
        src, plate = _line_source(line), _plate_source(line)
        old = old_by_source.get(src) if src is not None else None
        if old is None and plate is not None:
            old = old_by_plate.get(plate)
        if old is None:
            changes.append(
                SyncPreviewChange(kind="added", description=line.description, after=int(line.total))
            )
            continue
        matched.add(id(old))
        if int(old.total) != int(line.total):
            changes.append(
                SyncPreviewChange(
                    kind="changed",
                    description=line.description,
                    before=int(old.total),
                    after=int(line.total),
                )
            )
    for line in old_lines:
        if id(line) not in in_plan and id(line) not in matched:
            changes.append(
                SyncPreviewChange(
                    kind="removed", description=line.description, before=int(line.total)
                )
            )
    return changes


def sync_preview(session: Session, tenant_id: uuid.UUID, year: int, month: int) -> SyncPreview:
    """What `sync_month_from_parking` would change, notice by notice, without changing
    anything (BeBee, 13 Dec 2026): staff read it before they confirm the sync. A hand-edited
    notice's new version keeps staff's lines (`_target_lines`), and the preview says how
    many. Read-only."""
    import deeco.modules.directory.service as directory

    data = _month_data(session, tenant_id, year, month)
    in_force = {
        n.company_id: n
        for n in session.scalars(
            select(Notice).where(
                Notice.tenant_id == tenant_id,
                Notice.period_year == year,
                Notice.period_month == month,
                Notice.status.not_in(("proposed", "superseded")),
            )
        )
    }
    any_notice = set(
        session.scalars(
            select(Notice.company_id).where(
                Notice.tenant_id == tenant_id,
                Notice.period_year == year,
                Notice.period_month == month,
            )
        )
    )
    active = set(data.vehicles) | set(data.card_fees) | set(data.rent)
    company_ids = active | set(in_force)
    companies = directory.get_companies(session, tenant_id, company_ids)

    out: list[SyncPreviewNotice] = []
    skipped: list[str] = []
    for company_id in company_ids:
        name = companies[company_id].name if company_id in companies else str(company_id)
        notice = in_force.get(company_id)
        if notice is None:
            if company_id in any_notice:
                continue  # a correction is in progress; Sync makes no new notice
            draft = Notice(tenant_id=tenant_id, company_id=company_id, notice_number="")
            rows, missing = _expected_rows(tenant_id, draft, data)
            # A company whose only lines lack a rate still gets a held notice.
            if rows or missing:
                out.append(
                    SyncPreviewNotice(
                        company_name=name,
                        action="new_notice",
                        total_after=sum(int(r.total) for r in rows),
                        missing_rates=missing,
                        changes=_preview_changes([], [("new", r) for r in rows]),
                    )
                )
            continue
        if notice.status != "draft" and notice.status not in _LOCKED_STATUSES:
            continue
        old_lines = _ordered_lines(session, tenant_id, notice.id)
        plan, missing = _target_lines(tenant_id, notice, old_lines, data)
        same_as_notice = _money_keys([line for _, line in plan]) == _money_keys(old_lines)
        action = "update_draft"
        if notice.status == "draft":
            # Sync rebuilds only the drafts of companies with activity in the month.
            if company_id not in active or same_as_notice:
                continue
        else:
            correction = _pending_correction(session, tenant_id, notice)
            if correction is not None and (correction.input_snapshot or {}).get("source") != "sync":
                skipped.append(notice.notice_number)
                continue
            if same_as_notice:
                if correction is None:
                    continue
                # Today's data matches the notice again: Sync drops its own correction.
                out.append(
                    SyncPreviewNotice(
                        notice_id=notice.id,
                        notice_number=notice.notice_number,
                        company_name=name,
                        status=notice.status,
                        action="drop_correction",
                        hand_edited=_hand_edited(notice),
                        total_before=sum(int(x.total) for x in old_lines),
                        total_after=sum(int(x.total) for x in old_lines),
                    )
                )
                continue
            if correction is not None and _money_keys(
                _ordered_lines(session, tenant_id, correction.id)
            ) == _money_keys([line for _, line in plan]):
                continue  # its correction already says this
            action = "new_correction" if correction is None else "update_correction"
        out.append(
            SyncPreviewNotice(
                notice_id=notice.id,
                notice_number=notice.notice_number,
                company_name=name,
                status=notice.status,
                action=action,
                hand_edited=_hand_edited(notice),
                kept_hand_set=sum(1 for kind, _ in plan if kind != "new"),
                total_before=sum(int(x.total) for x in old_lines),
                total_after=sum(int(x.total) for _, x in plan),
                missing_rates=missing,
                changes=_preview_changes(old_lines, plan),
            )
        )
    out.sort(key=lambda n: (n.company_name.lower(), n.notice_number or ""))
    return SyncPreview(period_year=year, period_month=month, notices=out, skipped=sorted(skipped))


def sync_month_from_parking(
    session: Session,
    tenant_id: uuid.UUID,
    year: int,
    month: int,
    actor: str,
) -> SyncFromParkingResult:
    """Re-sync a whole month's notices to today's data (DC-61).

    Workflow overview:
      1. Drafts and newly-active companies are rebuilt by generate_notices (which skips
         approved/sent/corrected notices); a hand-edited draft is made again around
         staff's edits (`keep_hand_edits`).
      2. Each approved, sent or failed notice is compared with what it would charge today
         (parking, card fees and office rent): if it differs, a 'proposed' correction made
         from today's data is raised for accounting to approve (US-14).
         - A hand-edited notice's correction is made from its latest version: lines staff
           set or added by hand are kept, lines staff deleted stay out, the rest come from
           today's data (BeBee, 13 Dec 2026). `sync_preview` lists these changes first.
         - An open correction made by an earlier sync is re-filled, so running the sync
           twice does not pile up corrections. An open correction staff made or edited
           (B1, US-14 recheck, hand edits) is never overwritten (`skipped_manual`).

    A notice past draft is never changed in place. Flush only; the router commits once.
    """
    drafts = generate_notices(session, tenant_id, year, month, actor, keep_hand_edits=True)
    data = _month_data(session, tenant_id, year, month)

    locked = session.scalars(
        select(Notice)
        .where(
            Notice.tenant_id == tenant_id,
            Notice.period_year == year,
            Notice.period_month == month,
            Notice.status.in_(_LOCKED_STATUSES),
        )
        .order_by(Notice.notice_number)
    ).all()

    created = updated = unchanged = skipped = 0
    for notice in locked:
        old_lines = _ordered_lines(session, tenant_id, notice.id)
        original_keys = _money_keys(old_lines)

        correction = _pending_correction(session, tenant_id, notice)
        if correction is not None and (correction.input_snapshot or {}).get("source") != "sync":
            skipped += 1  # staff's own correction: leave it as they made it
            continue

        # The next version: today's lines, around staff's edits for a hand-edited notice.
        plan, missing = _target_lines(tenant_id, notice, old_lines, data)
        if _money_keys([line for _, line in plan]) == original_keys:
            if correction is not None:
                # Today's data matches the notice again: the sync's correction is not needed.
                for line in _ordered_lines(session, tenant_id, correction.id):
                    session.delete(line)
                session.delete(correction)
                session.flush()
            unchanged += 1
            continue

        newly_created = correction is None
        if correction is None:
            correction = Notice(
                tenant_id=tenant_id,
                company_id=notice.company_id,
                period_year=notice.period_year,
                period_month=notice.period_month,
                notice_number=_correction_number(session, tenant_id, notice),
                # 'proposed' so the period unique index lets it coexist with the original.
                status="proposed",
                email_to=notice.email_to,
                corrects_notice_id=notice.id,
                input_snapshot={"rates": data.snapshot_rates, "source": "sync"},
                proposed_by=actor,
                proposed_at=datetime.now(UTC),
                created_by=actor,
            )
            session.add(correction)
            session.flush()
        else:
            for line in _ordered_lines(session, tenant_id, correction.id):
                session.delete(line)
            session.flush()
        for position, (kind, line) in enumerate(plan):
            if kind != "new":
                session.add(_copy_line(line, correction.id, position))
            else:
                line.notice_id = correction.id
                line.position = position
                session.add(line)
        _, office = _office_line_rows(
            tenant_id, correction.id, data.rent.get(notice.company_id, [])
        )
        correction.input_snapshot = {
            "rates": data.snapshot_rates,
            "missing_rates": missing,
            "office": office,
            "source": "sync",
            # Made around staff's edits: once approved, the next Sync keeps them too.
            **({"manual_adjusted": True} if _hand_edited(notice) else {}),
            **(
                {"removed_sources": notice.input_snapshot["removed_sources"]}
                if (notice.input_snapshot or {}).get("removed_sources")
                else {}
            ),
        }
        session.flush()
        if newly_created:
            created += 1
        else:
            updated += 1
        audit.record(
            tenant_id=tenant_id,
            actor=actor,
            action="sync_notice_from_parking",
            entity="notice",
            entity_id=correction.id,
            changes={
                "corrects_notice_id": str(notice.id),
                "created" if newly_created else "updated": True,
            },
        )

    session.flush()
    return SyncFromParkingResult(
        period_year=year,
        period_month=month,
        drafts_synced=len(drafts),
        corrections_created=created,
        corrections_updated=updated,
        unchanged=unchanged,
        skipped_manual=skipped,
    )


def notices_out_of_sync(
    session: Session,
    tenant_id: uuid.UUID,
    year: int,
    month: int,
) -> list[uuid.UUID]:
    """Read-only: ids of approved, sent or failed notices that charge something other than
    today's data would (parking, card fees, office rent, rate cards and the billing VAT).

    Compares amounts, not wording (`_money_keys`), and includes office lines. A hand-edited
    notice is compared around staff's edits, as Sync makes its next version. Writes
    nothing. Drafts are excluded: they are rebuilt from current data on every load.
    """
    return _drift(session, tenant_id, year, month)[0]


def hand_edited_notices(
    session: Session, tenant_id: uuid.UUID, year: int, month: int
) -> list[uuid.UUID]:
    """Approved, sent or failed notices with hand-edited lines: Sync keeps those lines."""
    return _drift(session, tenant_id, year, month)[1]


def _drift(
    session: Session, tenant_id: uuid.UUID, year: int, month: int
) -> tuple[list[uuid.UUID], list[uuid.UUID]]:
    locked = session.scalars(
        select(Notice)
        .where(
            Notice.tenant_id == tenant_id,
            Notice.period_year == year,
            Notice.period_month == month,
            Notice.status.in_(_LOCKED_STATUSES),
        )
        .order_by(Notice.notice_number)
    ).all()
    if not locked:
        return [], []
    data = _month_data(session, tenant_id, year, month)
    out: list[uuid.UUID] = []
    manual: list[uuid.UUID] = []
    for notice in locked:
        if _hand_edited(notice):
            manual.append(notice.id)
        # Compared the way Sync builds the next version: around staff's edits for a
        # hand-edited notice (BeBee, 13 Dec 2026).
        old_lines = _ordered_lines(session, tenant_id, notice.id)
        plan, _ = _target_lines(tenant_id, notice, old_lines, data)
        if _money_keys([line for _, line in plan]) != _money_keys(old_lines):
            out.append(notice.id)
    return out, manual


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


class ResendFailed(BusinessRuleError):
    """A resend the mailbox did not deliver; its attempt is logged and must be committed."""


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

    notice = _get_notice(session, tenant_id, notice_id)
    if notice.status != "sent":
        raise BusinessRuleError(f"Only a sent notice can be resent; this one is {notice.status!r}.")
    _refuse_with_open_correction(session, tenant_id, notice)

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
    subject, body = _build_notice_email(detail, replaces=replaces, due_on=_issue_dates(notice)[1])
    attachments = notice_attachments(session, tenant_id, notice, detail.company_name)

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
        # The router commits before answering, so the failed attempt stays in the history.
        raise ResendFailed(f"Resend {n} failed: {result.status}")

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
