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
    # US-06: made by code from the missing fields, one detail per line, in the reply language.
    "missing_details": "the list of details the customer still needs to send, one per line",
    # Made by code from the doubtful details (`Extracted.to_confirm`): each with the value
    # the customer wrote and why it needs checking, one per line, in the reply language.
    "details_to_confirm": "the list of details the customer should check, one per line",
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


# The details a question asks for (US-06), in the words of BeBee's monthly parking list
# template. Code writes this list; the model only places it.
MISSING_DETAIL_NAMES: dict[str, dict[str, str]] = {
    "vehicle_owner": {
        "en": "Vehicle owner (the name the vehicle is registered to)",
        "vi": "Chủ xe (họ tên người đứng tên xe)",
    },
    "plate": {"en": "Licence plate number", "vi": "Số xe (biển số)"},
    "vehicle_model": {"en": "Brand and model of the vehicle", "vi": "Loại, nhãn hiệu xe"},
    "vehicle_type": {"en": "Car or scooter", "vi": "Ô tô (xe 4 bánh) hay xe máy (xe 2 bánh)"},
    "start_date": {"en": "Start date (dd/mm/yyyy)", "vi": "Ngày bắt đầu gửi xe (ngày/tháng/năm)"},
    "end_date": {"en": "End date (dd/mm/yyyy)", "vi": "Ngày kết thúc (ngày/tháng/năm)"},
    "notice_number": {"en": "Payment notice number", "vi": "Số thông báo phí"},
}


def missing_details(fields: list[str], language: ReplyLanguage) -> str:
    """One line per missing detail, in the order given (the template's order)."""
    return "\n".join(f"- {MISSING_DETAIL_NAMES[f][language]}" for f in fields)


_MONTHS_EN = (
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
)  # fmt: skip


def _long_date(value: date, language: ReplyLanguage) -> str:
    """A date nobody can read the other way round: 3 April 2026, ngày 3 tháng 4 năm 2026."""
    if language == "vi":
        return f"ngày {value.day} tháng {value.month} năm {value.year}"
    return f"{value.day} {_MONTHS_EN[value.month - 1]} {value.year}"


# One line per doubtful detail: the value as the customer wrote it, and what to check.
_CONFIRM_LINES: dict[str, dict[str, str]] = {
    "plate": {
        "en": '- Licence plate "{value}": this does not look like a Vietnamese plate number. '
        "Please check it.",
        "vi": '- Biển số "{value}": không đúng định dạng biển số xe Việt Nam. '
        "Quý khách vui lòng kiểm tra lại.",
    },
    "vehicle_model": {
        "en": '- Brand and model "{value}": we do not recognise this brand. '
        "Please check the spelling.",
        "vi": '- Loại, nhãn hiệu xe "{value}": chúng tôi chưa nhận ra nhãn hiệu này. '
        "Quý khách vui lòng kiểm tra lại cách viết.",
    },
    "start_date": {
        "en": '- Start date "{value}": this can be read as {readings}. Please confirm the date.',
        "vi": '- Ngày bắt đầu gửi xe "{value}": có thể hiểu là {readings}. '
        "Quý khách vui lòng xác nhận lại.",
    },
    "end_date": {
        "en": '- End date "{value}": this can be read as {readings}. Please confirm the date.',
        "vi": '- Ngày kết thúc "{value}": có thể hiểu là {readings}. '
        "Quý khách vui lòng xác nhận lại.",
    },
}


def details_to_confirm(extracted: Extracted, language: ReplyLanguage) -> str:
    """One line per doubtful detail (`Extracted.to_confirm`), with the value as the customer
    wrote it and why it needs checking. Written by code; the model only places the list."""
    lines = []
    for field in extracted.to_confirm:
        readings = ""
        if field == "plate" and extracted.plate:
            value = extracted.plate.text
        elif field == "vehicle_model" and extracted.vehicle_model:
            value = extracted.vehicle_model
        elif field in ("start_date", "end_date") and getattr(extracted, field):
            when = getattr(extracted, field)
            value = when.text
            joiner = " hoặc " if language == "vi" else " or "
            readings = joiner.join(_long_date(d, language) for d in when.candidates)
        else:
            continue
        template = _CONFIRM_LINES[field][language]
        if field in ("start_date", "end_date") and not readings:
            # Both readings unknown: ask to confirm the date without the "read as" part.
            template = template.replace(" can be read as {readings}.", " is not clear.")
            template = template.replace(" có thể hiểu là {readings}.", " chưa rõ.")
        lines.append(template.format(value=value, readings=readings))
    return "\n".join(lines)


# What the reply should do. Keys are stored on the draft; the text is ours, not staff's.
INSTRUCTIONS: dict[str, str] = {
    "acknowledge": (
        "Thank the customer and confirm in one or two sentences what they asked for. Say "
        "that BeBee staff will check the request and reply. Do not promise, approve or "
        "refuse anything, and do not ask for anything."
    ),
    # US-06 (#47): ask for every missing template detail in one email.
    "ask_missing_details": (
        "Thank the customer and confirm in one sentence what they asked for. Say that BeBee "
        "needs the details below to go on with the request and ask the customer to reply to "
        "this email with them. Put {{missing_details}} on its own lines, exactly once; it is "
        "the full list, so do not name the details again yourself. Ask for nothing else. Do "
        "not say whether a space is free, and do not promise, approve or refuse anything."
    ),
    # US-06: the customer replied but some details are still missing. Shorter than the first.
    "ask_remaining_details": (
        "Thank the customer for the details they sent, in one sentence. Say that BeBee still "
        "needs the details below and put {{missing_details}} on its own lines, exactly once; "
        "it is the full list, so do not name the details again yourself. Keep it to two "
        "sentences besides the list. Ask for nothing else, and do not promise, approve or "
        "refuse anything."
    ),
    # Nothing is missing but some details look wrong (plate format, unknown brand, a date
    # that reads both ways): ask the customer to check them. Code wrote the list.
    "ask_to_confirm_details": (
        "Thank the customer and confirm in one sentence what they asked for. Say that some "
        "details in their email need checking before BeBee can go on, and ask them to check "
        "them and reply to this email. Put {{details_to_confirm}} on its own lines, exactly "
        "once; it is the full list, so do not name or repeat the details yourself. Do not say "
        "the customer made a mistake. Ask for nothing else, and do not promise, approve or "
        "refuse anything."
    ),
    # US-05 (#46), before US-06: kept so drafts written with it can be written again.
    "ask_vehicle_type": (
        "Thank the customer and confirm in one sentence what they asked for. Ask whether the "
        "space is for a car or a scooter, since BeBee checks for a free space by vehicle type. "
        "Ask for nothing else. Do not say whether a space is free, and do not promise, approve "
        "or refuse anything."
    ),
}
DEFAULT_INSTRUCTION = "acknowledge"
ASK_MISSING_DETAILS = "ask_missing_details"
ASK_REMAINING_DETAILS = "ask_remaining_details"
ASK_VEHICLE_TYPE = "ask_vehicle_type"
ASK_TO_CONFIRM_DETAILS = "ask_to_confirm_details"
# Instructions that ask the customer for details: the draft carries {{missing_details}},
# and sending it puts the request in `needs_info` (US-06).
ASK_INSTRUCTIONS = (ASK_MISSING_DETAILS, ASK_REMAINING_DETAILS)
# Every draft that waits for the customer's answer once sent (`needs_info`).
WAITS_FOR_CUSTOMER = (*ASK_INSTRUCTIONS, ASK_TO_CONFIRM_DETAILS, ASK_VEHICLE_TYPE)
# Added to an ask for missing details when some details found also need checking.
CONFIRM_TOO = (
    " Also ask the customer, in one sentence, to check the details below, and put "
    "{{details_to_confirm}} on its own lines after that sentence, exactly once; it is the "
    "full list, so do not name or repeat those details yourself."
)


def instruction_for(
    request_type: str | None, extracted: Extracted | None, *, asked_before: bool = False
) -> str:
    """The instruction for an automatic draft. A request missing template details asks for
    all of them in one email (US-06); after the customer has been asked once, the shorter
    follow-up. The free-space check (US-05) waits for the vehicle type meanwhile. With
    nothing missing but details that look wrong, the customer is asked to check them."""
    if analysis.missing_required(extracted, request_type):
        return ASK_REMAINING_DETAILS if asked_before else ASK_MISSING_DETAILS
    if extracted is not None and extracted.to_confirm:
        return ASK_TO_CONFIRM_DETAILS
    return DEFAULT_INSTRUCTION


def confirms(instruction: str, extracted: Extracted | None) -> bool:
    """Whether the draft lists the details to check: the confirm ask, or an ask for missing
    details when some details found look wrong too."""
    if extracted is None or not extracted.to_confirm:
        return False
    return instruction == ASK_TO_CONFIRM_DETAILS or instruction in ASK_INSTRUCTIONS


def instruction_text(instruction: str, confirm: bool) -> str:
    """The task the model gets; an ask for missing details also asks to check details."""
    text = INSTRUCTIONS[instruction]
    if confirm and instruction in ASK_INSTRUCTIONS:
        text += CONFIRM_TOO
    return text


def required_placeholders(instruction: str, confirm: bool = False) -> list[str]:
    """Placeholders the reply must contain for the instruction to be met."""
    required = ["missing_details"] if instruction in ASK_INSTRUCTIONS else []
    if confirm:
        required.append("details_to_confirm")
    return required


class ReplyView(BaseModel):
    """What the model is told about the request: no names, addresses or email text."""

    request_type: str
    summary_en: str | None
    missing_fields: list[str]
    # Field names of the details to check (values stay in code).
    to_confirm: list[str] = []
    # Placeholder names the model may use (values stay in code).
    placeholders: list[str]


def view_for(
    request_type: str, summary_en: str | None, extracted: Extracted | None, facts: dict[str, str]
) -> ReplyView:
    return ReplyView(
        request_type=request_type,
        summary_en=summary_en,
        # Only what the type needs (US-06): the model is never told to ask for more.
        missing_fields=analysis.missing_required(extracted, request_type),
        to_confirm=list(extracted.to_confirm)
        if extracted is not None and "details_to_confirm" in facts
        else [],
        placeholders=[p for p in PLACEHOLDERS if p in facts],
    )


# The model's answer, checked


_PLACEHOLDER = re.compile(r"\{\{\s*([a-z_]+)\s*\}\}")
_DIGIT = re.compile(r"\d")


class DraftOutput(BaseModel):
    """The `write_reply` tool input. Validated with the allowed placeholder names in the
    context (`{"placeholders": [...], "required": [...]}`)."""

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
        required = set((info.context or {}).get("required", ()))
        if required - used:
            # A question must list exactly what is missing; code writes that list.
            raise ValueError(f"missing placeholders: {sorted(required - used)}")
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
