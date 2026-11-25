"""Billing service: pure calculation helpers used when building notice lines."""

from calendar import monthrange
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

FeeBasis = Literal["full", "half"]

# The day of the month the template's notes are measured against.
_CUTOFF_DAY = 15


def fee_basis(month: date, start: date, end: date | None) -> FeeBasis | None:
    """Whether a space is charged a full or a half month in `month`.

    The rule is the one printed on BeBee's monthly parking list (decided 25 Nov 2026):
    - registered before the 15th: a full month; after the 15th: half a month;
    - cancelled (last day) before the 15th: half a month; after the 15th: a full month.
    A space that started in an earlier month, or runs past this one, is full on that side.

    Returns None when the start or end falls on the 15th itself: the template says only
    "before" and "after", so the rule is not defined for that day.

    Raises ValueError when the period does not touch `month` or ends before it starts.
    """
    first = month.replace(day=1)
    last = month.replace(day=monthrange(month.year, month.month)[1])
    if end is not None and end < start:
        raise ValueError("The end date is before the start date.")
    if start > last or (end is not None and end < first):
        raise ValueError("The period is outside the month.")

    half = False
    for day, half_if_after in ((start, True), (end, False)):
        if day is None or not first <= day <= last:
            continue
        if day.day == _CUTOFF_DAY:
            return None
        after = day.day > _CUTOFF_DAY
        if after == half_if_after:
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
