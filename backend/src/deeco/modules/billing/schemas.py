"""Pydantic schemas for the billing module (US-20, US-13, US-14)."""

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, EmailStr, Field, field_validator, model_validator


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

    vehicle_type: Literal["car", "scooter"]
    billing_unit: Literal["full_month", "half_month"]
    amount: Decimal = Field(gt=0, le=Decimal("9999999999"))

    @field_validator("amount")
    @classmethod
    def amount_must_be_whole_vnd(cls, v: Decimal) -> Decimal:
        if v != v.to_integral_value():
            raise ValueError("VND amounts must be whole numbers")
        return v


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
    # The room lease (office lines) or card replacement (card fees) the line charges for.
    source_id: uuid.UUID | None = None
    # What the line was made from, frozen with the notice (plates, owner, card, dates);
    # {"manual": true} on a line staff added or changed by hand. None on older lines.
    details: dict | None = None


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
    # Admin-ops (DC-61 notice-admin-ops):
    # issue_date: the date the notice was sent (None if not sent yet).
    # due_date:   issue_date + 9 days (10-day inclusive window); None if not sent.
    issue_date: date | None = None
    due_date: date | None = None
    # Date the customer's payment was recorded; None if unpaid (C1).
    paid_at: date | None = None
    # True when lines were manually adjusted via PUT /notices/{id}/lines (A2).
    manually_adjusted: bool = False
    # Sent, not paid, and past the due date (Vietnam date).
    overdue: bool = False
    # Set on a correction (US-14 / B1): the notice it replaces, its total and paid date, so
    # staff see the difference and whether the customer already paid the old amount.
    replaces_notice_number: str | None = None
    replaces_total: Decimal | None = None
    replaces_paid_at: date | None = None
    # Set on a notice an approved correction replaced while that correction is not sent
    # yet: the customer still holds this notice until it goes out.
    replacement_sent: bool | None = None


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
    # Approved notices left out because a correction of them waits for approval.
    awaiting_correction: int = 0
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
    # Full or half month worked out again from the line's frozen dates (when it has them).
    computed_billing_unit: str | None = None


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


# ---------------------------------------------------------------------------
# Escalation to accounting (US-15)
# ---------------------------------------------------------------------------


class EscalateInput(BaseModel):
    """Staff send the holding reply and ask accounting. `idempotency_key` is made once per
    screen, so a double click or a retry sends one reply."""

    request_id: uuid.UUID
    idempotency_key: str = Field(min_length=8, max_length=100)


EscalationOutcome = Literal["mismatch", "notice_correct", "handed_back"]


class EscalationOutcomeInput(BaseModel):
    """Accounting's outcome. The note is required to hand back, optional otherwise."""

    outcome: EscalationOutcome
    note: str | None = Field(default=None, max_length=1000)


class EscalationRead(BaseModel):
    """A dispute sent to accounting, with the holding reply in both languages (the
    request's language first) for the Fee check screen."""

    id: uuid.UUID
    request_id: uuid.UUID
    notice_id: uuid.UUID
    # 'open' until accounting sets the outcome: 'mismatch', 'notice_correct', 'handed_back'.
    status: str
    recheck_reason: str | None
    outcome_note: str | None
    resolved_by: str | None
    resolved_at: datetime | None
    created_by: str
    created_at: datetime


class HoldingReplyRead(BaseModel):
    """The holding reply staff send before asking accounting, in both languages, the
    request's language first. It states no amount and no judgment on the notice."""

    reply_drafts: list[ReplyDraft]
    # Who accounting are: the configured addresses (for the screen's "Accounting are told").
    accounting_configured: bool


# ---------------------------------------------------------------------------
# Notice admin-ops (DC-61 notice-admin-ops)
# ---------------------------------------------------------------------------


class EditNoticeLineItem(BaseModel):
    """One line being created, updated or deleted in PUT /notices/{id}/lines (A2).

    If `id` is given, the existing line is updated or deleted; without it a new line is
    added. `delete=True` removes the line. `vat_percent` is the VAT rate as a whole number
    (e.g. 10 for 10%); if omitted it defaults to `billing_vat_percent`. The VAT amount and
    total are computed from `amount` and this rate (rounded half-up).
    """

    id: uuid.UUID | None = None
    # 'other' is a charge that is none of the others (e.g. a one-off service). A new line
    # without one is a parking line; an edited line without one keeps its kind, vehicle type
    # and unit.
    line_type: (
        Literal["allocation", "card_fee", "office_rent", "office_service", "other"] | None
    ) = None
    # Required on an allocation (parking) line, not allowed on any other.
    vehicle_type: Literal["car", "scooter"] | None = None
    billing_unit: Literal["full_month", "half_month"] | None = None
    description: str | None = Field(default=None, max_length=500)
    # Whole VND, not negative (a notice has no credit lines; correct the amount instead).
    amount: int = Field(ge=0, le=10_000_000_000)
    vat_percent: int | None = Field(default=None, ge=0, le=99)
    delete: bool = False

    @model_validator(mode="after")
    def _kind_fits(self) -> "EditNoticeLineItem":
        if self.delete:
            return self
        if self.id is not None and self.line_type is None:
            if self.vehicle_type is not None or self.billing_unit is not None:
                raise ValueError("Give the line type with a vehicle type or billing unit.")
            return self  # kind kept from the stored line
        self.line_type = self.line_type or "allocation"
        if self.line_type == "allocation":
            if self.vehicle_type is None or self.billing_unit is None:
                raise ValueError("A parking line needs a vehicle type and a billing unit.")
        elif self.vehicle_type is not None or self.billing_unit is not None:
            raise ValueError("Only a parking line has a vehicle type and a billing unit.")
        if self.id is None and not (self.description or "").strip():
            raise ValueError("A new line needs a description.")
        return self


class EditNoticeLinesRequest(BaseModel):
    """Body for PUT /notices/{id}/lines (A2)."""

    lines: list[EditNoticeLineItem] = Field(min_length=1)


class PaidRequest(BaseModel):
    """Body for POST /notices/{id}/paid (C1)."""

    paid_on: date


class ResendRequest(BaseModel):
    """Body for POST /notices/{id}/resend (admin-ops).

    `to`: override recipient list for this resend only; if omitted the stored email_to
    is used. The stored email_to is never overwritten by a resend.
    """

    to: list[EmailStr] | None = Field(default=None, min_length=1, max_length=20)


class NoticeSendRecord(BaseModel):
    """One entry in the notice send history, returned by GET /notices/{id}/sends."""

    to: list[str]
    sent_at: datetime
    actor: str
    status: str  # 'sent' | 'failed'
    kind: str  # 'original' | 'resend'


class SyncFromParkingResult(BaseModel):
    """What "Sync from parking" did to one month's notices (DC-61).

    Draft notices are rebuilt from today's parking data; a sent or approved notice that no
    longer matches parking gets a 'proposed' correction for staff to review and accounting
    to approve (US-14), rather than being changed silently.
    """

    period_year: int
    period_month: int
    # Draft notices created or rebuilt from parking (a hand-edited one keeps staff's lines).
    drafts_synced: int
    # Sent/approved notices that now differ from parking and got a new proposed correction.
    corrections_created: int
    # Open corrections re-filled from parking (a repeat sync does not pile up corrections).
    corrections_updated: int
    # Sent/approved notices that still match parking exactly; left untouched.
    unchanged: int
    # Hand-edited notices, and open corrections staff made, left alone (not compared).
    skipped_manual: int = 0


class SyncPreviewChange(BaseModel):
    """One line Sync would add, drop or price anew (amounts include VAT). "orphan": a line
    staff set by hand whose vehicle, card or lease is gone, still charged as they set it."""

    kind: Literal["added", "removed", "changed", "orphan"]
    description: str
    before: int | None = None
    after: int | None = None


class SyncPreviewNotice(BaseModel):
    """What Sync would do to one company's notice (BeBee, 13 Dec 2026).

    action: "update_draft" (the draft changes in place), "new_correction" or
    "update_correction" (a sent or approved notice gets a correction to approve),
    "new_notice" (a company with no notice yet), "drop_correction" (today's data matches
    the notice again, so Sync removes the correction it made earlier).
    """

    notice_id: uuid.UUID | None = None
    notice_number: str | None = None
    company_name: str
    status: str | None = None
    action: Literal[
        "update_draft", "new_correction", "update_correction", "new_notice", "drop_correction"
    ]
    hand_edited: bool = False
    # Lines staff set or added by hand that the new version keeps as they are.
    kept_hand_set: int = 0
    total_before: int = 0
    total_after: int = 0
    # Rate cards that are missing: those lines are left out and the notice is held.
    missing_rates: list[str] = []
    changes: list[SyncPreviewChange] = []


class SyncPreview(BaseModel):
    """What "Sync from parking" would change in a month, read before it runs."""

    period_year: int
    period_month: int
    notices: list[SyncPreviewNotice]
    # Notices Sync leaves alone: a correction staff made is open on them.
    skipped: list[str] = []


class NoticeDriftResult(BaseModel):
    """Which sent/approved notices of a month no longer match current data (DC-61).

    "Out of sync" means a stored notice's lines differ from a fresh recompute (parking, rate
    cards or the billing VAT changed since it was sent). The notices list flags these so staff
    know when to Sync from parking. Drafts are never listed: they rebuild on every load.
    """

    out_of_sync: list[uuid.UUID]
    # Approved/sent/failed notices with hand-edited lines (also listed in out_of_sync when
    # Sync would make a new version around staff's edits).
    hand_edited: list[uuid.UUID] = []


# ---------------------------------------------------------------------------
# Billing settings (VAT percent, editable per tenant)
# ---------------------------------------------------------------------------


class BillingSettingsRead(BaseModel):
    """Current billing settings for the tenant."""

    # VAT rate applied to parking allocation fees, as a whole percent (e.g. 10 for 10%).
    vat_percent: int


class BillingSettingsUpsert(BaseModel):
    """Body for PUT /billing/settings. Sets the VAT percent for this tenant."""

    vat_percent: int = Field(ge=0, le=100)
