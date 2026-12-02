"""BeBee's working hours (US-24 #70): how long a space is held for a customer.

Vietnam time, Monday to Friday, 08:00-12:00 and 13:00-17:00 (lunch break not counted),
without Vietnamese public holidays. A hold of 8 working hours made on Friday at 15:00 ends
on Monday at 15:00; one made in the evening counts from 08:00 the next working day.

`DAYS_OFF` is the public-holiday calendar, by date. Tết and the days moved around the other
holidays are announced by the government each year: CONFIRM the list with BeBee each year
and add the next year before it starts. A year missing from the list counts only the fixed
solar holidays (`_FIXED`), and is logged once.
"""

import logging
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

logger = logging.getLogger("deeco.channels.working_hours")

TIME_ZONE = ZoneInfo("Asia/Ho_Chi_Minh")
# (start, end) of each working period of a day, in order.
PERIODS: tuple[tuple[time, time], ...] = ((time(8, 0), time(12, 0)), (time(13, 0), time(17, 0)))
WORKING_WEEKDAYS = frozenset({0, 1, 2, 3, 4})  # Monday to Friday

# Fixed solar holidays (Labour Code 2019, art. 112): New Year, Reunification Day, Labour
# Day, National Day. Used for any year not listed in `DAYS_OFF`.
_FIXED = ((1, 1), (4, 30), (5, 1), (9, 2))

# Every day off that falls on a weekday, per year, as announced (Tết, Hùng Kings, the day
# next to National Day, days moved to make a long weekend). CONFIRM with BeBee.
DAYS_OFF: dict[int, frozenset[date]] = {
    2026: frozenset(
        {
            date(2026, 1, 1),
            # Tết Bính Ngọ: Saturday 14 Feb to Sunday 22 Feb.
            *(date(2026, 2, d) for d in (16, 17, 18, 19, 20)),
            # Hùng Kings (10/3 lunar) is Sunday 26 April: off on Monday.
            date(2026, 4, 27),
            date(2026, 4, 30),
            date(2026, 5, 1),
            date(2026, 9, 1),
            date(2026, 9, 2),
        }
    ),
    2027: frozenset(
        {
            date(2027, 1, 1),
            # Tết Đinh Mùi (New Year's Day Saturday 6 Feb): estimated until announced.
            *(date(2027, 2, d) for d in (5, 8, 9, 10)),
            # Hùng Kings (10/3 lunar), Friday 16 April: estimated until announced.
            date(2027, 4, 16),
            date(2027, 4, 30),
            # Labour Day is a Saturday: off on Monday 3 May.
            date(2027, 5, 3),
            date(2027, 9, 2),
            date(2027, 9, 3),
        }
    ),
}

_warned: set[int] = set()


def is_working_day(day: date) -> bool:
    if day.weekday() not in WORKING_WEEKDAYS:
        return False
    listed = DAYS_OFF.get(day.year)
    if listed is None:
        if day.year not in _warned:
            _warned.add(day.year)
            logger.warning("no holiday calendar for year=%s, fixed holidays only", day.year)
        return (day.month, day.day) not in _FIXED
    return day not in listed


def add(start: datetime, hours: float) -> datetime:
    """The moment `hours` working hours after `start` (aware), in UTC."""
    return _move(start, timedelta(hours=hours), forward=True)


def subtract(end: datetime, hours: float) -> datetime:
    """The moment `hours` working hours before `end` (aware), in UTC."""
    return _move(end, timedelta(hours=hours), forward=False)


def _move(moment: datetime, left: timedelta, *, forward: bool) -> datetime:
    if moment.tzinfo is None:
        raise ValueError("A time zone is needed.")
    local = moment.astimezone(TIME_ZONE)
    day = local.date()
    # A year of days is far more than any hold; stop there rather than loop forever.
    for _ in range(366):
        if is_working_day(day):
            periods = PERIODS if forward else tuple(reversed(PERIODS))
            for begin, finish in periods:
                lo = datetime.combine(day, begin, tzinfo=TIME_ZONE)
                hi = datetime.combine(day, finish, tzinfo=TIME_ZONE)
                if forward:
                    frm = max(lo, local)
                    if frm >= hi:
                        continue
                    if frm + left <= hi:
                        return (frm + left).astimezone(UTC)
                    left -= hi - frm
                else:
                    to = min(hi, local)
                    if to <= lo:
                        continue
                    if to - left >= lo:
                        return (to - left).astimezone(UTC)
                    left -= to - lo
        day += timedelta(days=1 if forward else -1)
        local = datetime.combine(day, time.min if forward else time.max, tzinfo=TIME_ZONE)
    raise ValueError("No working time found within a year.")


def format_local(moment: datetime, language: str) -> str:
    """`15:00, Monday 07/12/2026` / `15:00, Thứ Hai 07/12/2026`, in Vietnam time."""
    local = moment.astimezone(TIME_ZONE)
    if language == "vi":
        weekday = ("Thứ Hai", "Thứ Ba", "Thứ Tư", "Thứ Năm", "Thứ Sáu", "Thứ Bảy", "Chủ Nhật")[
            local.weekday()
        ]
        return f"{local:%H:%M}, {weekday} {local:%d/%m/%Y}"
    return f"{local:%H:%M}, {local:%A} {local:%d/%m/%Y}"
