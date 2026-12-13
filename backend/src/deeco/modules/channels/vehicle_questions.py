"""What a Change vehicle, Adjust space or Cancel space reply asks about the vehicle (DC-51).

Worked out by code, never by the AI, from the customer's emails and Parking and Directory:

- Which vehicle: the company has several vehicles with a space and the emails name none of
  them, neither by a plate parked now, nor by a space number (#87), nor by the owner's name,
  and the sender does not hold exactly one space themselves: the reply asks for the current
  plate (never the space number since DC-98: customers rarely know it), and the owner's
  name only when no one at the company holds several spaces (then a name does not say
  which). An email may name several (cancel
  two spaces, change two scooters): each is found, and nothing is asked. A member (not an
  administrator) with one space means that space (DC-84), as the Change vehicle proposal
  already takes it, unless the emails name a plate.
- A plate that holds no space (Cancel and Adjust space, DC-53): the emails name a plate of
  the company's that is in Directory but holds no space; the reply says so and asks for the
  plate that holds the space, instead of asking "which vehicle" again.
- The new vehicle (Adjust space): the move is to a space of the other type and its holder
  has no vehicle of that type in Directory, nor do the emails give its plate and brand and
  model: the reply asks for them, since staff cannot approve the move without that vehicle.

The questions join the missing details (`{{missing_details}}`), so the draft is an ask
(`replies.ASK_INSTRUCTIONS`), sent like the other asks (DC-41) and the request waits on the
customer. The same matching rule shows the found vehicle in the staff app
(`frontend/src/features/requests/vehicle-match.ts`): keep the two in step.
"""

import re
import unicodedata
import uuid
from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from deeco.modules.channels import quoting
from deeco.modules.channels.analysis import Extracted
from deeco.modules.channels.models import Request, RequestMessage
from deeco.modules.directory import service as directory
from deeco.modules.parking import service as parking
from deeco.modules.parking.schemas import ParkedVehicle

# The request types whose reply may ask, and the kind of change each one is.
KINDS: dict[str, str] = {
    "change_vehicle": "vehicle",
    "adjust_space": "adjust",
    "cancel_space": "cancel",
}

# Customer-facing, in the reply language; `**` is bold in the sent email (`rich_text.py`).
# What the question is about, per kind of change.
_WHICH_SUBJECT: dict[str, dict[str, str]] = {
    "vehicle": {
        "vi": "về phương tiện cần thay thế",
        "en": "of the vehicle to be replaced",
    },
    "adjust": {
        "vi": "về phương tiện có chỗ đậu cần điều chỉnh",
        "en": "of the vehicle whose space is to be adjusted",
    },
    "cancel": {
        "vi": "về phương tiện có chỗ đậu cần hủy",
        "en": "of the vehicle whose space is to be cancelled",
    },
}

# The emails name a plate of the company's that is in Directory but holds no space (DC-53):
# asking "which vehicle" again would only repeat what the customer already gave, so the
# reply says that plate has no space and asks for the one that does. `{plates}` is filled by
# code from Directory.
NO_SPACE: dict[str, dict[str, str]] = {
    "adjust": {
        "vi": "Ban quản lý chưa tìm thấy chỗ đậu nào đang đăng ký cho xe {plates}. Kính mong "
        "Quý khách vui lòng kiểm tra lại và cung cấp **biển số xe hiện đang có chỗ đậu** cần "
        "điều chỉnh.",
        "en": "We could not find a parking space currently registered for vehicle {plates}. "
        "Please kindly check and provide the **license plate number of the vehicle that holds "
        "the space** to be adjusted.",
    },
    "cancel": {
        "vi": "Ban quản lý chưa tìm thấy chỗ đậu nào đang đăng ký cho xe {plates}. Kính mong "
        "Quý khách vui lòng kiểm tra lại và cung cấp **biển số xe hiện đang có chỗ đậu** cần "
        "hủy.",
        "en": "We could not find a parking space currently registered for vehicle {plates}. "
        "Please kindly check and provide the **license plate number of the vehicle that holds "
        "the space** to be cancelled.",
    },
}


def which_vehicle(kind: str, language: str, *, with_owner: bool = True) -> str:
    """The "which vehicle" question (#87): the current plate, and the owner's full name when
    that alone says which. Never the space number (DC-98): code numbers the spaces, so
    customers rarely know theirs. One they write anyway is still matched."""
    subject = _WHICH_SUBJECT[kind][language]
    if language == "vi":
        asked = (
            "**biển số xe hiện đang đăng ký** gửi tại bãi hoặc **họ và tên chủ phương tiện**"
            if with_owner
            else "**biển số xe hiện đang đăng ký** gửi tại bãi"
        )
        return (
            "Để có cơ sở xử lý yêu cầu, kính mong Quý khách vui lòng cung cấp thêm thông tin "
            f"{subject}, cụ thể là {asked}."
        )
    asked = (
        "its **current license plate number** or the **full name of the registered vehicle owner**"
        if with_owner
        else "its **current license plate number**"
    )
    return f"Please kindly provide the details {subject} by specifying {asked}."


NEW_VEHICLE: dict[str, dict[str, str]] = {
    "car": {
        "vi": "Để có cơ sở xử lý yêu cầu chuyển sang chỗ đậu ô tô, kính mong Quý khách vui "
        "lòng cung cấp thêm thông tin về xe ô tô sẽ gửi tại bãi, cụ thể là **biển số xe** và "
        "**hãng và dòng xe** (ví dụ: Toyota Vios).",
        "en": "To process your request for a car space, please kindly provide the details of "
        "the car to be parked, namely its **license plate number** and its **make and model** "
        "(for example, Toyota Vios).",
    },
    "scooter": {
        "vi": "Để có cơ sở xử lý yêu cầu chuyển sang chỗ đậu xe máy, kính mong Quý khách vui "
        "lòng cung cấp thêm thông tin về xe máy sẽ gửi tại bãi, cụ thể là **biển số xe** và "
        "**hãng và dòng xe** (ví dụ: Honda Lead).",
        "en": "To process your request for a scooter space, please kindly provide the details "
        "of the scooter to be parked, namely its **license plate number** and its **make and "
        "model** (for example, Honda Lead).",
    },
}

# A plate shorter than this is not looked for inside the text: too many false matches.
_MIN_PLATE = 6


def questions(
    session: Session, request: Request, extracted: Extracted | None, language: str
) -> list[str]:
    """The questions about the vehicle for this request's reply, in `language` ("vi" or
    "en"); empty when there is nothing to ask. Reads only."""
    kind = KINDS.get(request.type or "")
    if kind is None or request.company_id is None:
        return []
    rows = parking.list_vehicles(
        session,
        request.tenant_id,
        on_date=parking.tenant_today(),
        company_id=request.company_id,
        limit=500,
    )
    if not rows:
        return []
    texts = _customer_texts(session, request)
    # Change vehicle: a plate in Directory may be the new vehicle, so it is not told.
    unparked = named_without_space(session, request, rows, texts) if kind in NO_SPACE else []
    found = match_vehicles(
        rows,
        texts,
        extracted,
        new_plate_read=kind == "vehicle",
        # An email naming a plate names a vehicle: the sender's own space is not assumed.
        sender_member_id=None if unparked else _member_sender(session, request),
    )
    if not found:
        if unparked:
            plates = ", ".join(f"**{plate}**" for plate in unparked)
            return [NO_SPACE[kind][language].format(plates=plates)]
        shared = len({r.member_id for r in rows}) < len(rows)
        return [which_vehicle(kind, language, with_owner=not shared)]
    if kind == "adjust" and any(
        _needs_new_vehicle(session, request, chosen, extracted, rows) for chosen in found
    ):
        new_type = extracted.vehicle_type if extracted else None
        return [NEW_VEHICLE[str(new_type)][language]]
    return []


def match_vehicle(
    rows: Sequence[ParkedVehicle],
    texts: Sequence[str],
    extracted: Extracted | None,
    *,
    new_plate_read: bool = False,
) -> ParkedVehicle | None:
    """The one vehicle the emails name (`match_vehicles`), or None when they name none or
    several."""
    found = match_vehicles(rows, texts, extracted, new_plate_read=new_plate_read)
    return found[0] if len(found) == 1 else None


def match_vehicles(
    rows: Sequence[ParkedVehicle],
    texts: Sequence[str],
    extracted: Extracted | None,
    *,
    new_plate_read: bool = False,
    sender_member_id: uuid.UUID | None = None,
) -> list[ParkedVehicle]:
    """The vehicles the emails name, newest email first: the plates parked now and the space
    numbers (#87) written in the newest email that writes any, plates first, each in the
    order written; else the owners' names (the
    ones the AI read, or, when it read none, holders' names in the text), counted only for
    an owner with one vehicle; else the sender's own space when they hold exactly one
    (DC-84). The company's only vehicle when it has one. Empty when none is found.
    `new_plate_read`: Change vehicle, where the plates the AI read are the new vehicles."""
    if len(rows) == 1:
        return [rows[0]]
    found = written_vehicles(rows, texts, extracted, new_plate_read=new_plate_read)
    if found:
        return found

    owners = [extracted.vehicle_owner] if extracted and extracted.vehicle_owner else []
    owners += [
        v.vehicle_owner for v in (extracted.vehicles if extracted else []) if v.vehicle_owner
    ]
    plain_owners = [_plain(o) for o in owners]
    plain_texts = [] if plain_owners else [_plain(t) for t in texts]
    by_owner: dict[str, list[ParkedVehicle]] = {}
    for r in rows:
        name = _plain(r.member_name or "")
        if not name:
            continue
        if any(
            o == name or _has_words(name, o) or _has_words(o, name) for o in plain_owners
        ) or any(_has_words(t, name) for t in plain_texts):
            by_owner.setdefault(name, []).append(r)
    found = [held[0] for held in by_owner.values() if len(held) == 1]
    if found or by_owner or sender_member_id is None:
        # Only an email that names no one means the sender's own space.
        return found
    own = [r for r in rows if r.member_id == sender_member_id]
    return own if len(own) == 1 else []


def written_vehicles(
    rows: Sequence[ParkedVehicle],
    texts: Sequence[str],
    extracted: Extracted | None,
    *,
    new_plate_read: bool = False,
) -> list[ParkedVehicle]:
    """The rows the newest email that writes any names by the plate parked on them or by
    their space number (#87), plates first, each in the order written. Names and the
    sender's own space are not looked at. `new_plate_read`: Change vehicle, where the
    plates the AI read are the new vehicles, not the ones on the spaces."""
    new_plates = set()
    if new_plate_read and extracted:
        new_plates = {
            p.normalized
            for p in [extracted.plate, *(v.plate for v in extracted.vehicles)]
            if p is not None
        }
    for text in texts:
        flat = re.sub(r"[^A-Z0-9]", "", directory.normalize_plate(text))
        hits = [
            (flat.index(plate), r)
            for r in rows
            if (plate := directory.normalize_plate(r.plate)) not in new_plates
            and len(plate) >= _MIN_PLATE
            and plate in flat
        ]
        found = [r for _, r in sorted(hits, key=lambda hit: hit[0])]
        found += _spaces_named(text, [r for r in rows if r not in found])
        if found:
            return found
    return []


def named_without_space(
    session: Session,
    request: Request,
    rows: Sequence[ParkedVehicle],
    texts: Sequence[str],
) -> list[str]:
    """The company's Directory plates the newest email that writes any names, that hold no
    space now (none of `rows`), as Directory writes them, in the order written. Reads only."""
    if request.company_id is None:
        return []
    parked = {directory.normalize_plate(r.plate) for r in rows}
    owned = [
        v
        for v in directory.list_vehicles(
            session, request.tenant_id, company_id=request.company_id, include_inactive=False
        )
        if v.plate not in parked and len(v.plate) >= _MIN_PLATE
    ]
    for text in texts:
        flat = re.sub(r"[^A-Z0-9]", "", directory.normalize_plate(text))
        hits = sorted((flat.index(v.plate), v.plate_raw) for v in owned if v.plate in flat)
        if hits:
            return list(dict.fromkeys(plate for _, plate in hits))
    return []


def _spaces_named(text: str, rows: Sequence[ParkedVehicle]) -> list[ParkedVehicle]:
    """The rows whose space number the text writes, in the order written. Two numbers that
    differ only by a dash ("B01-S0001" and "B01-S-0001") match the same words: the one
    written exactly as in the text wins, and with none written exactly, neither is taken."""
    at: dict[int, list[tuple[str, ParkedVehicle]]] = {}
    for r in rows:
        number = getattr(r, "space_number", None)
        pattern = _space_pattern(number)
        match = pattern.search(text) if pattern else None
        if match is not None:
            at.setdefault(match.start(), []).append((match.group(0), r))
    named: list[ParkedVehicle] = []
    for start in sorted(at):
        found = at[start]
        if len(found) > 1:
            found = [(w, r) for w, r in found if w.casefold() == r.space_number.casefold()]
        if len(found) == 1:
            named.append(found[0][1])
    return named


def _space_pattern(number: str | None) -> re.Pattern[str] | None:
    """A space number as a customer writes it: case, spaces, dots and dashes aside ("C1-02",
    "c1 02", "C102"), never inside a longer word or plate. None for a number too plain to
    look for (it needs a letter and a digit, three characters at least)."""
    parts = re.findall(r"[A-Za-z0-9]+", number or "")
    joined = "".join(parts)
    if len(joined) < 3 or not re.search(r"[A-Za-z]", joined) or not re.search(r"\d", joined):
        return None
    body = r"[\s._/-]*".join(re.escape(p) for p in parts)
    return re.compile(rf"(?<![A-Za-z0-9]){body}(?![A-Za-z0-9])", re.IGNORECASE)


def _needs_new_vehicle(
    session: Session,
    request: Request,
    chosen: ParkedVehicle,
    extracted: Extracted | None,
    rows: Sequence[ParkedVehicle],
) -> bool:
    """A move to the other type with no vehicle of that type to put on the new space."""
    new_type = extracted.vehicle_type if extracted else None
    if new_type is None or new_type == _type(chosen.vehicle_type):
        return False
    owned = directory.list_vehicles(
        session, request.tenant_id, member_id=chosen.member_id, include_inactive=False
    )
    if any(_type(v.vehicle_type) == new_type for v in owned):
        return False
    # The emails already describe it: a plate that is not one parked now, and its model.
    parked = {directory.normalize_plate(r.plate) for r in rows}
    plate = extracted.plate if extracted else None
    given = plate is not None and plate.normalized not in parked
    return not (given and extracted is not None and extracted.vehicle_model)


def _member_sender(session: Session, request: Request) -> uuid.UUID | None:
    """The sender, when they are a plain member: a member may ask only about their own
    vehicles, so their one space is the one meant. An administrator often writes for the
    company ("cancel one of our spaces"), so their own space is not assumed."""
    if request.member_id is None:
        return None
    member = directory.get_member(session, request.tenant_id, request.member_id)
    return member.id if member is not None and member.role == "member" else None


def _customer_texts(session: Session, request: Request) -> list[str]:
    """The customer's emails, newest first, without the earlier emails they quote."""
    bodies = session.scalars(
        select(RequestMessage.body_text)
        .where(
            RequestMessage.tenant_id == request.tenant_id,
            RequestMessage.request_id == request.id,
            RequestMessage.direction == "in",
            RequestMessage.has_text.is_(True),
        )
        .order_by(RequestMessage.received_at.desc(), RequestMessage.created_at.desc())
    ).all()
    return [quoting.quoted_part_removed(b) or b for b in bodies]


def _plain(text: str) -> str:
    """Lower case, accents and đ removed, single spaces: "Trần  Văn Đức" -> "tran van duc"."""
    text = text.replace("đ", "d").replace("Đ", "D")
    text = "".join(c for c in unicodedata.normalize("NFD", text) if unicodedata.category(c) != "Mn")
    return re.sub(r"[^a-z0-9]+", " ", text.casefold()).strip()


def _has_words(text: str, words: str) -> bool:
    return bool(words) and f" {words} " in f" {text} "


def _type(value: object) -> str:
    """The type as text ("car" or "scooter"), from Parking's enum or Directory's text."""
    return str(getattr(value, "value", value))
