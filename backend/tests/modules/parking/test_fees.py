"""BeBee fee basis and card notice rules: a start on the 15th is "after" (23 Nov 2026), an
end on the 15th is "on or before" (26 Nov 2026, the same rule as billing; DC-53)."""

from datetime import date

import pytest

from deeco.modules.parking.service import (
    earliest_start_date,
    first_month_basis,
    last_month_basis,
)


@pytest.mark.parametrize(
    ("day", "basis"), [(1, "full"), (14, "full"), (15, "half"), (16, "half"), (31, "half")]
)
def test_registering_before_the_15th_is_a_full_month(day: int, basis: str) -> None:
    assert first_month_basis(date(2026, 12, day)) == basis


@pytest.mark.parametrize(
    ("day", "basis"), [(1, "half"), (14, "half"), (15, "half"), (16, "full"), (31, "full")]
)
def test_cancelling_on_or_before_the_15th_is_half_a_month(day: int, basis: str) -> None:
    assert last_month_basis(date(2026, 12, day)) == basis


def test_card_needs_one_day_notice() -> None:
    assert earliest_start_date(date(2026, 12, 31)) == date(2027, 1, 1)
