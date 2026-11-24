"""Reply drafts in the customer's language (US-04 #45): what the AI is given, and the code
that turns its answer into the text staff see.

Only Vietnamese and English are written. Any other language gets an English draft and a
note to staff. The AI never writes a plate, notice number, amount, date or any other number:
it writes placeholders such as `{{plate}}`, and code fills them from data, formatted for the
language. An answer with a digit outside a placeholder, or a placeholder the code has no
value for, fails validation (one more attempt, then the draft fails).
"""

import re
from datetime import date
from typing import Literal

from pydantic import BaseModel, ValidationInfo, field_validator

from deeco.modules.channels import analysis
from deeco.modules.channels.analysis import Extracted

ReplyLanguage = Literal["vi", "en"]
REPLY_LANGUAGES: tuple[str, ...] = ReplyLanguage.__args__  # type: ignore[attr-defined]
LANGUAGE_NAMES = {"vi": "Vietnamese", "en": "English"}
# Set on a draft when the customer wrote neither Vietnamese nor English.
NOTE_LANGUAGE_NOT_SUPPORTED = "language_not_supported"

BODY_MAX = 4000


def reply_language(detected: str | None) -> tuple[ReplyLanguage, str | None]:
    """The draft language for the language labelling found, and the note for staff."""
    if detected == "vi":
        return "vi", None
    if detected == "en":
        return "en", None
    return "en", NOTE_LANGUAGE_NOT_SUPPORTED


# Values, formatted by code


VEHICLE_NAMES: dict[str, dict[str, str]] = {
    "car": {"en": "car", "vi": "ô tô"},
    "scooter": {"en": "scooter", "vi": "xe máy"},
}


def format_date(value: date) -> str:
    """dd/mm/yyyy in both languages, the way BeBee writes dates."""
    return value.strftime("%d/%m/%Y")


def format_vnd(amount: int, language: ReplyLanguage) -> str:
    """VND amounts are whole numbers: `1.200.000 đ` in Vietnamese, `VND 1,200,000` in
    English."""
    if not isinstance(amount, int) or isinstance(amount, bool):
        raise TypeError("VND amounts are integers.")
    grouped = f"{amount:,}"
    if language == "vi":
        return grouped.replace(",", ".") + " đ"
    return f"VND {grouped}"


# What each placeholder stands for, told to the model. Values never go to the model.
PLACEHOLDERS: dict[str, str] = {
    "request_number": "BeBee's reference number for this request, digits only",
    "vehicle_type": "the vehicle type, already in the reply language",
    "plate": "the licence plate as the customer wrote it",
    "start_date": "the start date, dd/mm/yyyy",
    "end_date": "the end date, dd/mm/yyyy",
    "notice_number": "the payment notice number",
    # Filled by the stories that decide them (US-07, US-13); listed here so the format is
    # fixed in one place.
    "amount": "an amount of money in VND, already formatted",
}


def facts_for(
    request_number: int,
    extracted: Extracted | None,
    language: ReplyLanguage,
    extra: dict[str, str] | None = None,
) -> dict[str, str]:
    """Placeholder values from the request's data. Ambiguous or unread dates and missing
    values are left out, so the model cannot refer to them."""
    facts = {"request_number": str(request_number)}
    if extracted is not None:
        if extracted.vehicle_type:
            facts["vehicle_type"] = VEHICLE_NAMES[extracted.vehicle_type][language]
        if extracted.plate:
            facts["plate"] = extracted.plate.text
        for name in ("start_date", "end_date"):
            value = getattr(extracted, name)
            if value is not None and value.value is not None and not value.ambiguous:
                facts[name] = format_date(value.value)
        if extracted.notice_number:
            facts["notice_number"] = extracted.notice_number
    if extra:
        unknown = set(extra) - set(PLACEHOLDERS)
        if unknown:
            raise ValueError(f"Unknown placeholders: {sorted(unknown)}")
        facts.update(extra)
    return facts


# What the reply should do. Keys are stored on the draft; the text is ours, not staff's.
INSTRUCTIONS: dict[str, str] = {
    "acknowledge": (
        "Thank the customer and confirm in one or two sentences what they asked for. Say "
        "that BeBee staff will check the request and reply. Do not promise, approve or "
        "refuse anything, and do not ask for anything."
    ),
    # US-05 (#46): the free-space check waits for the vehicle type, so the reply asks for it.
    "ask_vehicle_type": (
        "Thank the customer and confirm in one sentence what they asked for. Ask whether the "
        "space is for a car or a scooter, since BeBee checks for a free space by vehicle type. "
        "Ask for nothing else. Do not say whether a space is free, and do not promise, approve "
        "or refuse anything."
    ),
}
DEFAULT_INSTRUCTION = "acknowledge"
ASK_VEHICLE_TYPE = "ask_vehicle_type"


def instruction_for(request_type: str | None, extracted: Extracted | None) -> str:
    """The instruction for an automatic draft. A New space request without a vehicle type
    asks for it (US-05): the free-space check waits for the answer."""
    if request_type == "new_space" and (extracted is None or extracted.vehicle_type is None):
        return ASK_VEHICLE_TYPE
    return DEFAULT_INSTRUCTION


class ReplyView(BaseModel):
    """What the model is told about the request: no names, addresses or email text."""

    request_type: str
    summary_en: str | None
    missing_fields: list[str]
    # Placeholder names the model may use (values stay in code).
    placeholders: list[str]


def view_for(
    request_type: str, summary_en: str | None, extracted: Extracted | None, facts: dict[str, str]
) -> ReplyView:
    return ReplyView(
        request_type=request_type,
        summary_en=summary_en,
        missing_fields=list(extracted.missing_fields) if extracted else [],
        placeholders=[p for p in PLACEHOLDERS if p in facts],
    )


# The model's answer, checked


_PLACEHOLDER = re.compile(r"\{\{\s*([a-z_]+)\s*\}\}")
_DIGIT = re.compile(r"\d")


class DraftOutput(BaseModel):
    """The `write_reply` tool input. Validated with the allowed placeholder names in the
    context (`{"placeholders": [...]}`)."""

    body: str

    @field_validator("body")
    @classmethod
    def _only_placeholders_carry_values(cls, body: str, info: ValidationInfo) -> str:
        body = body.strip()
        if not body:
            raise ValueError("empty reply")
        if len(body) > BODY_MAX:
            raise ValueError("reply too long")
        allowed = set((info.context or {}).get("placeholders", ()))
        used = set(_PLACEHOLDER.findall(body))
        if used - allowed:
            raise ValueError(f"unknown placeholders: {sorted(used - allowed)}")
        rest = _PLACEHOLDER.sub("", body)
        if "{{" in rest or "}}" in rest:
            raise ValueError("broken placeholder")
        if _DIGIT.search(rest):
            # Numbers come from data only: plates, dates, amounts, notice numbers.
            raise ValueError("a number outside a placeholder")
        return body


def fill(body: str, facts: dict[str, str]) -> str:
    """Put the values in. Validation already checked every name has a value."""
    return _PLACEHOLDER.sub(lambda m: facts[m.group(1)], body)


def reply_subject(subject: str | None, language: ReplyLanguage) -> str:
    """Keep the thread: `Re:` and the customer's subject."""
    subject = (subject or "").strip()
    if not subject:
        return "Re: Yêu cầu gửi xe" if language == "vi" else "Re: Your parking request"
    if re.match(r"^\s*(re|tl|aw)\s*:", subject, re.IGNORECASE):
        return subject
    return f"Re: {subject}"


def type_label(request_type: str) -> str:
    return analysis.TYPE_LABELS.get(request_type, {}).get("en", request_type)
