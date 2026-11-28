"""Pydantic schemas for the billing module (US-20, US-13, US-14)."""

import uuid
from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel


class CalculatedLine(BaseModel):
    """Typed result of calculate_line; holds amount, vat_amount and total."""

    amount: Decimal
    vat_amount: Decimal
    total: Decimal


# ---------------------------------------------------------------------------
# Rate cards
# ---------------------------------------------------------------------------


class RateCardRead(BaseModel):
    """One rate card row: the base monthly rate for a vehicle type and billing unit."""

    id: uuid.UUID
    vehicle_type: str
    billing_unit: str
    # Base charge before VAT, in VND.
    amount: Decimal


class RateCardUpsert(BaseModel):
    """Create or replace the rate for one vehicle-type / billing-unit pair."""

    vehicle_type: str
    billing_unit: str
    # Base charge before VAT, in VND (must be a positive integer for VND).
    amount: Decimal


# ---------------------------------------------------------------------------
# Notice lines
# ---------------------------------------------------------------------------


class NoticeLineRead(BaseModel):
    """One line on a payment notice."""

    id: uuid.UUID
    # 'allocation' for monthly parking fees; 'card_fee' for lost/damaged card charges.
    line_type: str
    vehicle_type: str | None
    billing_unit: str | None
    description: str | None
    amount: Decimal
    vat_rate: Decimal
    vat_amount: Decimal
    total: Decimal


# ---------------------------------------------------------------------------
# Notices
# ---------------------------------------------------------------------------


class NoticeRead(BaseModel):
    """Summary row for the notice list view."""

    id: uuid.UUID
    company_id: uuid.UUID | None
    period_year: int
    period_month: int
    notice_number: str | None
    status: str
    approved_by: str | None
    approved_at: datetime | None
    sent_at: datetime | None
    failed_reason: str | None
    email_to: str | None
    corrects_notice_id: uuid.UUID | None
    created_at: datetime
    # US-14: who proposed a correction, and the notice that replaced this one ("Replaced
    # by ..."), set once accounting approved that correction.
    proposed_by: str | None = None
    proposed_at: datetime | None = None
    replaced_by_notice_id: uuid.UUID | None = None
    replaced_by_notice_number: str | None = None
    # US-20 list view: the company's name, how many lines and the total with VAT.
    company_name: str | None = None
    line_count: int = 0
    total: Decimal = Decimal(0)
    # Rate cards that were missing when the lines were made ("car_full_month"). A notice
    # with any is held: it cannot be approved until the rate is set and notices are made
    # again for the month.
    missing_rates: list[str] = []


class NoticeDetail(NoticeRead):
    """Full notice with its lines, used for the detail view and recheck (US-13)."""

    lines: list[NoticeLineRead]
    # The snapshot stored at generation time; shape: {"rates": {key: "amount"}}.
    input_snapshot: dict


# ---------------------------------------------------------------------------
# Notice generate / approve / send
# ---------------------------------------------------------------------------


class GenerateNoticesRequest(BaseModel):
    """Ask the system to generate draft notices for one billing period."""

    period_year: int
    period_month: int


class SendReadyRequest(BaseModel):
    """Approve and send every ready notice of one billing period (US-20)."""

    period_year: int
    period_month: int


class SendQuota(BaseModel):
    """How many notices may still be sent: billing's share of the mailbox's daily limit,
    counted over the last 24 hours."""

    limit: int
    sent_last_24h: int
    remaining: int


class SendReadyResult(BaseModel):
    """What "Approve and send all ready" did."""

    sent: list["NoticeRead"]
    failed: list["NoticeRead"]
    # Not sent this time: drafts without an email address, held notices (a missing rate),
    # and ready notices over the daily limit.
    no_email: int
    held: int
    left_over: int
    # Why sending stopped early, when it did (the daily limit, or Gmail refusing).
    stopped_reason: str | None
    quota: SendQuota


class ApproveNoticeRequest(BaseModel):
    """Approve a draft notice so it can be sent."""

    # Optional override: if the company email stored on the notice is wrong, set it here.
    email_to: str | None = None


# ---------------------------------------------------------------------------
# Recheck result (US-13)
# ---------------------------------------------------------------------------


class RecheckLineComparison(BaseModel):
    """Difference between a stored notice line and its recomputed value."""

    line_id: uuid.UUID
    line_type: str
    vehicle_type: str | None
    billing_unit: str | None
    description: str | None
    # Stored amounts.
    stored_amount: Decimal
    stored_vat_amount: Decimal
    stored_total: Decimal
    # Recomputed amounts using the same snapshot rates.
    computed_amount: Decimal
    computed_vat_amount: Decimal
    computed_total: Decimal
    # True when stored and computed totals match exactly.
    matches: bool


class RecheckResult(BaseModel):
    """Result of rechecking a disputed notice (US-13).

    outcome:
      'correct'  — all lines recompute to the same totals.
      'mismatch' — at least one line differs; differing_lines lists them.
      'cannot_tell' — the snapshot is missing or incomplete; escalate to accounting.
    """

    notice_id: uuid.UUID
    outcome: str  # 'correct' | 'mismatch' | 'cannot_tell'
    cannot_tell_reason: str | None = None
    lines: list[RecheckLineComparison] = []
    differing_lines: list[RecheckLineComparison] = []


# ---------------------------------------------------------------------------
# Corrections (US-14)
# ---------------------------------------------------------------------------


class ReplyDraft(BaseModel):
    """The reply to the customer's dispute, built in code from the correction's amounts."""

    language: str  # 'vi' | 'en'
    subject: str
    body: str


class CorrectionRead(BaseModel):
    """A corrected notice next to the notice it replaces, for the Fee check screen."""

    correction: NoticeDetail
    original: NoticeRead
    # Whole-notice totals with VAT, and new minus old (negative is a credit).
    old_total: Decimal
    new_total: Decimal
    difference: Decimal
    # True when the person who proposed it may not approve it (second approver rule).
    needs_second_approver: bool
    # The dispute reply, the customer's language first.
    reply_drafts: list[ReplyDraft]
