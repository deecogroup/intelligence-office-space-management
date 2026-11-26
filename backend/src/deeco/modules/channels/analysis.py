"""`analyze_request` output (#41) and the checks code runs on it before anyone sees it.

The model returns values or null. Code then makes sure every value it claims to have found
is in the email (grounding), parses dates day first, checks plates with Directory's
functions, and adds the fields a type needs that the email lacks. Money and dates are
never taken from the model as facts: a relative date ("ngày mai") is shown as a suggestion.
"""

import re
import unicodedata
from datetime import date, timedelta
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from deeco.modules.directory import service as directory_service
from deeco.modules.parking import service as parking_service

RequestType = Literal[
    "new_space",
    "change_vehicle",
    "adjust_space",
    "cancel_space",
    "fee_dispute",
    "card_replacement",
    "other",
]
REQUEST_TYPES: tuple[str, ...] = RequestType.__args__  # type: ignore[attr-defined]

# Staff-facing names in both languages.
TYPE_LABELS: dict[str, dict[str, str]] = {
    "new_space": {"en": "New space", "vi": "Đăng ký chỗ mới"},
    "change_vehicle": {"en": "Change vehicle", "vi": "Đổi xe"},
    "adjust_space": {"en": "Adjust space", "vi": "Điều chỉnh chỗ"},
    "cancel_space": {"en": "Cancel space", "vi": "Hủy chỗ"},
    "fee_dispute": {"en": "Fee dispute", "vi": "Khiếu nại phí"},
    "card_replacement": {"en": "Card replacement", "vi": "Cấp lại thẻ"},
    "other": {"en": "Other", "vi": "Khác"},
}

Language = Literal["vi", "en", "other"]
VehicleType = Literal["car", "scooter"]
# In the order of BeBee's monthly parking list template (Danh sách đăng ký đậu xe tháng):
# vehicle owner (Chủ xe), plate (Số xe), brand and model (Loại nhãn hiệu xe), car or scooter,
# start date; then the fields other types need. A question asks in this order.
Field_ = Literal[
    "vehicle_owner",
    "plate",
    "vehicle_model",
    "vehicle_type",
    "start_date",
    "end_date",
    "notice_number",
]
FIELDS: tuple[str, ...] = Field_.__args__  # type: ignore[attr-defined]

# What each type needs before staff can act on it (US-06 #47). A missing one is asked for.
# CONFIRM(US-06 #47): with BeBee in the requirements workshops. New space follows the
# template; Change vehicle registers the new vehicle on the same space (its type stays).
REQUIRED_FIELDS: dict[str, tuple[str, ...]] = {
    "new_space": ("vehicle_owner", "plate", "vehicle_model", "vehicle_type", "start_date"),
    "change_vehicle": ("plate", "vehicle_model", "start_date"),
    "adjust_space": ("start_date",),
    "cancel_space": ("end_date",),
    "fee_dispute": ("notice_number",),
    "card_replacement": ("plate",),
    "other": (),
}

# Types that register a vehicle: their start date needs the card notice (US-06).
REGISTRATION_TYPES = ("new_space", "change_vehicle")

SUMMARY_MAX = 300
SUMMARY_EN_MAX = 200
# How many vehicles of one type a request may ask for; more is read as not a count.
MAX_VEHICLE_COUNT = 50


class VehicleCountOutput(BaseModel):
    """One entry of the model's `vehicle_counts`: how many vehicles of a type, and the words
    of the email that say so ("3 motorbike", "hai ô tô")."""

    model_config = ConfigDict(extra="ignore")

    vehicle_type: VehicleType
    count: int
    count_text: str


class AnalyzeOutput(BaseModel):
    """Exactly what the model returns through the tool. Validated before any check runs:
    an unknown type or a wrong shape makes the call invalid."""

    model_config = ConfigDict(extra="ignore")

    type: RequestType
    summary: str
    summary_en: str
    language: Language
    vehicle_type: VehicleType | None
    # Defaults keep answers to analyze_request.v1 valid; v2 always sends both.
    vehicle_owner_text: str | None = None
    vehicle_model_text: str | None = None
    plate_text: str | None
    start_date_text: str | None
    end_date_text: str | None
    relative_start_date: date | None
    relative_end_date: date | None
    notice_number: str | None
    missing_fields: list[str] = Field(default_factory=list)
    unclear: bool = False
    # analyze_request.v3: how many vehicles per type, when the email says. Empty for v1, v2.
    vehicle_counts: list[VehicleCountOutput] = Field(default_factory=list)


class VehicleCount(BaseModel):
    """How many vehicles of a type the customer asks for, checked against the email."""

    vehicle_type: VehicleType
    count: int
    text: str


class PlateValue(BaseModel):
    text: str
    normalized: str
    # False when the plate fails Directory's Vietnamese format check: shown as unverified.
    verified: bool


class DateValue(BaseModel):
    text: str
    # Set only when code could read the date without doubt, or from the model's relative
    # date (then `source` is "relative" and staff see it as a suggestion).
    value: date | None
    source: Literal["text", "relative"] | None
    # Day and month could be swapped (03/04): staff decide, nothing is stored as a date.
    ambiguous: bool = False
    # Both readings of an ambiguous date, day first.
    candidates: list[date] = Field(default_factory=list)


class Extracted(BaseModel):
    """What the request detail shows, after the checks. Goes into `requests.extracted`."""

    vehicle_type: VehicleType | None
    plate: PlateValue | None
    start_date: DateValue | None
    end_date: DateValue | None
    notice_number: str | None
    missing_fields: list[str]
    unclear: bool
    # Fields the model filled but the email does not contain; set to null by grounding.
    not_found: list[str]
    # US-06: the owner's name and the brand and model, as the customer wrote them. Defaults
    # keep details stored before US-06 readable.
    vehicle_owner: str | None = None
    vehicle_model: str | None = None
    # The start date leaves no full day to register the card (tomorrow or earlier, from the
    # latest email): staff are warned and decide; the date is never moved by code.
    start_date_too_soon: bool = False
    # Several vehicles in one request ("3 motorbikes and 2 cars"): one entry per type, in
    # the order of the email. Empty when the email gives no number: one vehicle of
    # `vehicle_type`. With entries, the vehicle type is known even when `vehicle_type` is
    # null (more than one type).
    vehicle_counts: list[VehicleCount] = Field(default_factory=list)


def requested_vehicles(extracted: Extracted | None) -> list[tuple[str, int]]:
    """(vehicle type, how many) the request asks for: the counts from the email, or one
    vehicle of the stated type. Empty when the type is not known yet."""
    if extracted is None:
        return []
    if extracted.vehicle_counts:
        return [(c.vehicle_type, c.count) for c in extracted.vehicle_counts]
    if extracted.vehicle_type:
        return [(extracted.vehicle_type, 1)]
    return []


class RequestAnalysis(BaseModel):
    type: RequestType
    language: Language
    summary: str
    summary_en: str
    extracted: Extracted
    # The model's own answer, before checks: stored for audit and the AI test set.
    raw: dict
    model: str
    prompt_version: str


# Checks


def check(output: AnalyzeOutput, source_text: str, today: date) -> Extracted:
    """Run every #41 check on a validated output. `source_text` is exactly the text the
    model was given (subject and messages); values not in it are removed."""
    not_found: list[str] = []

    plate = None
    if output.plate_text:
        if _plate_in(output.plate_text, source_text):
            normalized = directory_service.normalize_plate(output.plate_text)
            plate = PlateValue(
                text=output.plate_text.strip(),
                normalized=normalized,
                verified=directory_service.check_plate_format(normalized),
            )
        else:
            not_found.append("plate")

    notice_number = None
    if output.notice_number:
        if _text_in(output.notice_number, source_text):
            notice_number = output.notice_number.strip()
        else:
            not_found.append("notice_number")

    vehicle_owner = _grounded_text(
        "vehicle_owner", output.vehicle_owner_text, source_text, not_found
    )
    vehicle_model = _grounded_text(
        "vehicle_model", output.vehicle_model_text, source_text, not_found
    )

    start_date = _date_field(
        "start_date",
        output.start_date_text,
        output.relative_start_date,
        source_text,
        today,
        not_found,
    )
    end_date = _date_field(
        "end_date", output.end_date_text, output.relative_end_date, source_text, today, not_found
    )

    vehicle_counts = _vehicle_counts(output.vehicle_counts, source_text, not_found)
    vehicle_type = output.vehicle_type
    if vehicle_type is None and len({c.vehicle_type for c in vehicle_counts}) == 1:
        # "2 cars" names the type even if the model left `vehicle_type` empty.
        vehicle_type = vehicle_counts[0].vehicle_type

    extracted = Extracted(
        vehicle_type=vehicle_type,
        vehicle_counts=vehicle_counts,
        vehicle_owner=vehicle_owner,
        vehicle_model=vehicle_model,
        plate=plate,
        start_date=start_date,
        end_date=end_date,
        notice_number=notice_number,
        missing_fields=[],
        unclear=output.unclear,
        not_found=not_found,
    )
    # The union of the model's list and the code's table, so a forgetful model cannot hide
    # a gap. A field the model listed but the email has is not missing.
    listed = {f for f in output.missing_fields if f in FIELDS}
    return _finish(extracted, output.type, today, listed)


def for_type(extracted: Extracted, request_type: str) -> Extracted:
    """The same details, with missing fields from the code's table for another type: what
    staff see straight after a relabel, before extraction for the new type has run."""
    found = _values(extracted)
    missing = {f for f in REQUIRED_FIELDS[request_type] if not _has_value(found[f])}
    return extracted.model_copy(update={"missing_fields": [f for f in FIELDS if f in missing]})


def merge(previous: Extracted, latest: Extracted, request_type: str, today: date) -> Extracted:
    """The details after a customer reply (US-06): what the reply gives, and what earlier
    emails gave for anything the reply leaves out. A reply that gives a value again replaces
    it (the customer corrects it). Missing fields and the notice warning are worked out
    again, against the day of the reply."""
    before, now = _values(previous), _values(latest)
    kept: dict[str, object] = {f: now[f] if _has_value(now[f]) else before[f] for f in FIELDS}
    kept["vehicle_counts"] = latest.vehicle_counts or previous.vehicle_counts
    if latest.vehicle_counts and not _has_value(now["vehicle_type"]):
        # New counts replace the earlier type: "2 cars and 1 scooter" after "a car".
        kept["vehicle_type"] = latest.vehicle_type
    merged = latest.model_copy(update=kept)
    listed = {f for f in latest.missing_fields if f in FIELDS}
    return _finish(merged, request_type, today, listed)


def missing_required(extracted: Extracted | None, request_type: str | None) -> list[str]:
    """The template fields a request still needs, in template order: what the question to
    the customer asks for (US-06). Only fields the type needs, never the model's extras."""
    if request_type is None:
        return []
    required = REQUIRED_FIELDS.get(request_type, ())
    if extracted is None:
        return list(required)
    return [f for f in extracted.missing_fields if f in required]


def _finish(extracted: Extracted, request_type: str, today: date, listed: set[str]) -> Extracted:
    """Missing fields are what the type needs and the email lacks (#41 schema): the code's
    table, plus the model's list for those fields only. The first live run showed the model
    also lists fields the type never needs (the vehicle owner on a cancellation), so those
    are dropped."""
    found = _values(extracted)
    if extracted.vehicle_counts:
        # The counts name the types, also when there are several (no single `vehicle_type`).
        found["vehicle_type"] = extracted.vehicle_counts[0].vehicle_type
    required = set(REQUIRED_FIELDS[request_type])
    missing = (listed & required) | required
    missing = {f for f in missing if not _has_value(found[f])}
    return extracted.model_copy(
        update={
            "missing_fields": [f for f in FIELDS if f in missing],
            "start_date_too_soon": _too_soon(extracted.start_date, request_type, today),
        }
    )


def _too_soon(start_date: DateValue | None, request_type: str, today: date) -> bool:
    """BeBee registers a vehicle at least a day before it starts parking. A start date of
    tomorrow or earlier leaves no full day for that, so staff are warned (US-06 test
    scenario: "a start date of tomorrow ... staff see a warning"). The date is not moved.

    CONFIRM(US-06 #47): Parking's `earliest_start_date` accepts tomorrow; the issue warns
    for it. Agree one rule with BeBee in the workshop.
    """
    if request_type not in REGISTRATION_TYPES or start_date is None:
        return False
    if start_date.value is None or start_date.ambiguous:
        return False
    return start_date.value <= parking_service.earliest_start_date(today)


def _values(extracted: Extracted) -> dict[str, object]:
    return {f: getattr(extracted, f) for f in FIELDS}


def clip(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _has_value(value: object) -> bool:
    if isinstance(value, DateValue):
        # An ambiguous date still needs staff, but it is not missing from the email.
        return value.value is not None or value.ambiguous
    return value is not None


def _vehicle_counts(
    outputs: list[VehicleCountOutput], source_text: str, not_found: list[str]
) -> list[VehicleCount]:
    """The counts the email really gives: the words must be in it, a number written in
    digits must be the count, and one entry per type (the first). Anything else is dropped
    and `vehicle_counts` noted as not found."""
    counts: list[VehicleCount] = []
    dropped = False
    for output in outputs:
        text = " ".join(output.count_text.split())
        digits = re.findall(r"\d+", text)
        if (
            not text
            or not _text_in(text, source_text)
            or not 1 <= output.count <= MAX_VEHICLE_COUNT
            or (digits and [int(d) for d in digits] != [output.count])
            or any(c.vehicle_type == output.vehicle_type for c in counts)
        ):
            dropped = True
            continue
        counts.append(VehicleCount(vehicle_type=output.vehicle_type, count=output.count, text=text))
    if dropped:
        not_found.append("vehicle_counts")
    return counts


def _grounded_text(
    name: str, value: str | None, source_text: str, not_found: list[str]
) -> str | None:
    value = " ".join(value.split()) if value else None
    if not value:
        return None
    if not _text_in(value, source_text):
        not_found.append(name)
        return None
    return value


def _date_field(
    name: str,
    text: str | None,
    relative: date | None,
    source_text: str,
    today: date,
    not_found: list[str],
) -> DateValue | None:
    if not text:
        # A relative date with no text to show for it is a guess.
        return None
    if not _text_in(text, source_text):
        not_found.append(name)
        return None
    parsed = parse_date_text(text, today)
    if parsed.value is not None or parsed.ambiguous:
        return parsed
    if relative is not None and _plausible(relative, today):
        return DateValue(text=parsed.text, value=relative, source="relative")
    return parsed


def _plausible(value: date, today: date) -> bool:
    return today - timedelta(days=31) <= value <= today + timedelta(days=400)


# Day first: dd/mm, dd/mm/yy, dd/mm/yyyy, with /, - or . between.
_NUMERIC_DATE = re.compile(
    r"(?<!\d)(\d{1,2})\s*[/.\-]\s*(\d{1,2})(?:\s*[/.\-]\s*(\d{2}|\d{4}))?(?!\d)"
)


_MONTHS = {
    name: number
    for number, names in enumerate(
        [
            ("january", "jan"),
            ("february", "feb"),
            ("march", "mar"),
            ("april", "apr"),
            ("may",),
            ("june", "jun"),
            ("july", "jul"),
            ("august", "aug"),
            ("september", "sep", "sept"),
            ("october", "oct"),
            ("november", "nov"),
            ("december", "dec"),
        ],
        start=1,
    )
    for name in names
}
_MONTH = "|".join(sorted(_MONTHS, key=len, reverse=True))
_ORD = r"(?:st|nd|rd|th)?"
# Dates with the month spelled out, or labelled in Vietnamese, read one way only:
# "1 January 2027", "January 1st, 2027", "ngày 15 tháng 12 năm 2026" (also without accents).
_WORD_DATES = (
    re.compile(
        rf"(?<!\d)(?P<d>\d{{1,2}}){_ORD}\s+(?:of\s+)?(?P<m>{_MONTH})\.?(?:,?\s+(?P<y>\d{{4}}))?\b"
    ),
    re.compile(rf"\b(?P<m>{_MONTH})\.?\s+(?P<d>\d{{1,2}}){_ORD}(?:,?\s+(?P<y>\d{{4}}))?\b"),
    re.compile(
        r"ng[aà]y\s*(?P<d>\d{1,2})\s*th[aá]ng\s*(?P<n>\d{1,2})(?:\s*(?:n[aă]m)\s*(?P<y>\d{4}))?"
    ),
)


def parse_date_text(text: str, today: date) -> DateValue:
    """Read a date the way BeBee's customers write it.

    Numeric dates are read day first (#41: until BeBee confirms the template format). Day
    and month both 12 or less and different means the date reads both ways: it is flagged
    ambiguous with both readings and no value. Dates with the month in words, or labelled
    "ngày … tháng …", read one way only. A missing year takes the nearest date on or after
    `today`. Text without a date this can read ("ngày mai") gets no value here.
    """
    text = text.strip()
    folded = unicodedata.normalize("NFC", text).casefold()
    for pattern in _WORD_DATES:
        word = pattern.search(folded)
        if word:
            month = int(word["n"]) if "n" in word.groupdict() else _MONTHS[word["m"]]
            year = int(word["y"]) if word["y"] else None
            value = _resolve(int(word["d"]), month, year, today)
            return DateValue(text=text, value=value, source="text" if value else None)
    match = _NUMERIC_DATE.search(text)
    if not match:
        return DateValue(text=text, value=None, source=None)
    day, month = int(match.group(1)), int(match.group(2))
    year_text = match.group(3)
    year = None if year_text is None else int(year_text) + (2000 if len(year_text) == 2 else 0)

    readings = [_resolve(day, month, year, today)]
    if day <= 12 and month <= 12 and day != month:
        readings.append(_resolve(month, day, year, today))
        candidates = [r for r in readings if r is not None]
        return DateValue(text=text, value=None, source=None, ambiguous=True, candidates=candidates)
    value = readings[0]
    return DateValue(text=text, value=value, source="text" if value else None)


def _resolve(day: int, month: int, year: int | None, today: date) -> date | None:
    try:
        if year is not None:
            return date(year, month, day)
        candidate = date(today.year, month, day)
        if candidate < today:
            candidate = date(today.year + 1, month, day)
        return candidate
    except ValueError:
        return None


# Grounding


def _fold(text: str) -> str:
    """Compare text the way a person would: same Unicode form, case and spacing."""
    return " ".join(unicodedata.normalize("NFC", text).casefold().split())


def _text_in(value: str, source_text: str) -> bool:
    return _fold(value) in _fold(source_text)


def _plate_in(plate_text: str, source_text: str) -> bool:
    """After removing spaces, dots and dashes on both sides (#41)."""
    plate = directory_service.normalize_plate(unicodedata.normalize("NFC", plate_text))
    if not plate:
        return False
    source = directory_service.normalize_plate(unicodedata.normalize("NFC", source_text))
    return plate in source
