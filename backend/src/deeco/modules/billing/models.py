"""Billing data model: rate cards, payment notices, notice lines and one-off fees.

Every table uses TenantRow so each tenant's billing data is isolated by row-level security.
Enum-like columns are stored as Text with a CheckConstraint (same pattern as parking).
"""

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Integer,
    JSON,
    Numeric,
    Text,
    UniqueConstraint,
    func,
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
            "tenant_id", "vehicle_type", "billing_unit",
            name="uq_billing_rate_cards_tenant_id_vehicle_type_billing_unit",
        ),
        CheckConstraint(_in("vehicle_type", VEHICLE_TYPES), name="vehicle_type"),
        CheckConstraint(_in("billing_unit", BILLING_UNITS), name="billing_unit"),
        # Amount must be positive.
        CheckConstraint("amount > 0", name="amount_positive"),
    )

    # Base charge before VAT, in VND (e.g. 250000.00 for a full-month scooter).
    vehicle_type: Mapped[str] = mapped_column(Text)
    billing_unit: Mapped[str] = mapped_column(Text)
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))


class Notice(TenantRow, Base):
    """A monthly payment notice issued to a tenant for a billing period.

    input_snapshot stores the rate card values used at the time the notice was
    created, so the notice remains accurate even if rates change later.

    corrects_notice_id links this notice to the one it replaces when a correction
    is issued; NULL means this notice is not a correction.
    """

    __tablename__ = "billing_notices"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_billing_notices_tenant_id_id"),
        # A corrected notice must point at a notice belonging to the same tenant.
        ForeignKeyConstraint(
            ["tenant_id", "corrects_notice_id"],
            ["billing_notices.tenant_id", "billing_notices.id"],
            name="fk_billing_notices_corrects_notice_billing_notices",
            ondelete="RESTRICT",
        ),
        # period_month must be 1–12.
        CheckConstraint("period_month BETWEEN 1 AND 12", name="period_month_range"),
        # period_year must be a plausible calendar year.
        CheckConstraint("period_year BETWEEN 2000 AND 9999", name="period_year_range"),
    )

    # Billing month (1–12) and year this notice covers.
    period_month: Mapped[int] = mapped_column(Integer)
    period_year: Mapped[int] = mapped_column(Integer)

    # UUID of the earlier notice this one corrects; NULL if original.
    corrects_notice_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)

    # JSON snapshot of the rate card amounts used when the notice was generated.
    # Shape: {"rates": {"car_full_month": "500000.00", "scooter_full_month": "250000.00", ...}}
    input_snapshot: Mapped[dict] = mapped_column(JSON, nullable=False)

    # Convenience back-reference to the lines that make up this notice.
    lines: Mapped[list["NoticeLine"]] = relationship("NoticeLine", back_populates="notice")


class NoticeLine(TenantRow, Base):
    """One line on a billing notice: vehicle, billing unit, amount, VAT and total.

    amount, vat_amount and total are always stored with 2 decimal places (VND).
    vat_rate is stored on each line so historical lines are self-contained even if
    the VAT rate changes in the future.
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
        CheckConstraint(_in("vehicle_type", VEHICLE_TYPES), name="vehicle_type"),
        CheckConstraint(_in("billing_unit", BILLING_UNITS), name="billing_unit"),
        # Amounts must be non-negative (a zero-amount line is unusual but valid).
        CheckConstraint("amount >= 0", name="amount_non_negative"),
        CheckConstraint("vat_amount >= 0", name="vat_amount_non_negative"),
        CheckConstraint("total >= 0", name="total_non_negative"),
        # vat_rate is a fraction between 0 and 1, e.g. 0.10 for 10%.
        CheckConstraint("vat_rate >= 0 AND vat_rate < 1", name="vat_rate_range"),
    )

    # UUID of the billing_notices row this line belongs to.
    notice_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    vehicle_type: Mapped[str] = mapped_column(Text)
    billing_unit: Mapped[str] = mapped_column(Text)

    # Base charge before VAT (Thành tiền), in VND.
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))

    # VAT fraction stored per line so it is self-contained (e.g. 0.1000 for 10%).
    vat_rate: Mapped[Decimal] = mapped_column(Numeric(5, 4))

    # Computed VAT amount (Thuế 10%), in VND.
    vat_amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))

    # Total charge including VAT (Tổng cộng), in VND.
    total: Mapped[Decimal] = mapped_column(Numeric(12, 2))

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

    # Fee amount before VAT, in VND (e.g. 120000.00 for a lost card).
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))

    # Human-readable description stored with the fee for auditability.
    description: Mapped[str] = mapped_column(Text)

    # Timestamp from TenantRow (created_at) records when this fee entry was created.
