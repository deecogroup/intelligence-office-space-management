"""The half-month rule from the notes on BeBee's monthly parking list (#26). No database."""

from datetime import date

import pytest

from deeco.modules.billing.service import fee_basis

NOV = date(2026, 11, 1)


def nov(day: int) -> date:
    return date(2026, 11, day)


@pytest.mark.parametrize(
    ("start", "end", "expected"),
    [
        # Note 2, right: registered before the 15th is a full month.
        (nov(1), nov(30), "full"),
        (nov(14), None, "full"),
        # Note 3, right: registered after the 15th is half a month.
        (nov(16), nov(30), "half"),
        (nov(20), None, "half"),
        # Note 2, left: cancelled before the 15th is half a month.
        (nov(1), nov(10), "half"),
        (date(2026, 10, 5), nov(14), "half"),
        # Note 3, left: cancelled after the 15th is a full month.
        (date(2026, 10, 5), nov(16), "full"),
        # Started in an earlier month and still running.
        (date(2026, 9, 1), None, "full"),
        (date(2026, 9, 1), date(2027, 1, 31), "full"),
        # Registered and cancelled before the 15th: half a month.
        (nov(3), nov(12), "half"),
    ],
)
def test_template_rule(start: date, end: date | None, expected: str) -> None:
    assert fee_basis(NOV, start, end) == expected


@pytest.mark.parametrize(
    ("start", "end", "expected"),
    [
        # Start on the 15th: on or after → half month (confirmed BeBee 26 Nov 2026).
        (nov(15), None, "half"),
        (nov(15), nov(30), "half"),
        # End on the 15th: on or before → half month.
        (nov(1), nov(15), "half"),
        (date(2026, 10, 5), nov(15), "half"),
    ],
)
def test_the_15th_counts_as_cutoff(start: date, end: date | None, expected: str) -> None:
    assert fee_basis(NOV, start, end) == expected


def test_any_day_of_the_month_names_the_month() -> None:
    assert fee_basis(nov(20), nov(18), nov(30)) == "half"


@pytest.mark.parametrize(
    ("start", "end"),
    [
        (date(2026, 12, 1), None),
        (date(2026, 9, 1), date(2026, 10, 31)),
        (nov(20), nov(10)),
    ],
)
def test_a_period_outside_the_month_or_backwards_is_refused(start: date, end: date | None) -> None:
    with pytest.raises(ValueError):
        fee_basis(NOV, start, end)
