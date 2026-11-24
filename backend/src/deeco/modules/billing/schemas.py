"""Pydantic schemas for the billing module.

Used by callers that need typed representations of billing values,
and by future API endpoints when they are added.
"""

from decimal import Decimal

from pydantic import BaseModel


class CalculatedLine(BaseModel):
    """Typed result of calculate_line; holds amount, vat_amount and total."""

    # Base charge before VAT (Thành tiền).
    amount: Decimal

    # VAT portion (Thuế 10%).
    vat_amount: Decimal

    # Total charge including VAT (Tổng cộng).
    total: Decimal
