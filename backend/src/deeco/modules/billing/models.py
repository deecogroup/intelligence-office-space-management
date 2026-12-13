"""Billing data model: rate cards, payment notices, notice lines and one-off fees.

Every table uses TenantRow so each tenant's billing data is isolated by row-level security.
Enum-like columns are stored as Text with a CheckConstraint (same pattern as parking).
"""

import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    JSON,
    BigInteger,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from deeco.core.database import Base
from deeco.core.tenancy import TenantRow

# Allowed values for the vehicle_type column across billing tables.
VEHICLE_TYPES = ("car", "scooter")

# Allowed values for the billing_unit column: charges are always full or half month.
BILLING_UNITS = ("full_month", "half_month")

# Allowed values for the one_off_fee_type column.
ONE_OFF_FEE_TYPES = ("lost_card",)

# Allowed values for notice status. Monthly run: draft → approved → sent | failed.
# Correction (US-14): proposed → approved → sent | failed, and the notice it corrects
# becomes superseded (kept, never deleted).
NOTICE_STATUSES = ("draft", "proposed", "approved", "sent", "failed", "superseded")

# Statuses that are not the company's notice in force for the month (migration 0024).
NOT_IN_FORCE = "status NOT IN ('proposed', 'superseded')"

# Allowed values for notice line type.
# DC-78: office rent and service charge from Office spaces' room leases.
# "other": a charge staff add by hand that is none of the above (migration 0045).
LINE_TYPES = ("allocation", "card_fee", "office_rent", "office_service", "other")
OFFICE_LINE_TYPES = ("office_rent", "office_service")

# What kind of line it is decides which of vehicle_type / billing_unit it has (migration 0045).
LINE_KIND = (
    "(line_type = 'allocation' AND vehicle_type IN ('car', 'scooter') "
    "AND billing_unit IN ('full_month', 'half_month')) "
    "OR (line_type <> 'allocation' AND vehicle_type IS NULL AND billing_unit IS NULL)"
)


def _in(column: str, values: tuple[str, ...]) -> str:
    """Build an IN check expression, e.g. `vehicle_type IN ('car', 'scooter')`."""
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


class RateCard(TenantRow, Base):
    """Monthly parking rate for one vehicle type and billing unit (full or half month).

    One rate per (tenant, vehicle_type, billing_unit) combination enforced by a
    unique constraint. Amount is the base charge before VAT, stored in VND.
    """

    __tablename__ = "billing_rate_cards"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_billing_rate_cards_tenant_id_id"),
        # Each tenant has exactly one rate per vehicle-type / billing-unit pair.
        UniqueConstraint(
            "tenant_id",
            "vehicle_type",
            "billing_unit",
            name="uq_billing_rate_cards_tenant_id_vehicle_type_billing_unit",
        ),
        CheckConstraint(_in("vehicle_type", VEHICLE_TYPES), name="vehicle_type"),
        CheckConstraint(_in("billing_unit", BILLING_UNITS), name="billing_unit"),
        # Amount must be positive.
        CheckConstraint("amount > 0", name="amount_positive"),
    )

    # Base charge before VAT, in whole VND (e.g. 250000 for a full-month scooter).
    # VND has no sub-unit, so money amounts are integers; BigInteger covers large sums.
    vehicle_type: Mapped[str] = mapped_column(Text)
    billing_unit: Mapped[str] = mapped_column(Text)
    amount: Mapped[int] = mapped_column(BigInteger)


class Notice(TenantRow, Base):
    """A monthly payment notice issued to one company for one billing period.

    input_snapshot stores the rate card values used at generation time so the
    notice amounts can be recomputed exactly even if rates change later (US-13).

    corrects_notice_id links a correction to the notice it supersedes (US-14).
    """

    __tablename__ = "billing_notices"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_billing_notices_tenant_id_id"),
        # One notice in force per company per billing period per tenant; a proposed
        # correction and a superseded notice do not count (migration 0024). Stored as a
        # unique index (not a named constraint) for SQLite compatibility.
        Index(
            "uq_billing_notices_tenant_company_period",
            "tenant_id",
            "company_id",
            "period_year",
            "period_month",
            unique=True,
            postgresql_where=text(NOT_IN_FORCE),
            sqlite_where=text(NOT_IN_FORCE),
        ),
        # Notice numbers are unique per tenant (migration 0045).
        Index(
            "uq_billing_notices_tenant_id_notice_number",
            "tenant_id",
            "notice_number",
            unique=True,
            postgresql_where=text("notice_number IS NOT NULL"),
            sqlite_where=text("notice_number IS NOT NULL"),
        ),
        # At most one open (proposed) correction per notice (US-14).
        Index(
            "uq_billing_notices_open_correction",
            "tenant_id",
            "corrects_notice_id",
            unique=True,
            postgresql_where=text("status = 'proposed'"),
            sqlite_where=text("status = 'proposed'"),
        ),
        # A corrected notice must point at a notice belonging to the same tenant.
        ForeignKeyConstraint(
            ["tenant_id", "corrects_notice_id"],
            ["billing_notices.tenant_id", "billing_notices.id"],
            name="fk_billing_notices_corrects_notice_billing_notices",
            ondelete="RESTRICT",
        ),
        CheckConstraint("period_month BETWEEN 1 AND 12", name="period_month_range"),
        CheckConstraint("period_year BETWEEN 2000 AND 9999", name="period_year_range"),
        CheckConstraint(_in("status", NOTICE_STATUSES), name="ck_billing_notices_status"),
    )

    # Billing month (1–12) and year this notice covers.
    period_month: Mapped[int] = mapped_column(Integer)
    period_year: Mapped[int] = mapped_column(Integer)

    # Company this notice is for.
    company_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)

    # Human-readable reference, e.g. BEE-2026-11-003. Sequential per tenant per month.
    notice_number: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Lifecycle status: draft → approved → sent | failed.
    status: Mapped[str] = mapped_column(Text, default="draft")

    # Staff user id who approved this notice; set when status moves to 'approved'.
    approved_by: Mapped[str | None] = mapped_column(Text, nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # Delivery tracking: set when the email is sent successfully or fails.
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    failed_reason: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Email address the notice was delivered to (snapshot so it survives company email changes).
    email_to: Mapped[str | None] = mapped_column(Text, nullable=True)

    # UUID of the earlier notice this one corrects; NULL if original.
    corrects_notice_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)

    # Staff user id and time a correction was proposed (US-14); NULL for monthly notices.
    proposed_by: Mapped[str | None] = mapped_column(Text, nullable=True)
    proposed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # Invoice date and due date (Vietnam dates), set once when the notice is first sent and
    # never rebuilt, so a resend or reprint shows the same dates (migration 0045).
    issued_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    due_on: Mapped[date | None] = mapped_column(Date, nullable=True)

    # Date when the customer marked this notice as paid (C1); NULL if unpaid.
    paid_at: Mapped[date | None] = mapped_column(Date, nullable=True)

    # JSON snapshot of the rate card amounts used when the notice was generated.
    # Shape: {"rates": {"scooter_full_month": "250000.00", "car_full_month": "1200000.00", ...}}
    # The car figure is a placeholder used in demos and tests, not a confirmed rate (ask Vy Phan).
    input_snapshot: Mapped[dict] = mapped_column(JSON, nullable=False)

    # Convenience back-reference to the lines that make up this notice.
    lines: Mapped[list["NoticeLine"]] = relationship("NoticeLine", back_populates="notice")


class NoticeLine(TenantRow, Base):
    """One line on a billing notice.

    line_type distinguishes monthly allocation charges ('allocation') from one-off
    card-replacement fees ('card_fee') and office rent and service charge ('office_rent',
    'office_service', DC-78). All but allocation lines leave vehicle_type and billing_unit
    NULL and use description to explain the charge.

    amount, vat_amount and total are stored as whole VND (BigInteger); VND has no sub-unit.
    vat_rate is stored per line so historical lines are self-contained.
    """

    __tablename__ = "billing_notice_lines"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_billing_notice_lines_tenant_id_id"),
        # Line must belong to a notice of the same tenant.
        ForeignKeyConstraint(
            ["tenant_id", "notice_id"],
            ["billing_notices.tenant_id", "billing_notices.id"],
            name="fk_billing_notice_lines_notice_billing_notices",
            ondelete="RESTRICT",
        ),
        CheckConstraint(_in("line_type", LINE_TYPES), name="ck_billing_notice_lines_line_type"),
        # An allocation line has a vehicle type and a billing unit; any other line has neither
        # (migration 0045, which replaced two overlapping pairs of checks that let NULL through).
        CheckConstraint(LINE_KIND, name="line_kind"),
        CheckConstraint("amount >= 0", name="amount_non_negative"),
        CheckConstraint("vat_amount >= 0", name="vat_amount_non_negative"),
        CheckConstraint("total >= 0", name="total_non_negative"),
        CheckConstraint("vat_rate >= 0 AND vat_rate < 1", name="vat_rate_range"),
    )

    # Parent notice UUID.
    notice_id: Mapped[uuid.UUID] = mapped_column(nullable=False)

    # 'allocation' for monthly parking charges; 'card_fee' for lost/damaged card fees.
    line_type: Mapped[str] = mapped_column(Text, default="allocation")

    # NULL for card_fee lines.
    vehicle_type: Mapped[str | None] = mapped_column(Text, nullable=True)
    billing_unit: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Human-readable label for card_fee lines (e.g. "Lost card: ABC-123 → XYZ-456").
    description: Mapped[str | None] = mapped_column(Text, nullable=True)

    # DC-78: the room lease an office line charges for (Office spaces); NULL otherwise.
    source_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)

    # What the line was made from, frozen with the notice (migration 0045): for an allocation
    # line the plates, owner, brand, card, space and dates; for a card fee the old and new card;
    # {"manual": true} on a line staff added or changed by hand. NULL on lines made before.
    details: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    # Order of the line on its notice (lines of one notice share one created_at).
    position: Mapped[int | None] = mapped_column(Integer, nullable=True)

    # Base charge before VAT (Thành tiền), in whole VND.
    amount: Mapped[int] = mapped_column(BigInteger)

    # VAT fraction stored per line (e.g. 0.1000 for 10%). A rate, not money: keeps decimals.
    vat_rate: Mapped[Decimal] = mapped_column(Numeric(5, 4))

    # Computed VAT amount (Thuế 10%), in whole VND (rounded half-up per line).
    vat_amount: Mapped[int] = mapped_column(BigInteger)

    # Total charge including VAT (Tổng cộng), in whole VND.
    total: Mapped[int] = mapped_column(BigInteger)

    # Parent notice; used by Notice.lines back-reference.
    notice: Mapped["Notice"] = relationship("Notice", back_populates="lines")


class OneOffFee(TenantRow, Base):
    """A one-time fee that can appear on a notice, e.g. lost or damaged card (120,000 VND).

    amount is the fee value before VAT; VAT is applied by calculate_line when
    the fee is added to a notice line.
    """

    __tablename__ = "billing_one_off_fees"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_billing_one_off_fees_tenant_id_id"),
        CheckConstraint(_in("fee_type", ONE_OFF_FEE_TYPES), name="fee_type"),
        # Fee amount must be positive.
        CheckConstraint("amount > 0", name="amount_positive"),
    )

    # Category of the fee; currently only 'lost_card' is defined.
    fee_type: Mapped[str] = mapped_column(Text)

    # Fee amount before VAT, in whole VND (e.g. 120000 for a lost card).
    amount: Mapped[int] = mapped_column(BigInteger)

    # Human-readable description stored with the fee for auditability.
    description: Mapped[str] = mapped_column(Text)

    # Timestamp from TenantRow (created_at) records when this fee entry was created.


# Accounting's outcome of an escalated dispute (US-15); `open` until they set it.
ESCALATION_STATUSES = ("open", "mismatch", "notice_correct", "handed_back")


class DisputeEscalation(TenantRow, Base):
    """A fee dispute the recheck cannot settle, sent to accounting (US-15, migration 0026).

    `request_id` is the Channels request (a plain uuid: Channels owns it). The request is
    assigned to accounting while the row is `open`; accounting's outcome closes it.
    """

    __tablename__ = "billing_dispute_escalations"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_billing_dispute_escalations_tenant_id_id"),
        ForeignKeyConstraint(
            ["tenant_id", "notice_id"],
            ["billing_notices.tenant_id", "billing_notices.id"],
            ondelete="RESTRICT",
        ),
        CheckConstraint(_in("status", ESCALATION_STATUSES), name="status"),
        CheckConstraint("(status = 'open') = (resolved_at IS NULL)", name="resolved"),
        Index("ix_billing_dispute_escalations_tenant_id_notice_id", "tenant_id", "notice_id"),
        # At most one open escalation per request and notice: asking twice returns it.
        Index(
            "uq_billing_dispute_escalations_open",
            "tenant_id",
            "request_id",
            "notice_id",
            unique=True,
            postgresql_where=text("status = 'open'"),
            sqlite_where=text("status = 'open'"),
        ),
    )

    request_id: Mapped[uuid.UUID] = mapped_column()
    notice_id: Mapped[uuid.UUID] = mapped_column()
    status: Mapped[str] = mapped_column(Text, server_default="open")
    # Why the recheck could not tell, as it said when the dispute was sent.
    recheck_reason: Mapped[str | None] = mapped_column(Text)
    # Accounting's note with the outcome (required to hand back).
    outcome_note: Mapped[str | None] = mapped_column(Text)
    resolved_by: Mapped[str | None] = mapped_column(Text)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class BillingSettings(TenantRow, Base):
    """Per-tenant billing configuration (one row per tenant).

    vat_percent is the VAT rate applied to parking allocation fees, as an integer
    percent (0-100, e.g. 10 for 10%). When no row exists the env-configured
    BILLING_VAT_PERCENT is used as the fallback. Card-replacement fees keep
    Parking's own VAT rate and are not affected by this setting.
    """

    __tablename__ = "billing_settings"
    __table_args__ = (
        # Only one settings row per tenant.
        UniqueConstraint("tenant_id", "id", name="uq_billing_settings_tenant_id_id"),
        UniqueConstraint("tenant_id", name="uq_billing_settings_tenant_id"),
        CheckConstraint(
            "vat_percent >= 0 AND vat_percent <= 100",
            name="ck_billing_settings_vat_percent",
        ),
    )

    # VAT rate for parking allocation fees, in whole percent (e.g. 10 for 10%).
    vat_percent: Mapped[int] = mapped_column(Integer)


# Send kinds: original send and each resend.
NOTICE_SEND_KINDS = ("original", "resend")
# Send outcomes logged in billing_notice_sends.
NOTICE_SEND_STATUSES = ("sent", "failed")


class NoticeSend(TenantRow, Base):
    """Log of every send (original + resends) of a billing notice (admin-ops DC-61).

    `created_by` = actor (staff user id or 'system').
    `created_at` = when the row was inserted (≈ send time).
    to_addresses is the list of recipient addresses for that specific send.
    kind: 'original' for the first send, 'resend' for subsequent ones.
    status: 'sent' or 'failed'.
    """

    __tablename__ = "billing_notice_sends"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_billing_notice_sends_tenant_id_id"),
        ForeignKeyConstraint(
            ["tenant_id", "notice_id"],
            ["billing_notices.tenant_id", "billing_notices.id"],
            name="fk_billing_notice_sends_notice",
            ondelete="CASCADE",
        ),
        Index("ix_billing_notice_sends_tenant_notice", "tenant_id", "notice_id"),
        CheckConstraint(_in("kind", NOTICE_SEND_KINDS), name="ck_billing_notice_sends_kind"),
        CheckConstraint(_in("status", NOTICE_SEND_STATUSES), name="ck_billing_notice_sends_status"),
    )

    notice_id: Mapped[uuid.UUID] = mapped_column()
    # Recipients for this specific send, as a JSON list of address strings.
    to_addresses: Mapped[list] = mapped_column(JSON)
    # 'original' for the initial notice.send, 'resend' for POST /resend calls.
    kind: Mapped[str] = mapped_column(Text)
    # 'sent' when the email left; 'failed' when it did not.
    status: Mapped[str] = mapped_column(Text)
