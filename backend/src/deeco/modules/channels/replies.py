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
from deeco.modules.directory import service as directory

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
    # Never a type of space: a bicycle takes a scooter space (`analysis.VehicleKind`).
    "bicycle": {"en": "bicycle", "vi": "xe đạp"},
}
_VEHICLE_PLURAL_EN = {"car": "cars", "scooter": "scooters", "bicycle": "bicycles"}
# Told wherever a customer who asked for a bicycle reads about scooter spaces or their price.
BICYCLE_NOTE: dict[str, str] = {
    "vi": "Xe đạp sử dụng chỗ đậu xe máy, với cùng mức phí như xe máy.",
    "en": "Bicycles use scooter spaces, at the same price as scooters.",
}


def vehicle_label(vehicle_type: str, plate: str | None, language: ReplyLanguage) -> str:
    """`scooter 59-X1 234.56`, or `bicycle` alone: its reference is BeBee's, not the
    customer's."""
    if plate and directory.is_bicycle_reference(plate):
        return VEHICLE_NAMES["bicycle"][language]
    name = VEHICLE_NAMES[vehicle_type][language]
    return f"{name} {plate}" if plate else name


def spaces_text(counts: list[tuple[str, int]], language: ReplyLanguage) -> str:
    """`1 car space and 2 scooter spaces` / `1 chỗ ô tô và 2 chỗ xe máy` (US-24)."""
    parts = []
    for vehicle_type, count in counts:
        name = VEHICLE_NAMES[vehicle_type][language]
        if language == "vi":
            parts.append(f"{count} chỗ {name}")
        else:
            parts.append(f"{count} {name} space{'' if count == 1 else 's'}")
    joiner = " và " if language == "vi" else " and "
    return ", ".join(parts[:-1]) + joiner + parts[-1] if len(parts) > 1 else parts[0]


def vehicles_text(counts: list[tuple[str, int]], language: ReplyLanguage) -> str:
    """`1 car and 5 scooters` / `1 ô tô và 5 xe máy` (the number of vehicles to confirm)."""
    parts = []
    for vehicle_type, count in counts:
        name = VEHICLE_NAMES[vehicle_type][language]
        if language == "en" and count != 1:
            name = _VEHICLE_PLURAL_EN[vehicle_type]
        parts.append(f"{count} {name}")
    joiner = " và " if language == "vi" else " and "
    return ", ".join(parts[:-1]) + joiner + parts[-1] if len(parts) > 1 else parts[0]


def availability_sentence(
    found: list[tuple],
    start: date | None,
    language: ReplyLanguage,
    *,
    waitlist: list[tuple[str, str | None, int]] | None = None,
) -> str:
    """Whether there are enough free spaces, per vehicle type: `found` is (vehicle type,
    how many asked for, free count) from Parking, and optionally the company's lease use
    (`SpaceUse`, None without a limit). A lease with no room left says so instead of the
    building's free spaces; otherwise it says enough or not, the free count only when it
    falls short. `start` is the date asked for (None: not given). `waitlist`: each waiting
    vehicle's (type, plate as the customer wrote it or None, place in the queue) when there
    is not enough space (US-08, DC-81), told here so the fixed waitlist email is not sent as
    well: one email, not two; only the places, never a date. Ends with the note
    that staff confirm, so it never reads as a promise."""
    when = f" từ ngày {format_date(start)}" if language == "vi" and start else ""
    when_en = f" from {format_date(start)}" if start else ""
    lines = []
    for item in found:
        vehicle_type, wanted, free = item[:3]
        use = item[3] if len(item) > 3 else None
        name = VEHICLE_NAMES[vehicle_type][language]
        if use is not None and use.room < wanted:
            lines.append(_limit_sentence(vehicle_type, wanted, use, language))
            continue
        if language == "vi":
            if free >= wanted:
                lines.append(
                    f"Hiện tại, bãi xe còn chỗ trống dành cho {name}{when}."
                    if wanted == 1
                    else f"Hiện tại, bãi xe còn đủ {wanted} chỗ trống dành cho {name}{when}."
                )
            elif free == 0:
                lines.append(f"Hiện tại, bãi xe không còn chỗ trống dành cho {name}.")
            else:
                lines.append(
                    f"Hiện tại, bãi xe chỉ còn {free} chỗ trống dành cho {name}, chưa đáp ứng "
                    f"đủ {wanted} chỗ theo yêu cầu của Quý khách."
                )
        else:
            plural = _VEHICLE_PLURAL_EN[vehicle_type]
            if free >= wanted:
                lines.append(
                    f"We currently have a {name} parking space available{when_en}."
                    if wanted == 1
                    else f"We currently have parking spaces available for the {wanted} "
                    f"{plural}{when_en}."
                )
            elif free == 0:
                lines.append(
                    f"We currently have no {name} parking space available."
                    if wanted == 1
                    else f"We currently have no {name} parking spaces available."
                )
            else:
                spaces = "space" if free == 1 else "spaces"
                lines.append(
                    f"We currently have only {free} {name} parking {spaces} available, which "
                    f"is not enough for the {wanted} {plural} you requested."
                )
    # DC-71: the answer (free space or not) in bold; the staff note after it, plain.
    answer = " ".join(f"**{line}**" for line in lines)
    if waitlist and len(waitlist) == 1 and len(found) == 1 and found[0][1] == 1:
        answer += " " + _waitlist_sentence(waitlist[0][0], waitlist[0][2], language)
    elif waitlist:
        answer += " " + _waitlist_list(waitlist, language)
    note = (
        "Việc bố trí chỗ đỗ sẽ được Ban quản lý xác nhận sau khi xem xét và phê duyệt yêu cầu."
        if language == "vi"
        else "Please note that all parking requests are subject to confirmation by BeBee staff."
    )
    return f"{answer} {note}"


def _waitlist_sentence(vehicle_type: str, position: int, language: ReplyLanguage) -> str:
    """US-08: the customer's place in the queue (code's number), as the fixed waitlist
    email says it (`templates.waitlist_position`)."""
    name = VEHICLE_NAMES[vehicle_type][language]
    if language == "vi":
        return (
            f"Chúng tôi đã đưa Quý khách vào danh sách chờ: **Quý khách đang ở vị trí số "
            f"{position} trong danh sách chờ chỗ {name}.** Chúng tôi sẽ gửi email cho Quý "
            "khách ngay khi có chỗ trống."
        )
    return (
        f"We have added you to the waitlist: **you are number {position} in the queue for "
        f"{name} spaces.** We will email you as soon as a space is free."
    )


def _waitlist_list(waitlist: list[tuple[str, str | None, int]], language: ReplyLanguage) -> str:
    """US-08 for a request with several vehicles (DC-81): each waiting vehicle's place in
    the queue of its type, as the fixed email lists them (`templates.waitlist_positions`)."""
    lines = []
    for vehicle_type, plate, position in waitlist:
        name = VEHICLE_NAMES[vehicle_type][language]
        named = vehicle_label(vehicle_type, plate, language)
        if language == "vi":
            lines.append(f"- {named}: **vị trí số {position} trong danh sách chờ chỗ {name}**")
        else:
            lines.append(f"- {named}: **number {position} in the queue for {name} spaces**")
    listed = "\n".join(lines)
    if language == "vi":
        return (
            f"Chúng tôi đã đưa các xe sau vào danh sách chờ:\n\n{listed}\n\n"
            "Chúng tôi sẽ gửi email cho Quý khách ngay khi có chỗ trống."
        )
    return (
        f"We have added these vehicles to the waitlist:\n\n{listed}\n\n"
        "We will email you as soon as a space is free."
    )


def _limit_sentence(vehicle_type: str, wanted: int, use, language: ReplyLanguage) -> str:
    """The company's lease does not leave room for what was asked (`use`: Parking's
    `SpaceUse`). Numbers come from code."""
    name = VEHICLE_NAMES[vehicle_type][language]
    if language == "vi":
        said = (
            f"Theo hợp đồng thuê, công ty Quý khách được sử dụng {use.limit} chỗ {name} và "
            f"hiện đã sử dụng {use.used} chỗ"
        )
        if use.room == 0:
            return f"{said}, vì vậy BeBee chưa thể đăng ký thêm chỗ {name} cho Quý khách."
        return (
            f"{said}, vì vậy BeBee chỉ có thể đăng ký thêm {use.room} chỗ, chưa đáp ứng đủ "
            f"{wanted} chỗ theo yêu cầu của Quý khách."
        )
    plural = _VEHICLE_PLURAL_EN[vehicle_type]
    spaces = f"{use.limit} {name} space" + ("" if use.limit == 1 else "s")
    included = "is" if use.limit == 1 else "are"
    in_use = f"{use.used} {'is' if use.used == 1 else 'are'} currently in use"
    if use.room == 0:
        return (
            f"Under your company's lease, {spaces} {included} included and {in_use}, so we are "
            f"unable to register an additional {name} space at this time."
        )
    return (
        f"Under your company's lease, {spaces} {included} included and {in_use}, so we can "
        f"register only {use.room} more, which is not enough for the {wanted} {plural} you "
        "requested."
    )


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
# DC-71: no request number; the customer never sees BeBee's internal reference.
PLACEHOLDERS: dict[str, str] = {
    "vehicle_type": "the vehicle type, already in the reply language",
    "plate": "the licence plate as the customer wrote it",
    # DC-71: the brand and model the customer wrote ("Honda Lead"), not personal data.
    "vehicle_model": "the brand and model of the vehicle as the customer wrote it",
    "start_date": "the start date, dd/mm/yyyy",
    "end_date": "the end date, dd/mm/yyyy",
    "notice_number": "the payment notice number",
    # US-06: made by code from the missing fields, one detail per line, in the reply language.
    "missing_details": (
        "the list of details the customer still needs to send, one per line, each with what to send"
    ),
    # DC-100: made by code (`remaining.note`), only when the request is past the company's
    # lease limit.
    "free_spaces": (
        "how many parking spaces the customer's company has left under its lease and, when some "
        "are left, whether the customer wants to register those first; a few paragraphs"
    ),
    # US-24, DC-100: made by code (`holds.details`): staff are reviewing the request, the
    # price and, when spaces are held, when to collect the card.
    "hold_details": (
        "that BeBee staff are reviewing the request, the monthly price and, only when the "
        "task says so, when to collect the parking card, a few paragraphs"
    ),
    # Filled by the stories that decide them (US-07, US-13); listed here so the format is
    # fixed in one place.
    "amount": "an amount of money in VND, already formatted",
}


def facts_for(
    extracted: Extracted | None,
    language: ReplyLanguage,
    extra: dict[str, str] | None = None,
) -> dict[str, str]:
    """Placeholder values from the request's data. Ambiguous or unread dates and missing
    values are left out, so the model cannot refer to them."""
    facts: dict[str, str] = {}
    if extracted is not None:
        kinds = {analysis.kind_of(v) for v in extracted.vehicles}
        # Scooters and bicycles share a type of space, but no name covers both.
        if extracted.vehicle_type and len(kinds) <= 1:
            facts["vehicle_type"] = VEHICLE_NAMES[analysis.kind_of(extracted)][language]
        if extracted.plate and not extracted.bicycle:
            facts["plate"] = extracted.plate.text
        if extracted.vehicle_model:
            facts["vehicle_model"] = extracted.vehicle_model
        for name in ("start_date", "end_date"):
            value = getattr(extracted, name)
            # A past date is asked about again, so the thanks never repeat it as fine.
            if (
                value is not None
                and value.value is not None
                and not value.ambiguous
                and value.problem is None
            ):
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
    "vehicle_owner": {"en": "Vehicle owner", "vi": "Chủ xe"},
    "owner_email": {"en": "Owner's email", "vi": "Email chủ xe"},
    "plate": {"en": "Licence plate", "vi": "Biển số xe"},
    "vehicle_model": {"en": "Brand and model", "vi": "Hãng và dòng xe"},
    "vehicle_type": {"en": "Vehicle type", "vi": "Loại phương tiện"},
    "start_date": {"en": "Start date", "vi": "Ngày bắt đầu gửi xe"},
    "end_date": {"en": "End date", "vi": "Ngày kết thúc"},
    "notice_number": {"en": "Payment notice number", "vi": "Số thông báo phí"},
}
# DC-71: what to send for each detail, after its name ("Start date: Your requested ...").
MISSING_DETAIL_HINTS: dict[str, dict[str, str]] = {
    "vehicle_owner": {
        "en": "The name under which the vehicle is registered",
        "vi": "Vui lòng cung cấp họ tên người đứng tên đăng ký xe.",
    },
    "owner_email": {
        "en": "The vehicle owner's email address (if the vehicle is yours, just tell us so)",
        "vi": "Vui lòng cung cấp địa chỉ email của chủ xe (nếu là xe của Quý khách, vui lòng "
        "cho chúng tôi biết).",
    },
    "plate": {
        "en": "The plate number as shown on the vehicle registration",
        "vi": "Vui lòng cung cấp biển số theo giấy đăng ký xe.",
    },
    "vehicle_model": {
        "en": "The make and model of the vehicle (for example, Honda Lead)",
        "vi": "Vui lòng cho biết hãng và dòng xe (ví dụ: Honda Lead).",
    },
    "vehicle_type": {
        "en": "Car, scooter or bicycle",
        "vi": "Vui lòng cho biết xe là ô tô, xe máy hay xe đạp.",
    },
    "start_date": {
        "en": "Your requested start date (dd/mm/yyyy)",
        "vi": "Vui lòng cung cấp ngày cụ thể theo định dạng ngày/tháng/năm.",
    },
    "end_date": {
        "en": "Your requested end date (dd/mm/yyyy)",
        "vi": "Vui lòng cung cấp ngày kết thúc theo định dạng ngày/tháng/năm.",
    },
    "notice_number": {
        "en": "The number shown on your payment notice",
        "vi": "Vui lòng cung cấp số in trên thông báo phí.",
    },
}
# The lines of `{{missing_details}}` are separated by an empty line.
DETAIL_SEPARATOR = "\n\n"


def detail_line(field: str, language: ReplyLanguage) -> str:
    """`Start date: Your requested start date (dd/mm/yyyy)`."""
    return f"{MISSING_DETAIL_NAMES[field][language]}: {MISSING_DETAIL_HINTS[field][language]}"


def missing_details(fields: list[str], language: ReplyLanguage) -> str:
    """One line per missing detail, in the order given (the template's order)."""
    return DETAIL_SEPARATOR.join(detail_line(f, language) for f in fields)


def questions(
    extracted: Extracted | None,
    request_type: str | None,
    language: ReplyLanguage,
) -> str:
    """What the draft asks, one line each (`{{missing_details}}`): with several vehicles a
    line per vehicle naming what it lacks, and its type when cars and scooters are mixed
    ("Xe số 2 (ô tô): Số xe"; without it a customer with a car and motorbikes numbered the
    motorbikes 1 to 5 and the car was lost), a plate given for two
    vehicles, then the details the request lacks as a whole, and the start date code read
    from a part of a month to confirm."""
    missing = analysis.missing_required(extracted, request_type)
    vehicles = extracted.vehicles if extracted else []
    lines = []
    if extracted is not None and extracted.count_check is not None:
        asked = vehicles_text(extracted.count_check.asked, language)
        given = vehicles_text(extracted.count_check.given, language)
        lines.append(
            f"Số lượng xe: yêu cầu của Quý khách là {asked}, nhưng email trả lời có thông tin "
            f"cho {given}. Quý khách vui lòng xác nhận số lượng xe của từng loại."
            if language == "vi"
            else f"Number of vehicles: your request was for {asked}, but your reply gives "
            f"details for {given}. Please confirm how many vehicles of each type you need."
        )
    if vehicles:
        mixed = len({analysis.kind_of(v) for v in vehicles}) > 1
        for number, vehicle in enumerate(vehicles, start=1):
            if vehicle.missing_fields:
                names = "; ".join(MISSING_DETAIL_NAMES[f][language] for f in vehicle.missing_fields)
                label = f"Xe số {number}" if language == "vi" else f"Vehicle {number}"
                kind = analysis.kind_of(vehicle)
                if mixed and kind is not None:
                    label += f" ({VEHICLE_NAMES[kind][language]})"
                lines.append(f"{label}: {names}")
        missing = [f for f in missing if f not in analysis.VEHICLE_FIELDS]
        for plate in extracted.duplicate_plates if extracted else []:
            numbers = [
                i
                for i, v in enumerate(vehicles, start=1)
                if v.plate is not None and v.plate.normalized == plate
            ]
            text = next(v.plate.text for v in vehicles if v.plate and v.plate.normalized == plate)
            lines.append(_duplicate_line(text, numbers, language))
    owner = extracted.vehicle_owner if extracted is not None else None
    lines += [
        _owner_email_line(owner, language)
        if f == "owner_email" and owner and "vehicle_owner" not in missing
        else detail_line(f, language)
        for f in missing
    ]
    wrong = analysis.start_problem(extracted)
    if wrong is not None and wrong.problem == "invalid":
        lines.append(
            f'Ngày bắt đầu gửi xe: "{wrong.text}" không phải là ngày hợp lệ. Quý khách vui lòng '
            "gửi lại ngày bắt đầu theo định dạng ngày/tháng/năm."
            if language == "vi"
            else f'Start date: "{wrong.text}" is not a valid date. Please send the start date '
            "in the format day/month/year (dd/mm/yyyy)."
        )
    elif wrong is not None and wrong.value is not None:
        day = format_date(wrong.value)
        lines.append(
            f"Ngày bắt đầu gửi xe: ngày {day} đã qua. Quý khách vui lòng gửi ngày bắt đầu mới "
            "theo định dạng ngày/tháng/năm."
            if language == "vi"
            else f"Start date: {day} has already passed. Please send a new start date in the "
            "format day/month/year (dd/mm/yyyy)."
        )
    unsure = analysis.ambiguous_start(extracted)
    if unsure is not None:
        # Day and month could be swapped: the customer confirms the date as day/month/year.
        lines.append(
            f'Ngày bắt đầu gửi xe: Quý khách vui lòng xác nhận lại ngày "{unsure.text}" theo '
            "định dạng ngày/tháng/năm."
            if language == "vi"
            else f'Start date: please confirm the date "{unsure.text}" in the format '
            "day/month/year (dd/mm/yyyy)."
        )
    start = analysis.date_to_confirm(extracted)
    if start is not None and start.value is not None:
        day = format_date(start.value)
        lines.append(
            f'Ngày bắt đầu gửi xe: BeBee hiểu "{start.text}" là ngày {day}. Quý khách vui '
            "lòng xác nhận hoặc cho biết ngày cụ thể."
            if language == "vi"
            else f'Start date: we understand "{start.text}" as {day}. Please confirm this '
            "date or give the exact date."
        )
    return DETAIL_SEPARATOR.join(lines)


def file_row_line(name: str, number: int, row: dict, language: ReplyLanguage) -> str:
    """A row of the customer's file (US-32) whose plate or start date code could not accept:
    `File "Danh sach.xlsx", row 3: the plate "ABC-123" is not a valid Vietnamese plate.`
    Written by code from the file's own text; never in a prompt."""
    problems = row.get("problems", ())
    parts = []
    if "plate_format" in problems and row.get("plate"):
        parts.append(
            f'biển số "{row["plate"]}" không phải là biển số Việt Nam hợp lệ'
            if language == "vi"
            else f'the plate "{row["plate"]}" is not a valid Vietnamese plate'
        )
    if "date_invalid" in problems and row.get("start_date_text"):
        parts.append(
            f'ngày bắt đầu "{row["start_date_text"]}" không phải là ngày hợp lệ'
            if language == "vi"
            else f'the start date "{row["start_date_text"]}" is not a valid date'
        )
    if language == "vi":
        return (
            f'Tệp "{name}", dòng {number}: {"; ".join(parts)}. Quý khách vui lòng kiểm tra '
            "và gửi lại thông tin đúng (ngày theo định dạng ngày/tháng/năm)."
        )
    return (
        f'File "{name}", row {number}: {"; ".join(parts)}. Please check and send the correct '
        "details (dates as day/month/year, dd/mm/yyyy)."
    )


def _owner_email_line(owner: str, language: ReplyLanguage) -> str:
    """The owner's email, when the customer named the owner: "the email address of Minh
    Tran". The name is the customer's own words, written by code (never in a prompt)."""
    name = MISSING_DETAIL_NAMES["owner_email"][language]
    if language == "vi":
        return f"{name}: Vui lòng cung cấp địa chỉ email của chủ xe {owner}."
    return f"{name}: The email address of {owner}, the vehicle owner"


def _duplicate_line(plate: str, numbers: list[int], language: ReplyLanguage) -> str:
    joined = ", ".join(str(n) for n in numbers[:-1])
    if language == "vi":
        which = f"cả xe số {joined} và {numbers[-1]}"
        return (
            f"Biển số {plate} được ghi cho {which}. Quý khách vui lòng kiểm tra lại biển số "
            "của từng xe."
        )
    return (
        f"Plate {plate} is given for vehicles {joined} and {numbers[-1]}. Please check the "
        "plate of each vehicle."
    )


# What the reply should do. Keys are stored on the draft; the text is ours, not staff's.
INSTRUCTIONS: dict[str, str] = {
    # DC-41 (one reply): the request is with staff now; BeBee does not write again.
    "acknowledge": (
        "Thank the customer for their request and confirm in one or two sentences what they "
        "asked for. Say that the request is now being reviewed by BeBee staff. Do not say "
        "that BeBee will reply or write again, do not promise, approve or refuse anything, "
        "and do not ask for anything."
    ),
    # US-06 (#47): ask for every missing template detail in one email.
    "ask_missing_details": (
        "Thank the customer for their request and confirm in one sentence what they asked "
        "for. Then, in one sentence, ask the customer to confirm or send the information "
        "below so BeBee can proceed with the request, and "
        "put {{missing_details}} on its own lines right after it, exactly once; it is the "
        "full list, so do not name the details again yourself. After the list, ask the "
        "customer to reply directly to this email with this information, say that BeBee "
        "staff will then review and confirm the request, and thank them for their "
        "cooperation. Ask for nothing else. Do not say yourself whether a space is free, and "
        "do not promise, approve or refuse anything."
    ),
    # US-06: the customer replied but some details are still missing. Shorter than the first.
    "ask_remaining_details": (
        "Thank the customer for the information they sent, in one sentence. In one sentence, "
        "say that BeBee still needs the information below to proceed, and put "
        "{{missing_details}} on its own lines right after it, exactly once; it is the full list,"
        " so do not name the details again yourself. After the list, ask "
        "the customer to reply directly to this email with it and thank them for their "
        "cooperation. Ask for nothing else, and do not promise, approve or refuse anything."
    ),
    # US-05 (#46), before US-06: kept so drafts written with it can be written again.
    "ask_vehicle_type": (
        "Thank the customer and confirm in one sentence what they asked for. Ask whether the "
        "space is for a car, a scooter or a bicycle, since BeBee checks for a free space by "
        "vehicle type. "
        "Ask for nothing else. Do not say whether a space is free, and do not promise, approve "
        "or refuse anything."
    ),
}
# US-24 (#70): every detail is in and there are free spaces, so code held them. DC-41 (one
# reply): the customer confirms nothing; the paragraph says staff are reviewing the request,
# the price and when to collect the card.
INSTRUCTIONS["confirm_hold"] = (
    "Thank the customer and confirm in one sentence what they asked for. Put "
    "{{hold_details}} on its own lines, exactly once, right after that sentence; it already "
    "says that BeBee staff are reviewing the request, the price and when to collect the "
    "parking card, so do not repeat any of it yourself. Ask for nothing, do not ask the "
    "customer to reply or confirm, and do not promise, approve or refuse anything beyond it."
)
# DC-100: every detail is in but no spaces could be held (not enough free, or no lease room):
# the same price, with no invitation to collect a card.
INSTRUCTIONS["confirm_price"] = (
    "Thank the customer and confirm in one sentence what they asked for. Put "
    "{{hold_details}} on its own lines, exactly once, right after that sentence; it already "
    "says that BeBee staff are reviewing the request and the price, so do not repeat any of "
    "it yourself. Do not say whether a space is free or held, and do not mention a parking card. "
    "Ask for nothing, do not ask the customer to "
    "reply or confirm, do not say that BeBee will write again, and do not promise, approve or "
    "refuse anything."
)
# US-24: the customer confirmed the spaces held for them. Not chosen since DC-41 (no
# confirmation is asked for); kept so drafts written with it can be written again.
INSTRUCTIONS["hold_confirmed"] = (
    "Thank the customer for confirming, in one sentence. Say that BeBee staff will now "
    "finish the registration and send the confirmation with the space and the parking card. "
    "Ask for nothing, and do not promise anything else."
)
# DC-100: every detail is in, but the request is past the company's lease limit: the customer
# chooses whether to register the spaces left first. No price until they agree.
INSTRUCTIONS["offer_remaining"] = (
    "Thank the customer and confirm in one sentence what they asked for. After the "
    "{{free_spaces}} paragraph, ask the customer to reply directly to this email with their "
    "answer and thank them for their cooperation. Ask for nothing else. Do not mention a price "
    "or a parking card, and do not promise, approve or refuse anything."
)
DEFAULT_INSTRUCTION = "acknowledge"
CONFIRM_HOLD = "confirm_hold"
CONFIRM_PRICE = "confirm_price"
HOLD_CONFIRMED = "hold_confirmed"
ASK_MISSING_DETAILS = "ask_missing_details"
ASK_REMAINING_DETAILS = "ask_remaining_details"
ASK_VEHICLE_TYPE = "ask_vehicle_type"
# Instructions that ask the customer for details: the draft carries {{missing_details}},
# and sending it puts the request in `needs_info` (US-06).
ASK_INSTRUCTIONS = (ASK_MISSING_DETAILS, ASK_REMAINING_DETAILS)
OFFER_REMAINING = "offer_remaining"
# Every reply that waits for the customer's answer; the others confirm the request (DC-41).
WAITING_INSTRUCTIONS = (*ASK_INSTRUCTIONS, ASK_VEHICLE_TYPE, OFFER_REMAINING)


def instruction_for(
    request_type: str | None,
    extracted: Extracted | None,
    *,
    asked_before: bool = False,
    more_to_ask: bool = False,
) -> str:
    """The instruction for an automatic draft. A request missing template details asks for
    all of them in one email (US-06); after the customer has been asked once, the shorter
    follow-up. The free-space check (US-05) waits for the vehicle type meanwhile. A plate
    given for two vehicles, or a start date to confirm, is asked the same way, and so is
    anything else code found to ask (`more_to_ask`: which vehicle a change is about, DC-51)."""
    if more_to_ask or analysis.needs_asking(extracted, request_type):
        return ASK_REMAINING_DETAILS if asked_before else ASK_MISSING_DETAILS
    return DEFAULT_INSTRUCTION


# Added to the task when code has a paragraph on the spaces left (US-05, DC-100): the
# customer reads that first, then what is still needed. It names the opening sentence,
# not "the sentence that confirms what they asked for": the follow-up ask
# (`ask_remaining_details`) has no such sentence, and the model then dropped the paragraph
# or put it after the list, so the draft failed.
FREE_SPACES_TASK = (
    "Put {{free_spaces}} on its own lines, exactly once, as the paragraph right after your "
    "opening sentence (the thanks, or the sentence that confirms what they asked for) and "
    "before the sentence that asks for anything and before {{missing_details}}; it already "
    "says how many spaces are left and asks about them, so do not say or ask it again yourself."
)
# The same for a reply that asks for no details: there is no list to put it before.
SPACES_LEFT_TASK = (
    "Put {{free_spaces}} on its own lines, exactly once, right after the sentence that "
    "confirms what they asked for; it already says how many spaces are left and anything to ask "
    "about them, so do not say or ask it again yourself."
)


def task_for(instruction: str, *, free_spaces: bool) -> str:
    """The task text the model gets for an instruction key."""
    text = INSTRUCTIONS[instruction]
    if not free_spaces:
        return text
    return f"{text} {FREE_SPACES_TASK if instruction in ASK_INSTRUCTIONS else SPACES_LEFT_TASK}"


def required_placeholders(instruction: str, *, free_spaces: bool = False) -> list[str]:
    """Placeholders the reply must contain for the instruction to be met."""
    required = ["free_spaces"] if free_spaces else []
    if instruction in (CONFIRM_HOLD, CONFIRM_PRICE):
        required.append("hold_details")
    if instruction in ASK_INSTRUCTIONS:
        required.append("missing_details")
    return required


class ReplyView(BaseModel):
    """What the model is told about the request: no names, addresses or email text."""

    request_type: str
    summary_en: str | None
    missing_fields: list[str]
    # Placeholder names the model may use (values stay in code).
    placeholders: list[str]
    # DC-71: how many spaces were asked for, so the reply says "space" or "spaces"
    # (`one`, `several`, or `unknown` when the email gives no vehicle or count).
    spaces_asked: str = "unknown"


def spaces_asked(extracted: Extracted | None) -> str:
    """`one`, `several` or `unknown`: the spaces the request asks for, worked out by code."""
    total = sum(count for _, count in analysis.requested_vehicles(extracted))
    if total == 0 and extracted is not None:
        # Several vehicles listed, none with a type yet.
        total = len(extracted.vehicles)
    if total == 0:
        return "unknown"
    return "one" if total == 1 else "several"


def details_summary(request_type: str, extracted: Extracted | None) -> str:
    """The summary the reply is written from when the details came from attached files
    (US-32): what the request asks for, as an email giving them in its text is summed up.
    The email itself only points at the file ("see the attached list"), and a summary of
    that made the reply talk about the file instead of the request."""
    counts = analysis.requested_vehicles(extracted)
    text = f"{type_label(request_type)} request"
    if request_type == "new_space":
        # BeBee's spaces are rented by the month ("hàng tháng"), as text emails ask.
        text += " for monthly parking"
    if counts:
        text += f" for {vehicles_text(analysis.requested_kinds(extracted), 'en')}"
    if extracted is not None and extracted.start_date is not None:
        text += ", with the start date"
    return f"{text}."


def view_for(
    request_type: str, summary_en: str | None, extracted: Extracted | None, facts: dict[str, str]
) -> ReplyView:
    return ReplyView(
        request_type=request_type,
        summary_en=summary_en,
        # Only what the type needs (US-06): the model is never told to ask for more.
        missing_fields=analysis.missing_required(extracted, request_type),
        placeholders=[p for p in PLACEHOLDERS if p in facts],
        spaces_asked=spaces_asked(extracted),
    )


# The model's answer, checked


_PLACEHOLDER = re.compile(r"\{\{\s*([a-z_]+)\s*\}\}")
_DIGIT = re.compile(r"\d")
# The draft input shows this instead of each number in the summary (a word with a digit:
# quantities, plates, dates), so the model has none to copy. A draft may not contain it.
NUMBER_MARK = "[number]"
_ANY_NUMBER = re.compile(r"\S*\d\S*")


def hide_numbers(text: str) -> str:
    """Replace every word with a digit by `NUMBER_MARK`."""
    return _ANY_NUMBER.sub(NUMBER_MARK, text)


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
        order = [m for m in _PLACEHOLDER.findall(body) if m in ("free_spaces", "missing_details")]
        if order.count("free_spaces") > 1:
            raise ValueError("free_spaces more than once")
        if _PLACEHOLDER.findall(body).count("hold_details") > 1:
            raise ValueError("hold_details more than once")
        if "free_spaces" in order and "missing_details" in order[: order.index("free_spaces")]:
            # The customer reads whether there is space before what is still needed.
            raise ValueError("free_spaces after missing_details")
        rest = _PLACEHOLDER.sub("", body)
        if "{{" in rest or "}}" in rest:
            raise ValueError("broken placeholder")
        if _DIGIT.search(rest):
            # Numbers come from data only: plates, dates, amounts, notice numbers.
            raise ValueError("a number outside a placeholder")
        if NUMBER_MARK in rest.lower():
            raise ValueError("a hidden number copied into the reply")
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
