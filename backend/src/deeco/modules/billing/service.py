"""Billing service: pure calculation helpers used when building notice lines."""

from decimal import ROUND_HALF_UP, Decimal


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
