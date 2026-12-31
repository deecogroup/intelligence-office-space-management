"""`analyze_request` output (#41) and the checks code runs on it before anyone sees it.

The model returns values or null. Code then makes sure every value it claims to have found
is in the email (grounding), parses dates day first, checks plates with Directory's
functions, and adds the fields a type needs that the email lacks. Money and dates are
never taken from the model as facts: a relative date ("ngày mai") is shown as a suggestion.
"""

import re
import unicodedata
import uuid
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
# The type of space a vehicle takes. A bicycle takes a scooter space at the scooter price, so
# its type is `scooter`, with `bicycle` set beside it; only the model's answer and the
# customer's text tell the two apart (`VehicleKind`).
VehicleType = Literal["car", "scooter"]
VehicleKind = Literal["car", "scooter", "bicycle"]
# In the order of BeBee's monthly parking list template (Danh sách đăng ký đậu xe tháng):
# vehicle owner (Chủ xe) and their email, plate (Số xe), brand and model (Loại nhãn hiệu xe),
# car or scooter, start date; then the fields other types need. A question asks in this order.
# The owner's email finds the owner in Directory: the vehicle is added for them, not for the
# sender, unless the email says the vehicle is the sender's own (`owner_is_sender`).
Field_ = Literal[
    "vehicle_owner",
    "owner_email",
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
# The owner's email and the brand and model are read when the email gives them, never asked
# for (DC-41, 18 Dec 2026): approving finds the owner by name too, and staff add the model.
REQUIRED_FIELDS: dict[str, tuple[str, ...]] = {
    "new_space": (
        "vehicle_owner",
        "plate",
        "vehicle_type",
        "start_date",
    ),
    "change_vehicle": ("plate", "start_date"),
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
# The details asked per vehicle when a request is for several ("Xe số 2: Số xe"), and how
# many vehicles are listed one by one. Above that, staff deal with the list (for example an
# Excel file) and the request asks as for one vehicle.
VEHICLE_FIELDS: tuple[str, ...] = (
    "vehicle_owner",
    "owner_email",
    "plate",
    "vehicle_model",
    "vehicle_type",
)
# The owner's details: given by the sender being the owner ("for me", "xe của tôi") too.
OWNER_FIELDS: tuple[str, ...] = ("vehicle_owner", "owner_email")
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
MAX_LISTED_VEHICLES = 10


class VehicleOutput(BaseModel):
    """One entry of the model's `vehicles` (analyze_request.v4): one vehicle's details, when
    the email gives details for more than one."""

    model_config = ConfigDict(extra="ignore")

    vehicle_type: VehicleKind | None = None
    vehicle_owner_text: str | None = None
    # analyze_request.v5: the owner's email, and whether the sender says it is their own.
    owner_email_text: str | None = None
    owner_is_sender: bool = False
    vehicle_model_text: str | None = None
    plate_text: str | None = None


class VehicleCountOutput(BaseModel):
    """One entry of the model's `vehicle_counts`: how many vehicles of a type, and the words
    of the email that say so ("3 motorbike", "hai ô tô")."""

    model_config = ConfigDict(extra="ignore")

    vehicle_type: VehicleKind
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
    vehicle_type: VehicleKind | None
    # Defaults keep answers to analyze_request.v1 valid; v2 always sends both.
    vehicle_owner_text: str | None = None
    vehicle_model_text: str | None = None
    # analyze_request.v5: the owner's email as written, and whether the email says the
    # vehicle is the sender's own ("for me", "my car", "cho tôi"). Defaults for v1-v4.
    owner_email_text: str | None = None
    owner_is_sender: bool = False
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
    # analyze_request.v4: each vehicle's details when there are several. Empty before v4.
    vehicles: list[VehicleOutput] = Field(default_factory=list)
    # analyze_request.v6 (US-31): the latest email takes back what the thread asked for.
    # A suggestion: staff close the request. False before v6.
    withdrawn: bool = False


class VehicleCount(BaseModel):
    """How many vehicles of a type the customer asks for, checked against the email."""

    vehicle_type: VehicleType
    count: int
    text: str
    # How many of `count` are bicycles (only for `scooter`).
    bicycles: int = 0


class PlateValue(BaseModel):
    text: str
    normalized: str
    # False when the plate fails Directory's Vietnamese format check: shown as unverified.
    verified: bool


class DateValue(BaseModel):
    text: str
    # Set only when code could read the date without doubt, or from the model's relative
    # date (then `source` is "relative" and staff see it as a suggestion). "period": a part
    # of a month ("giữa tháng sau", "early next month") read by code as one day (early the
    # 1st, mid the 15th, late the last day); the draft asks the customer to confirm it.
    value: date | None
    source: Literal["text", "relative", "period"] | None
    # Day and month could be swapped (03/04): staff decide, nothing is stored as a date.
    ambiguous: bool = False
    # Both readings of an ambiguous date, day first.
    candidates: list[date] = Field(default_factory=list)
    # What the draft tells the customer about the date: `invalid`, written as a date that
    # does not exist ("31/02/2027", "15/13/2026"); `past`, already gone ("value" is set).
    problem: Literal["invalid", "past"] | None = None


class Extracted(BaseModel):
    """What the request detail shows, after the checks. Goes into `requests.extracted`."""

    vehicle_type: VehicleType | None
    # A bicycle's `plate` is the reference code gave it (`with_bicycle_references`).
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
    # The owner's email (lower case), which finds the owner in Directory on approval, and
    # whether the email says the vehicle is the sender's own: then the sender is the owner
    # and neither the name nor the email is asked for. An owner's email wins over it.
    owner_email: str | None = None
    owner_is_sender: bool = False
    # The start date leaves no full day to register the card (tomorrow or earlier, from the
    # latest email): staff are warned and decide; the date is never moved by code.
    start_date_too_soon: bool = False
    # Several vehicles in one request ("3 motorbikes and 2 cars"): one entry per type, in
    # the order of the email. Empty when the email gives no number: one vehicle of
    # `vehicle_type`. With entries, the vehicle type is known even when `vehicle_type` is
    # null (more than one type).
    vehicle_counts: list[VehicleCount] = Field(default_factory=list)
    # Two or more vehicles, one entry each in the order of the email (up to
    # MAX_LISTED_VEHICLES), each with what it still needs. Then the owner, plate and model
    # above are empty: the details are per vehicle. Empty for one vehicle (the fields above).
    vehicles: list["VehicleDetails"] = Field(default_factory=list)
    # Normalised plates given for more than one of `vehicles`: the draft asks the customer
    # to check them.
    duplicate_plates: list[str] = Field(default_factory=list)
    # A reply gave other vehicles than the request asked for (one missing, or more than
    # asked): the draft asks the customer to confirm the number of vehicles.
    count_check: "CountCheck | None" = None
    # US-31: the latest customer email says they no longer want the request (the AI's
    # reading, only on a reply in a thread). No ordinary reply is written; staff close it.
    # Follows the latest email: a later email that asks again clears it (`merge`).
    withdrawn: bool = False
    # The vehicle (or every one of `vehicles`) is a bicycle: no plate is asked for.
    bicycle: bool = False


class CountCheck(BaseModel):
    """(vehicle type, how many) the request asked for, and what a reply then gave."""

    asked: list[tuple[VehicleKind, int]]
    given: list[tuple[VehicleKind, int]]


class VehicleDetails(BaseModel):
    """One vehicle of a request for several, after the checks."""

    vehicle_type: VehicleType | None = None
    bicycle: bool = False
    vehicle_owner: str | None = None
    owner_email: str | None = None
    owner_is_sender: bool = False
    plate: PlateValue | None = None
    vehicle_model: str | None = None
    # Of VEHICLE_FIELDS, what the request type needs and this vehicle lacks.
    missing_fields: list[str] = Field(default_factory=list)


Extracted.model_rebuild()


def requested_vehicles(extracted: Extracted | None) -> list[tuple[str, int]]:
    """(vehicle type, how many) the request asks for: the counts from the email, the listed
    vehicles per type, or one vehicle of the stated type. Empty when no type is known yet."""
    if extracted is None:
        return []
    if extracted.vehicle_counts:
        return [(c.vehicle_type, c.count) for c in extracted.vehicle_counts]
    if extracted.vehicles:
        types = [v.vehicle_type for v in extracted.vehicles if v.vehicle_type]
        return [(t, types.count(t)) for t in dict.fromkeys(types)]
    if extracted.vehicle_type:
        return [(extracted.vehicle_type, 1)]
    return []


def kind_of(vehicle: "VehicleDetails | Extracted") -> VehicleKind | None:
    """What the customer calls it: `bicycle`, or else the type of its space."""
    return "bicycle" if vehicle.bicycle else vehicle.vehicle_type


def requested_kinds(extracted: Extracted | None) -> list[tuple[VehicleKind, int]]:
    """`requested_vehicles` with bicycles apart from scooters, to tell the customer."""
    if extracted is None:
        return []
    if extracted.vehicle_counts:
        kinds: list[tuple[VehicleKind, int]] = []
        for c in extracted.vehicle_counts:
            kinds += [(c.vehicle_type, c.count - c.bicycles), ("bicycle", c.bicycles)]
        return [(kind, count) for kind, count in kinds if count]
    if extracted.vehicles:
        listed = [kind for v in extracted.vehicles if (kind := kind_of(v))]
        return [(kind, listed.count(kind)) for kind in dict.fromkeys(listed)]
    single = kind_of(extracted)
    return [(single, 1)] if single else []


# The types whose bicycle is one to register or to move onto a space. For the others (a
# cancellation, a lost card) it is a vehicle BeBee has already, under its own reference.
_BICYCLE_REFERENCE_TYPES = ("new_space", "change_vehicle", "adjust_space")


def with_bicycle_references(
    extracted: Extracted, request_id: uuid.UUID, request_type: str | None
) -> Extracted:
    """Each bicycle without a reference gets one in place of its plate, so approval, the
    waitlist and the cards tell the request's bicycles apart as they do plates. Worked out
    from the request, so reading the email again gives the same ones."""
    if request_type not in _BICYCLE_REFERENCE_TYPES:
        return extracted
    used = {v.plate.normalized for v in vehicle_list(extracted) if v.plate}

    def reference(start: int) -> PlateValue:
        number = start
        while True:
            text = directory_service.bicycle_reference(f"{request_id}:{number}")
            normalized = directory_service.normalize_plate(text)
            if normalized not in used:
                used.add(normalized)
                return PlateValue(text=text, normalized=normalized, verified=True)
            number += 1

    if extracted.vehicles:
        vehicles = [
            v.model_copy(update={"plate": reference(i)}) if v.bicycle and v.plate is None else v
            for i, v in enumerate(extracted.vehicles)
        ]
        return extracted.model_copy(update={"vehicles": vehicles})
    if extracted.bicycle and extracted.plate is None:
        return extracted.model_copy(update={"plate": reference(0)})
    return extracted


def _space_type(kind: VehicleKind | None) -> VehicleType | None:
    return "scooter" if kind == "bicycle" else kind


def _is_reference(plate: PlateValue | None) -> bool:
    return plate is not None and directory_service.is_bicycle_reference(plate.normalized)


def _bicycle_and_plate(
    kind: VehicleKind | None, plate: PlateValue | None
) -> tuple[bool, PlateValue | None]:
    """Whether the email's vehicle is a bicycle, and its plate. A real plate makes it a
    scooter ("bike" often means a motorbike); anything else given as a bicycle's plate, such
    as a frame number, is dropped. A bicycle's reference quoted back is a bicycle."""
    if _is_reference(plate):
        return (False, None) if kind == "car" else (True, plate)
    if kind != "bicycle":
        return False, plate
    return (False, plate) if plate is not None and plate.verified else (True, None)


def _merged_bicycle(
    earlier: "VehicleDetails | Extracted", latest: "VehicleDetails | Extracted"
) -> tuple[bool, PlateValue | None]:
    """Bicycle or not after a reply, and the plate that goes with it: a reply that names the
    type or gives a real plate decides, and what belonged to the other kind is dropped."""
    plate = latest.plate or earlier.plate
    if latest.plate is not None:
        bicycle = _is_reference(latest.plate)
    else:
        bicycle = latest.bicycle if latest.vehicle_type else earlier.bicycle
    return bicycle, plate if bicycle == _is_reference(plate) else None


def untyped_vehicles(extracted: Extracted | None) -> int:
    """How many vehicles the request asks for whose type is not known yet; one when the
    email names no vehicle at all."""
    typed = sum(count for _, count in requested_vehicles(extracted))
    listed = len(extracted.vehicles) if extracted is not None else 0
    return max(listed, 1) - typed if typed < max(listed, 1) else 0


def vehicle_list(extracted: Extracted | None) -> list[VehicleDetails]:
    """Every vehicle of the request, in the order of the email: the listed ones, or the one
    in the single fields (empty when the email names none)."""
    if extracted is None:
        return []
    if extracted.vehicles:
        return list(extracted.vehicles)
    single = _single_vehicle(extracted)
    return [single] if _any_vehicle_value(single) else []


def for_vehicle(extracted: Extracted | None, index: int) -> Extracted | None:
    """The request's details as if it were for vehicle `index` only (approval, US-07, one
    vehicle at a time). The single fields as they are for a one-vehicle request."""
    if extracted is None or not extracted.vehicles:
        return extracted
    if not 0 <= index < len(extracted.vehicles):
        raise ValueError(f"No vehicle {index + 1} in this request.")
    vehicle = extracted.vehicles[index]
    return extracted.model_copy(
        update={
            "vehicle_type": vehicle.vehicle_type,
            "bicycle": vehicle.bicycle,
            "vehicle_owner": vehicle.vehicle_owner,
            "owner_email": vehicle.owner_email,
            "owner_is_sender": vehicle.owner_is_sender,
            "plate": vehicle.plate,
            "vehicle_model": vehicle.vehicle_model,
            "vehicles": [],
            "vehicle_counts": [],
            "duplicate_plates": [],
        }
    )


def date_to_confirm(extracted: Extracted | None) -> DateValue | None:
    """The start date code read from a part of a month: the customer confirms the day."""
    start = extracted.start_date if extracted else None
    return start if start is not None and start.source == "period" else None


def needs_asking(extracted: Extracted | None, request_type: str | None) -> bool:
    """The draft asks the customer something: missing details, a plate given for two
    vehicles, the number of vehicles when a reply gave other vehicles than asked, or the
    start date read from a part of a month (until an exact date comes)."""
    if missing_required(extracted, request_type):
        return True
    if request_type not in REGISTRATION_TYPES or extracted is None:
        return False
    return (
        bool(extracted.duplicate_plates)
        or extracted.count_check is not None
        or start_problem(extracted) is not None
        or date_to_confirm(extracted) is not None
        or ambiguous_start(extracted) is not None
    )


def start_problem(extracted: Extracted | None) -> DateValue | None:
    """The start date is not a real date, or has already passed: the draft tells the
    customer and asks for the date again."""
    start = extracted.start_date if extracted else None
    return start if start is not None and start.problem is not None else None


def ambiguous_start(extracted: Extracted | None) -> DateValue | None:
    """The start date reads two ways ("03/04/2027": 3 April or 4 March): the draft asks the
    customer to confirm the date as day/month/year, and approval waits for it."""
    start = extracted.start_date if extracted else None
    return start if start is not None and start.ambiguous and len(start.candidates) > 1 else None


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

    plate = _grounded_plate(output.plate_text, source_text, not_found)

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
    owner_email = _grounded_email(output.owner_email_text, source_text, not_found)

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
    vehicle_type, kind = _space_type(output.vehicle_type), output.vehicle_type
    if vehicle_type is None and len({c.vehicle_type for c in vehicle_counts}) == 1:
        # "2 cars" names the type even if the model left `vehicle_type` empty.
        only = vehicle_counts[0]
        vehicle_type = only.vehicle_type
        kind = "bicycle" if only.bicycles == only.count else vehicle_type
    bicycle, plate = _bicycle_and_plate(kind, plate)

    vehicles = [
        _read_vehicle(
            v.vehicle_type,
            vehicle_owner=_grounded_text(
                "vehicle_owner", v.vehicle_owner_text, source_text, not_found
            ),
            owner_email=_grounded_email(v.owner_email_text, source_text, not_found),
            owner_is_sender=v.owner_is_sender,
            plate=_grounded_plate(v.plate_text, source_text, not_found),
            vehicle_model=_grounded_text(
                "vehicle_model", v.vehicle_model_text, source_text, not_found
            ),
        )
        for v in output.vehicles
    ]
    if not any(_any_vehicle_value(v) for v in vehicles):
        # Kept by position otherwise: "vehicle 2's plate is ..." leaves vehicle 1 empty.
        vehicles = []

    extracted = Extracted(
        vehicle_type=vehicle_type,
        bicycle=bicycle,
        vehicle_counts=vehicle_counts,
        vehicle_owner=vehicle_owner,
        vehicle_model=vehicle_model,
        owner_email=owner_email,
        owner_is_sender=output.owner_is_sender,
        plate=plate,
        start_date=start_date,
        end_date=end_date,
        notice_number=notice_number,
        missing_fields=[],
        unclear=output.unclear,
        not_found=list(dict.fromkeys(not_found)),
        vehicles=vehicles,
        withdrawn=output.withdrawn,
    )
    # The union of the model's list and the code's table, so a forgetful model cannot hide
    # a gap. A field the model listed but the email has is not missing.
    listed = {f for f in output.missing_fields if f in FIELDS}
    return _finish(extracted, output.type, today, listed)


def _read_vehicle(kind: VehicleKind | None, *, plate: PlateValue | None, **details):
    bicycle, plate = _bicycle_and_plate(kind, plate)
    return VehicleDetails(vehicle_type=_space_type(kind), bicycle=bicycle, plate=plate, **details)


def for_type(extracted: Extracted, request_type: str) -> Extracted:
    """The same details, with missing fields from the code's table for another type: what
    staff see straight after a relabel, before extraction for the new type has run."""
    return _with_missing(extracted, request_type, set())


def merge(
    previous: Extracted,
    latest: Extracted,
    request_type: str,
    today: date,
    *,
    same_email: bool = False,
) -> Extracted:
    """The details after a customer reply (US-06): what the reply gives, and what earlier
    emails gave for anything the reply leaves out. A reply that gives a value again replaces
    it (the customer corrects it). Missing fields and the notice warning are worked out
    again, against the day of the reply. `same_email`: an email already in the details is
    read again (a relabel), so nothing in it answers a question asked after it."""
    before, now = _values(previous), _values(latest)
    kept: dict[str, object] = {f: now[f] if _has_value(now[f]) else before[f] for f in FIELDS}
    if _other_plate(previous.plate, latest.plate) and latest.vehicle_model is None:
        # A brand and model belong to their plate: a corrected plate does not keep the
        # earlier one, which may have come from Directory for the old plate (DC-84).
        kept["vehicle_model"] = None
    kept["bicycle"], kept["plate"] = _merged_bicycle(previous, latest)
    reply_start = latest.start_date
    known = previous.start_date
    if reply_start is None or not reply_start.ambiguous:
        pass
    elif not _date_was_asked(previous) and known and known.value in reply_start.candidates:
        # The date known already, written in a way that reads two ways (often repeated from
        # the thread): not a new date, so it is not asked about again.
        kept["start_date"] = known
    elif _date_was_asked(previous) and not same_email:
        # Every question about the start date asks for day/month/year (dd/mm/yyyy), so the
        # answer is read that way and not asked about again.
        kept["start_date"] = _past_checked(day_first(reply_start), today)
    kept["vehicle_counts"] = _merge_counts(previous.vehicle_counts, latest.vehicle_counts)
    if latest.vehicle_counts and not _has_value(now["vehicle_type"]):
        # New counts replace the earlier type: "2 cars and 1 scooter" after "a car".
        kept["vehicle_type"] = latest.vehicle_type
        kept["bicycle"] = latest.bicycle
    if latest.vehicles:
        kept["vehicles"] = _merge_vehicles(vehicle_list(previous), latest.vehicles)
    elif previous.vehicles and _any_vehicle_value(_single_vehicle(latest)):
        # A reply about one of several vehicles ("the car: ..."): it fills that vehicle,
        # matched by type, instead of being lost when the vehicles are listed again.
        kept["vehicles"] = _merge_vehicles(previous.vehicles, [_single_vehicle(latest)])
        kept.update(
            vehicle_owner=None,
            owner_email=None,
            owner_is_sender=False,
            plate=None,
            vehicle_model=None,
        )
    else:
        kept["vehicles"] = previous.vehicles
    if "owner_is_sender" not in kept:
        # "For me" is not taken back by a reply that leaves it out.
        kept["owner_is_sender"] = previous.owner_is_sender or latest.owner_is_sender
    kept["count_check"] = previous.count_check if same_email else _count_check(previous, latest)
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
    extracted = _with_missing(_arrange(extracted), request_type, listed)
    return extracted.model_copy(
        update={
            "start_date_too_soon": _too_soon(extracted.start_date, request_type, today),
            "duplicate_plates": _duplicate_plates(extracted.vehicles),
        }
    )


def _with_missing(extracted: Extracted, request_type: str, listed: set[str]) -> Extracted:
    """Missing fields for the request and, with several vehicles, for each vehicle: a
    vehicle detail is missing for the request when any vehicle lacks it."""
    required = set(REQUIRED_FIELDS[request_type])
    missing = ((listed & required) | required) - _present(extracted)
    vehicles = [
        v.model_copy(
            update={
                "missing_fields": [
                    f for f in VEHICLE_FIELDS if f in required and not _vehicle_has(v, f)
                ]
            }
        )
        for v in extracted.vehicles
    ]
    return extracted.model_copy(
        update={"missing_fields": [f for f in FIELDS if f in missing], "vehicles": vehicles}
    )


def _present(extracted: Extracted) -> set[str]:
    found = _values(extracted)
    if extracted.vehicle_counts:
        # The counts name the types, also when there are several (no single `vehicle_type`).
        found["vehicle_type"] = extracted.vehicle_counts[0].vehicle_type
    present = {f for f in FIELDS if _has_value(found[f])}
    if extracted.owner_is_sender:
        present.update(OWNER_FIELDS)
    if extracted.bicycle:
        present.add("plate")
    if extracted.vehicles:
        for f in VEHICLE_FIELDS:
            if all(_vehicle_has(v, f) for v in extracted.vehicles):
                present.add(f)
            else:
                present.discard(f)
    return present


def _vehicle_has(vehicle: VehicleDetails, field: str) -> bool:
    """The vehicle gives the detail; the owner's name and email are given by "for me", and a
    bicycle has no plate to give."""
    if field == "plate" and vehicle.bicycle:
        return True
    if field in OWNER_FIELDS and vehicle.owner_is_sender:
        return True
    return _has_value(getattr(vehicle, field))


def _arrange(extracted: Extracted) -> Extracted:
    """One vehicle keeps its details in the single fields; two or more are listed one by
    one, with the vehicles the counts ask for but the email does not describe added empty
    ("2 xe máy" and one plate: the second scooter's details are still needed)."""
    counts = extracted.vehicle_counts
    total = sum(c.count for c in counts)
    listed = list(extracted.vehicles)
    if not listed:
        if not 2 <= total <= MAX_LISTED_VEHICLES:
            return extracted
        single = _single_vehicle(extracted)
        listed = [single] if _any_vehicle_value(single) else []
    types = {c.vehicle_type for c in counts}
    if not types and extracted.vehicle_type:
        types = {extracted.vehicle_type}
    if extracted.owner_is_sender:
        # "Register my 2 scooters": every vehicle with no other owner is the sender's.
        listed = [
            v
            if v.owner_email or v.vehicle_owner
            else v.model_copy(update={"owner_is_sender": True})
            for v in listed
        ]
    if len(types) == 1:
        only = next(iter(types))
        bicycles = all(c.bicycles == c.count for c in counts) if counts else extracted.bicycle
        listed = [
            v
            if v.vehicle_type
            else v.model_copy(
                update={"vehicle_type": only, "bicycle": bicycles and v.plate is None}
            )
            for v in listed
        ]
    if 2 <= total <= MAX_LISTED_VEHICLES and len(listed) < total:
        for c in counts:
            for bicycle, count in ((False, c.count - c.bicycles), (True, c.bicycles)):
                have = sum(
                    1 for v in listed if v.vehicle_type == c.vehicle_type and v.bicycle == bicycle
                )
                listed += [
                    VehicleDetails(
                        vehicle_type=c.vehicle_type,
                        bicycle=bicycle,
                        owner_is_sender=extracted.owner_is_sender,
                    )
                    for _ in range(count - have)
                ]
        listed = listed[: max(total, len(extracted.vehicles))]
    listed = listed[:MAX_LISTED_VEHICLES]
    if len(listed) < 2:
        # One vehicle after all: its details go in the single fields.
        update: dict[str, object] = {"vehicles": []}
        if listed:
            for f in VEHICLE_FIELDS:
                if getattr(extracted, f) is None:
                    update[f] = getattr(listed[0], f)
            update["owner_is_sender"] = extracted.owner_is_sender or listed[0].owner_is_sender
            update["bicycle"] = extracted.bicycle or listed[0].bicycle
        return extracted.model_copy(update=update)
    kinds = {v.vehicle_type for v in listed}
    return extracted.model_copy(
        update={
            "vehicles": listed,
            "vehicle_owner": None,
            "owner_email": None,
            "owner_is_sender": False,
            "plate": None,
            "vehicle_model": None,
            "vehicle_type": next(iter(kinds)) if len(kinds) == 1 else None,
            "bicycle": all(v.bicycle for v in listed),
        }
    )


def _single_vehicle(extracted: Extracted) -> VehicleDetails:
    return VehicleDetails(
        vehicle_type=extracted.vehicle_type,
        bicycle=extracted.bicycle,
        vehicle_owner=extracted.vehicle_owner,
        owner_email=extracted.owner_email,
        owner_is_sender=extracted.owner_is_sender,
        plate=extracted.plate,
        vehicle_model=extracted.vehicle_model,
    )


def _any_vehicle_value(vehicle: VehicleDetails) -> bool:
    return any(
        getattr(vehicle, f) is not None
        for f in ("vehicle_owner", "owner_email", "plate", "vehicle_model")
    )


def _date_was_asked(previous: Extracted) -> bool:
    """The draft before this reply asked for the start date (missing, read two ways, read
    from a part of a month, not a real date or already past): always as dd/mm/yyyy."""
    start = previous.start_date
    return (
        start is None
        or start.value is None
        or start.ambiguous
        or start.problem is not None
        or start.source == "period"
    )


def _count_check(previous: Extracted, latest: Extracted) -> CountCheck | None:
    """A reply that numbers or lists its vehicles is compared with what the request asked
    for, per type: one missing, or more than asked, and the customer is asked to confirm
    the number, once. A reply that says nothing about the vehicles keeps the check; the
    next reply about them (counts, a list or one vehicle's details) is the answer and
    clears it, and so does a reply that matches the request."""
    about_vehicles = bool(latest.vehicle_counts or latest.vehicles) or _any_vehicle_value(
        _single_vehicle(latest)
    )
    if not about_vehicles:
        return previous.count_check
    if previous.count_check is not None:
        return None
    given = requested_kinds(latest) if latest.vehicle_counts or latest.vehicles else []
    if not given:
        # One vehicle's details, or vehicles with no type: nothing to compare.
        return None
    asked = requested_kinds(previous)
    if not asked or dict(given) == dict(asked):
        return None
    return CountCheck(asked=asked, given=given)


def _merge_counts(earlier: list[VehicleCount], latest: list[VehicleCount]) -> list[VehicleCount]:
    """Per type: the reply's count wins for the types it names, and a type it does not name
    keeps the earlier count. "1 car and 5 motorbikes", then a reply listing the 5 motorbikes
    only, is still 1 car and 5 motorbikes: the car is asked about, never dropped. Bicycles
    and scooters are counted together, but named apart in the same way."""
    named = {c.vehicle_type: c for c in latest}
    merged = [
        _merge_count(c, named.pop(c.vehicle_type)) if c.vehicle_type in named else c
        for c in earlier
    ]
    return merged + list(named.values())


def _merge_count(earlier: VehicleCount, latest: VehicleCount) -> VehicleCount:
    bicycles = latest.bicycles or earlier.bicycles
    others = (latest.count - latest.bicycles) or (earlier.count - earlier.bicycles)
    if bicycles + others == latest.count:
        return latest
    return latest.model_copy(update={"count": bicycles + others, "bicycles": bicycles})


def _merge_vehicles(
    earlier: list[VehicleDetails], latest: list[VehicleDetails]
) -> list[VehicleDetails]:
    """Vehicle by vehicle, in the order of the emails: "xe số 2" in the reply is the second
    vehicle of the first email. A reply vehicle of another type than the one in its place
    fills the next earlier vehicle of its own type instead, so a scooter never overwrites
    the car (the customer may number only the vehicles they write about). The earlier
    order is kept, and reply vehicles with no place are added at the end. A reply vehicle
    whose plate an earlier vehicle has is that vehicle, wherever it stands ("register the
    first and the third")."""
    merged = list(earlier)
    used: set[int] = set()
    extra: list[VehicleDetails] = []

    def fits(i: int, vehicle: VehicleDetails) -> bool:
        kind, wanted = kind_of(earlier[i]), kind_of(vehicle)
        return i not in used and (kind is None or wanted is None or kind == wanted)

    by_plate = {
        position: i
        for position, vehicle in enumerate(latest)
        for i, known in enumerate(earlier)
        if vehicle.plate and known.plate and vehicle.plate.normalized == known.plate.normalized
    }
    if len(set(by_plate.values())) < len(by_plate):
        # The same plate twice: placed in order, and the customer is asked about it.
        by_plate = {}
    used.update(by_plate.values())
    for position, vehicle in enumerate(latest):
        if position in by_plate:
            place = by_plate[position]
        elif position < len(earlier) and fits(position, vehicle):
            place = position
        else:
            place = next((i for i in range(len(earlier)) if fits(i, vehicle)), None)
        if place is None:
            extra.append(vehicle)
            continue
        used.add(place)
        merged[place] = _merge_vehicle(earlier[place], vehicle)
    return merged + extra


def _merge_vehicle(earlier: VehicleDetails | None, latest: VehicleDetails) -> VehicleDetails:
    if earlier is None:
        return latest
    merged = {
        f: getattr(latest, f) if getattr(latest, f) is not None else getattr(earlier, f)
        for f in VEHICLE_FIELDS
    }
    if _other_plate(earlier.plate, latest.plate) and latest.vehicle_model is None:
        merged["vehicle_model"] = None
    merged["bicycle"], merged["plate"] = _merged_bicycle(earlier, latest)
    return VehicleDetails(
        **merged, owner_is_sender=earlier.owner_is_sender or latest.owner_is_sender
    )


def _other_plate(earlier: PlateValue | None, latest: PlateValue | None) -> bool:
    """The reply gives a plate that is not the one the earlier emails gave."""
    return earlier is not None and latest is not None and earlier.normalized != latest.normalized


def _duplicate_plates(vehicles: list[VehicleDetails]) -> list[str]:
    plates = [v.plate.normalized for v in vehicles if v.plate and v.plate.normalized]
    return [p for p in dict.fromkeys(plates) if plates.count(p) > 1]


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
        # An ambiguous or invalid date still needs an answer, but it is not missing from
        # the email: the draft asks about it on its own line.
        return value.value is not None or value.ambiguous or value.problem is not None
    return value is not None


def _vehicle_counts(
    outputs: list[VehicleCountOutput], source_text: str, not_found: list[str]
) -> list[VehicleCount]:
    """The counts the email really gives: the words must be in it, a number written in
    digits must be the count, and one entry per kind (the first). Anything else is dropped
    and `vehicle_counts` noted as not found. Bicycles are counted with the scooters."""
    counts: list[VehicleCount] = []
    kinds: set[VehicleKind] = set()
    dropped = False
    for output in outputs:
        text = " ".join(output.count_text.split())
        digits = re.findall(r"\d+", text)
        if (
            not text
            or not _text_in(text, source_text)
            or not 1 <= output.count <= MAX_VEHICLE_COUNT
            or (digits and [int(d) for d in digits] != [output.count])
            or output.vehicle_type in kinds
        ):
            dropped = True
            continue
        kinds.add(output.vehicle_type)
        vehicle_type = _space_type(output.vehicle_type)
        assert vehicle_type is not None
        bicycles = output.count if output.vehicle_type == "bicycle" else 0
        at = next((i for i, c in enumerate(counts) if c.vehicle_type == vehicle_type), None)
        if at is None:
            counts.append(
                VehicleCount(
                    vehicle_type=vehicle_type, count=output.count, text=text, bicycles=bicycles
                )
            )
            continue
        first = counts[at]
        counts[at] = VehicleCount(
            vehicle_type=vehicle_type,
            count=first.count + output.count,
            text=f"{first.text}, {text}",
            bicycles=first.bicycles + bicycles,
        )
    if dropped:
        not_found.append("vehicle_counts")
    return counts


def _grounded_plate(
    plate_text: str | None, source_text: str, not_found: list[str]
) -> PlateValue | None:
    if not plate_text:
        return None
    if not _plate_in(plate_text, source_text):
        not_found.append("plate")
        return None
    normalized = directory_service.normalize_plate(plate_text)
    return PlateValue(
        text=plate_text.strip(),
        normalized=normalized,
        verified=directory_service.check_plate_format(normalized),
    )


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


def _grounded_email(value: str | None, source_text: str, not_found: list[str]) -> str | None:
    """The owner's email as written in the email, lower case; anything that is not an email
    address, or not in the email, is dropped."""
    value = value.strip().strip("<>").strip() if value else None
    if not value:
        return None
    if not _EMAIL.match(value) or not _text_in(value, source_text):
        not_found.append("owner_email")
        return None
    return value.casefold()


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
    if parsed.ambiguous:
        # A registration starts or ends from today on: a reading already past is not meant
        # ("01/12/2026" read in late 2026 cannot be 12 January 2026).
        upcoming = [d for d in parsed.candidates if d >= today]
        if len(upcoming) == 1:
            return DateValue(text=parsed.text, value=upcoming[0], source="text")
        if not upcoming and parsed.candidates:
            # Both readings past: read day first, and the customer is told it has passed.
            return _past_checked(day_first(parsed), today)
        return parsed
    if parsed.value is not None:
        return _past_checked(parsed, today)
    if parsed.problem is not None:
        return parsed
    if relative is not None and _plausible(relative, today):
        return DateValue(text=parsed.text, value=relative, source="relative")
    return parsed


def day_first(value: DateValue) -> DateValue:
    """An ambiguous date read day first, as BeBee writes dates and as the customer was asked
    to (dd/mm/yyyy). Any other date unchanged."""
    if not value.ambiguous or not value.candidates:
        return value
    return DateValue(text=value.text, value=value.candidates[0], source="text")


def _past_checked(value: DateValue, today: date) -> DateValue:
    """A date read from the text and already past is kept, marked `past` for the draft."""
    if value.value is not None and value.source == "text" and value.value < today:
        return value.model_copy(update={"problem": "past"})
    return value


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


# A part of a month, read as one day: early the 1st, mid the 15th, late the last day.
# "đầu / giữa / cuối tháng này / sau / tới / 12" (also without accents), "early / mid /
# end of next month", "mid-December", "the beginning of January".
_PART_WORDS = {
    "đầu": "early",
    "dau": "early",
    "giữa": "mid",
    "giua": "mid",
    "cuối": "late",
    "cuoi": "late",
    "early": "early",
    "beginning": "early",
    "start": "early",
    "mid": "mid",
    "middle": "mid",
    "late": "late",
    "end": "late",
}
_MONTH_PARTS = (
    re.compile(
        r"(?P<part>đầu|giữa|cuối|dau|giua|cuoi)\s+th[aá]ng\s*"
        r"(?:(?P<rel>này|nay|sau|tới|toi|tơi)|(?P<n>\d{1,2})(?!\s*[/.\-]\d))"
    ),
    re.compile(
        r"\b(?:the\s+)?(?P<part>early|beginning|start|mid|middle|late|end)(?:\s*-\s*|\s+of\s+|\s+)"
        rf"(?:the\s+)?(?:(?P<rel>this|next)\s+month|(?P<m>{_MONTH}))\b"
    ),
)
_NEXT = ("sau", "tới", "toi", "tơi", "next")


def _month_part(folded: str, today: date) -> date | None:
    for pattern in _MONTH_PARTS:
        found = pattern.search(folded)
        if not found:
            continue
        groups = found.groupdict()
        if groups.get("rel"):
            month, year = today.month + (1 if groups["rel"] in _NEXT else 0), today.year
            if month == 13:
                month, year = 1, year + 1
        else:
            month = int(groups["n"]) if groups.get("n") else _MONTHS[groups["m"]]
            if not 1 <= month <= 12:
                return None
            year = today.year + (1 if month < today.month else 0)
        part = _PART_WORDS[groups["part"]]
        if part == "early":
            return date(year, month, 1)
        if part == "mid":
            return date(year, month, 15)
        following = date(year + month // 12, month % 12 + 1, 1)
        return following - timedelta(days=1)
    return None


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
            return _read(text, value)
    part = _month_part(folded, today)
    if part is not None:
        return DateValue(text=text, value=part, source="period")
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
    return _read(text, readings[0])


def _read(text: str, value: date | None) -> DateValue:
    """A date written in full: its value, or `invalid` when no such day exists."""
    if value is None:
        return DateValue(text=text, value=None, source=None, problem="invalid")
    return DateValue(text=text, value=value, source="text")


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
