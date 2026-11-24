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
Field_ = Literal["vehicle_type", "plate", "start_date", "end_date", "notice_number"]
FIELDS: tuple[str, ...] = Field_.__args__  # type: ignore[attr-defined]

# What each type needs before staff can act on it.
# CONFIRM(US-06 #47): the required-fields table belongs to US-06; this is the first cut so
# the "missing fields" union in #41 works. Replace it when US-06 lands.
REQUIRED_FIELDS: dict[str, tuple[str, ...]] = {
    "new_space": ("vehicle_type", "plate", "start_date"),
    "change_vehicle": ("plate", "start_date"),
    "adjust_space": ("start_date",),
    "cancel_space": ("end_date",),
    "fee_dispute": ("notice_number",),
    "card_replacement": ("plate",),
    "other": (),
}

SUMMARY_MAX = 300
SUMMARY_EN_MAX = 200


class AnalyzeOutput(BaseModel):
    """Exactly what the model returns through the tool. Validated before any check runs:
    an unknown type or a wrong shape makes the call invalid."""

    model_config = ConfigDict(extra="ignore")

    type: RequestType
    summary: str
    summary_en: str
    language: Language
    vehicle_type: VehicleType | None
    plate_text: str | None
    start_date_text: str | None
    end_date_text: str | None
    relative_start_date: date | None
    relative_end_date: date | None
    notice_number: str | None
    missing_fields: list[str] = Field(default_factory=list)
    unclear: bool = False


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

    found = {
        "vehicle_type": output.vehicle_type,
        "plate": plate,
        "start_date": start_date,
        "end_date": end_date,
        "notice_number": notice_number,
    }
    # The union of the model's list and the code's table, so a forgetful model cannot hide
    # a gap. A field the model listed but the email has is not missing.
    missing = {f for f in output.missing_fields if f in FIELDS}
    missing |= set(REQUIRED_FIELDS[output.type])
    missing = {f for f in missing if not _has_value(found[f])}
    return Extracted(
        vehicle_type=output.vehicle_type,
        plate=plate,
        start_date=start_date,
        end_date=end_date,
        notice_number=notice_number,
        missing_fields=[f for f in FIELDS if f in missing],
        unclear=output.unclear,
        not_found=not_found,
    )


def for_type(extracted: Extracted, request_type: str) -> Extracted:
    """The same details, with missing fields from the code's table for another type: what
    staff see straight after a relabel, before extraction for the new type has run."""
    found = {
        "vehicle_type": extracted.vehicle_type,
        "plate": extracted.plate,
        "start_date": extracted.start_date,
        "end_date": extracted.end_date,
        "notice_number": extracted.notice_number,
    }
    missing = {f for f in REQUIRED_FIELDS[request_type] if not _has_value(found[f])}
    return extracted.model_copy(update={"missing_fields": [f for f in FIELDS if f in missing]})


def clip(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _has_value(value: object) -> bool:
    if isinstance(value, DateValue):
        # An ambiguous date still needs staff, but it is not missing from the email.
        return value.value is not None or value.ambiguous
    return value is not None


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
