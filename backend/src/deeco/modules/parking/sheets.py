"""The Parking spaces sheet of the data import (#79, DC-98): zones, their places, and who
holds a place now.

The `imports` module reads the workbook and hands Parking this sheet. `check_spaces` checks
every row against the file and the saved data and returns a plan grouped by zone; `load_zone`
saves one zone's rows, each in a savepoint, and never commits: the caller commits once per
zone and then calls `offer_new_spaces`, so the queue is offered only the new places that are
still free once their holders are placed (US-09).

Rules (issue #79, DC-98 decision 10):
- Zones match by name ignoring case and extra spaces. A new zone takes the vehicle type given
  on its rows, and its name must be a space number prefix (`zone_prefix_problem`); it is saved
  in capitals.
- There is no space number: code numbers the spaces (`B1-001`). Places is the zone's total,
  given on any one of its rows (two different values is an error on the later row). Without
  it a new zone gets one place per row and a saved zone keeps its places.
- A row with a Holder plate also makes a registration on the zone's next free place
  (`service.first_free_space`, leaving out the places earlier rows take), its own result, so
  the place still loads when the registration cannot. The registration goes through
  Parking's approval rules: no overlap on the vehicle, the company's space limit. When the
  holders need more free places than the zone has, it grows by the shortfall (a warning on
  the Places row), but never past `MAX_ZONE_PLACES`: then none of the zone's rows loads (an
  error on the Places row). A Places below the current count is applied after the holders
  are placed.
  The same vehicle, zone and start date as a saved registration is Matched; an import never
  ends, moves or voids one.
- No card code means no card: a card is never taken from stock.
- Messages are English. The import checks the rules itself; a service error that still
  reaches a row (something changed since the check) is reported in English.
"""

import uuid
from dataclasses import dataclass, field
from datetime import date

from pydantic import ValidationError
from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from deeco.core.exceptions import (
    BusinessRuleError,
    ConfirmationRequiredError,
    ConflictError,
    NotFoundError,
)
from deeco.modules.directory import service as directory
from deeco.modules.parking import service
from deeco.modules.parking.models import (
    WAITLIST_ACTIVE,
    Allocation,
    Card,
    Space,
    WaitlistEntry,
    Zone,
)
from deeco.modules.parking.schemas import (
    MAX_ZONE_PLACES,
    ZONE_NAME_MAX,
    AllocationCreate,
    VehicleType,
    zone_prefix_problem,
)
from deeco.shared.spreadsheet import (
    MAX_TEXT,
    Column,
    ParsedSheet,
    RetiredColumn,
    RowResult,
    SheetRow,
    SheetSpec,
    day,
    fold,
    is_number,
    same_text,
    text,
)

SPACES = SheetSpec(
    kind="spaces",
    label="Parking spaces",
    sheet_names=("Parking space", "Spaces", "Space", "Chỗ đậu", "Chỗ đỗ", "Chỗ đậu xe"),
    linked_label="Registration",
    columns=(
        Column(
            "zone",
            "Zone",
            ("Khu", "Khu vực", "Zone name"),
            required=True,
            hint="The zone, as on the Parking spaces page. A zone that is not saved yet is "
            "added, with the Vehicle type of its rows: letters without accents, digits and -, "
            f"with a letter, at most {ZONE_NAME_MAX} characters. Code numbers its spaces "
            "(S2-001, S2-002...).",
            example="S2",
            width=16,
        ),
        Column(
            "vehicle_type",
            "Vehicle type",
            ("Loại xe", "Type", "Loại chỗ"),
            hint="car or scooter. Needed only for a zone that is not saved yet: a saved zone "
            "keeps its own type.",
            example="scooter",
            choices=("car", "scooter"),
            width=14,
        ),
        Column(
            "places",
            "Places",
            ("Số chỗ đậu", "Sức chứa", "Số lượng chỗ", "Tổng số chỗ", "Capacity"),
            hint=f"The zone's number of places, 0 to {MAX_ZONE_PLACES}, on any one of its rows "
            "(or the same on each). Empty: a new zone gets one place per row, a saved zone "
            "keeps its places. The zone grows when its holders need more free places.",
            example="20",
            width=10,
        ),
        Column(
            "plate",
            "Holder plate",
            ("Biển số người giữ", "Xe giữ chỗ", "Holder"),
            text_only=True,
            hint="The plate of a vehicle that holds a place in this zone now: saved in "
            "Directory or on the Vehicles sheet. It takes the zone's next free place. Leave "
            "empty for a free place; the next four columns then stay empty too.",
            example="59-F5 678.12",
            width=16,
        ),
        Column(
            "card_code",
            "Card code",
            ("Mã thẻ", "Card"),
            text_only=True,
            hint="The building's card for this vehicle, if it has one: issued from stock, or "
            "added when it is not saved yet. Empty means no card; a card is never taken from "
            "stock by itself.",
            example="0413",
            width=14,
        ),
        Column(
            "card_issued_on",
            "Card issued on",
            ("Ngày cấp thẻ",),
            hint="dd/mm/yyyy. When the building gave the card; empty means the start date. "
            "The 6-month chip warranty counts from it.",
            example="01/06/2026",
            is_date=True,
            width=16,
        ),
        Column(
            "start_date",
            "Start date",
            ("Ngày bắt đầu", "Từ ngày"),
            hint="dd/mm/yyyy. Required with a holder: the real contract start, which Billing "
            "charges the first month from (not the go-live day). It may be in the past.",
            example="01/06/2026",
            is_date=True,
            width=14,
        ),
        Column(
            "end_date",
            "End date",
            ("Ngày kết thúc", "Đến ngày"),
            hint="dd/mm/yyyy. Empty while the registration goes on. Today or later, and not "
            "before the start date.",
            example="",
            is_date=True,
            width=14,
        ),
    ),
    # Files made before DC-98 list one space per row with its number.
    retired=(
        RetiredColumn(
            ("Space number", "Số chỗ", "Chỗ", "Mã chỗ", "Space"),
            "Space number is ignored: code numbers the spaces (B1-001). Each holder takes the "
            "next free place in its zone.",
        ),
    ),
)

_VEHICLE_TYPES = {
    "car": "car",
    "o to": "car",
    "oto": "car",
    "xe hoi": "car",
    "xe 04 banh": "car",
    "4 banh": "car",
    "scooter": "scooter",
    "motorbike": "scooter",
    "xe may": "scooter",
    "xe 02 banh": "scooter",
    "2 banh": "scooter",
}
_TYPE_NAMES = {"car": "car", "scooter": "scooter"}
_HOLDER_FIELDS = (
    ("card_code", "Card code"),
    ("card_issued_on", "Card issued on"),
    ("start_date", "Start date"),
    ("end_date", "End date"),
)
_CARD_STATUS_NAMES = {
    "locked": "locked",
    "lost": "lost",
    "damaged": "damaged",
    "retired": "retired",
}
_WILL_LOAD = ("new", "matched", "filled")


# The plan


@dataclass
class FileVehicle:
    """A Vehicles-sheet row of the same file, as the holder check needs it: the import's
    Directory plan, without Directory's types."""

    row: int
    will_load: bool  # new, matched or filled; otherwise its error skips the registration
    vehicle_type: str | None
    company: str  # the company's name, for messages
    company_id: uuid.UUID | None  # None for a company the Companies sheet adds
    # A new company's space limits from the Companies sheet (car, scooter): None is no limit.
    space_limits: dict[str, int | None] = field(default_factory=dict)


@dataclass
class HolderPlan:
    result: RowResult  # the registration's own result (the row's `linked`)
    plate: str  # normalised
    vehicle_type: str
    company: str
    company_id: uuid.UUID | None
    vehicle_id: uuid.UUID | None  # None for a vehicle the Vehicles sheet adds
    start: date
    end: date | None
    card_code: str | None
    card_issued_on: date | None
    space_limits: dict[str, int | None] | None = None  # a new company's (FileVehicle)


@dataclass
class PlacePlan:
    """One row: a place in its zone, and the holder registered on it."""

    row: SheetRow
    holder: HolderPlan | None = None
    # The check's guess at the holder's place: a saved free space, or a new place (the zone
    # grows). The load picks again, the same way, so a change since the check is caught.
    space_id: uuid.UUID | None = None
    new_place: bool = False


@dataclass
class ZoneGroup:
    """One zone's rows: they load together, in one transaction."""

    name: str
    zone_id: uuid.UUID | None
    vehicle_type: str | None
    status: str = "active"
    current: int = 0  # the saved zone's places (active spaces); 0 for a new zone
    places: int | None = None  # Places as the file gives it
    places_row: SheetRow | None = None  # the row that gives it
    target: int = 0  # the places the zone ends with (set by the check)
    shortfall: int = 0  # holders that find no free place: the zone grows by as many
    rows: list[PlacePlan] = field(default_factory=list)
    taken: set[uuid.UUID] = field(default_factory=set)  # places earlier rows take
    new_space_ids: list[uuid.UUID] = field(default_factory=list)  # filled by the load

    def loading(self) -> list[PlacePlan]:
        return [p for p in self.rows if p.row.result.status in _WILL_LOAD]


@dataclass
class SpacesPlan:
    zones: dict[str, ZoneGroup] = field(default_factory=dict)

    def holders(self) -> list[HolderPlan]:
        return [
            p.holder
            for zone in self.zones.values()
            for p in zone.rows
            if p.holder is not None and p.holder.result.status in _WILL_LOAD
        ]


def check_spaces(
    session: Session,
    tenant_id: uuid.UUID,
    sheet: ParsedSheet,
    file_vehicles: dict[str, FileVehicle],
) -> SpacesPlan:
    """Check the Parking spaces sheet. `file_vehicles`: the Vehicles sheet's rows by
    normalised plate, when the file has one. Saves nothing."""
    return _Checker(session, tenant_id, file_vehicles).check(sheet.rows)


# Checking


class _Checker:
    def __init__(
        self, session: Session, tenant_id: uuid.UUID, file_vehicles: dict[str, FileVehicle]
    ):
        self.session = session
        self.tenant_id = tenant_id
        self.file_vehicles = file_vehicles
        self.plan = SpacesPlan()
        self.today = service.tenant_today()
        # New registrations planned so far, by `_company_key`, for the space limit.
        self.planned: dict[tuple[str, str], list[tuple[date, date | None]]] = {}

    def check(self, rows: list[SheetRow]) -> SpacesPlan:
        values = {id(row): self._values(row) for row in rows}
        self._duplicates(rows, lambda r: values[id(r)]["plate"], "holder plate")
        self._duplicates(rows, lambda r: values[id(r)]["card_code"], "card code")
        self._zone_types(rows, values)
        self._places(rows, values)
        for row in rows:
            if row.result.status == "error":
                continue
            group = self.plan.zones[values[id(row)]["zone_key"]]
            plan = PlacePlan(row)
            group.rows.append(plan)
            if values[id(row)]["plate"]:
                plan.holder = self._holder(row, group, plan, values[id(row)])
        for group in self.plan.zones.values():
            self._finish(group)
        return self.plan

    @staticmethod
    def _duplicates(rows: list[SheetRow], key, what: str) -> None:
        first: dict[str, SheetRow] = {}
        for row in rows:
            value = key(row)
            if not value:
                continue
            if value in first:
                earlier = first[value]
                row.result.error(f"Same {what} as row {earlier.number}.")
                if not any(m.startswith(f"Same {what} as row") for m in earlier.result.errors):
                    earlier.result.error(f"Same {what} as row {row.number}.")
            else:
                first[value] = row

    # Cells

    def _values(self, row: SheetRow) -> dict:
        result = row.result
        zone = text(row.cell("zone"))
        if zone is None:
            result.error("Zone is missing.")
        elif zone_prefix_problem(zone.upper()):
            result.error(
                f"Zone '{zone}' cannot start space numbers: use letters without accents, digits "
                f"and -, with at least one letter, no spaces, at most {ZONE_NAME_MAX} characters "
                "(for example B1)."
            )

        places = None
        shown = text(row.cell("places"))
        if shown is not None:
            value = row.cell("places")
            if is_number(value) and float(value).is_integer():
                places = int(value)
            elif isinstance(value, str) and shown.isdigit():
                places = int(shown)
            if places is None or not 0 <= places <= MAX_ZONE_PLACES:
                result.error(
                    f"Places '{shown}' must be a whole number from 0 to {MAX_ZONE_PLACES}."
                )
                places = None

        vehicle_type = None
        shown = text(row.cell("vehicle_type"))
        if shown is not None:
            vehicle_type = _VEHICLE_TYPES.get(fold(shown))
            if vehicle_type is None:
                result.error(f"Vehicle type '{shown}' is not known. Use car or scooter.")

        plate_text = _text_cell(row, "plate", "Holder plate")
        plate = directory.normalize_plate(plate_text) if plate_text else None
        if plate_text and not plate:
            result.error("The holder plate is not valid.")
        result.key = f"{zone} · {plate_text}" if zone and plate_text else zone
        card_code = _text_cell(row, "card_code", "Card code")
        card_code = card_code.upper() if card_code else None
        if card_code and len(card_code) > service.MAX_CARD_CODE:
            result.error(f"Card code is longer than {service.MAX_CARD_CODE} characters.")
            card_code = None
        dates = {}
        for name, label in (
            ("start_date", "Start date"),
            ("end_date", "End date"),
            ("card_issued_on", "Card issued on"),
        ):
            try:
                dates[name] = day(row.cell(name))
            except ValueError:
                dates[name] = None
                result.error(f"{label} '{text(row.cell(name))}' must be a date written dd/mm/yyyy.")
        if plate_text is None and text(row.cell("plate")) is None:
            given = [label for name, label in _HOLDER_FIELDS if text(row.cell(name)) is not None]
            if given:
                result.error(
                    f"{' and '.join(given)} {'needs' if len(given) == 1 else 'need'} a Holder "
                    "plate. Add the plate, or leave "
                    f"{'it' if len(given) == 1 else 'them'} empty for a free place."
                )
        return {
            "zone": zone,
            "zone_key": same_text(zone) if zone else None,
            "places": places,
            "vehicle_type": vehicle_type,
            "plate_text": plate_text,
            "plate": plate,
            "card_code": card_code,
            **dates,
        }

    # Zones and places

    def _zone_types(self, rows: list[SheetRow], values: dict) -> None:
        """Find each zone, its places now, and the type of a zone the file adds."""
        rows_by_zone: dict[str, list[SheetRow]] = {}
        for row in rows:
            key = values[id(row)]["zone_key"]
            if key and row.result.status != "error":
                rows_by_zone.setdefault(key, []).append(row)
        for key, zone_rows in rows_by_zone.items():
            name = values[id(zone_rows[0])]["zone"].upper()
            saved = self.session.scalar(
                select(Zone).where(Zone.tenant_id == self.tenant_id, func.lower(Zone.name) == key)
            )
            types = {values[id(r)]["vehicle_type"] for r in zone_rows} - {None}
            if saved is not None:
                group = ZoneGroup(saved.name, saved.id, saved.vehicle_type, saved.status)
                group.current = _active_places(self.session, self.tenant_id, saved.id)
                for row in zone_rows:
                    given = values[id(row)]["vehicle_type"]
                    if saved.status != "active":
                        row.result.error(f"Zone {saved.name} is not in use. Turn it back on first.")
                    elif given and given != saved.vehicle_type:
                        row.result.error(
                            f"Zone {saved.name} is saved for {_TYPE_NAMES[saved.vehicle_type]}s. "
                            "Leave Vehicle type empty, or use another zone name."
                        )
            elif len(types) == 1:
                group = ZoneGroup(name, None, types.pop())
            else:
                group = ZoneGroup(name, None, None)
                message = (
                    f"Zone {name} is not saved yet: give its Vehicle type (car or scooter)."
                    if not types
                    else f"Zone {name} is given both car and scooter. A zone has one type."
                )
                for row in zone_rows:
                    row.result.error(message)
            self.plan.zones[key] = group

    def _places(self, rows: list[SheetRow], values: dict) -> None:
        """Places is given once per zone: a different value on a later row is an error."""
        for row in rows:
            places = values[id(row)]["places"]
            if places is None or row.result.status == "error":
                continue
            group = self.plan.zones[values[id(row)]["zone_key"]]
            if group.places is None:
                group.places, group.places_row = places, row
            elif places != group.places:
                row.result.error(
                    f"Places {places} differs from row {group.places_row.number} "
                    f"({group.places}). Give a zone's places once, or the same on every row."
                )

    def _place(self, group: ZoneGroup, plan: PlacePlan, holder: HolderPlan) -> None:
        """The place the holder takes: the zone's first free one the file has not given yet,
        or a new one (the zone grows)."""
        if group.zone_id is not None:
            try:
                found = service.first_free_space(
                    self.session,
                    self.tenant_id,
                    group.vehicle_type,
                    holder.start,
                    zone_id=group.zone_id,
                    exclude=group.taken,
                )
            except ConflictError:
                pass
            else:
                plan.space_id = found.space_id
                group.taken.add(found.space_id)
                return
        plan.new_place = True
        group.shortfall += 1

    def _finish(self, group: ZoneGroup) -> None:
        """The places the zone ends with, and what each of its rows does to it."""
        plans = [p for p in group.rows if p.row.result.status != "error"]
        if not plans or group.vehicle_type is None:
            return
        if group.places is not None:
            target = group.places
        elif group.zone_id is None:
            target = len(plans)  # an old file lists one row per place
        else:
            target = group.current
        needed = group.current + group.shortfall
        given = group.places_row or plans[0].row
        if max(target, needed) > MAX_ZONE_PLACES:
            self._too_many(group, plans, given, max(target, needed))
            return
        if group.shortfall and target < needed:
            given.result.warnings.append(
                f"Places raised from {target} to {needed} for the holders in this file."
            )
            target = needed
        elif target < group.current:
            self._shrink(group, target, given)
            if given.result.status == "error":
                target = group.current
        group.target = target
        for plan in plans:
            if plan.row.result.status == "error":
                continue
            adds = (
                group.zone_id is None
                or plan.new_place
                or (plan.row is given and group.places is not None and target > needed)
            )
            plan.row.result.status = "new" if adds else "matched"

    @staticmethod
    def _too_many(group: ZoneGroup, plans: list[PlacePlan], given: SheetRow, needed: int) -> None:
        """A zone has at most `MAX_ZONE_PLACES` places (as `ZoneUpdate`): when its rows
        need more, none of them loads."""
        given.result.error(
            f"Zone {group.name} would need {needed} places for the rows in this file, more "
            f"than {MAX_ZONE_PLACES}. Split the holders over more zones."
        )
        for plan in plans:
            if plan.row is not given:
                plan.row.result.error(f"Not loaded: zone {group.name} needs too many places.")
            if plan.holder is not None and plan.holder.result.status in _WILL_LOAD:
                plan.holder.result.skip("Skipped: the zone was not saved.")

    def _shrink(self, group: ZoneGroup, target: int, given: SheetRow) -> None:
        """A Places below the saved count: free places go from the top after the holders
        are placed, so it needs that many places free of registrations and holds today."""
        found = service.check_availability(
            self.session,
            self.tenant_id,
            VehicleType(group.vehicle_type),
            self.today,
            limit=service._ALL,
        )
        free = {c.space_id for c in found.candidates if c.zone_id == group.zone_id} - group.taken
        if group.current - target <= len(free):
            given.result.warnings.append(
                f"Places lowered from {group.current} to {target}: free places are taken "
                "away from the highest number."
            )
            return
        given.result.error(
            f"Places {target} is too few: {group.current - len(free)} places of zone "
            f"{group.name} are in use, booked or held for customers. The zone keeps its "
            f"{group.current} places."
        )
        plan = next(p for p in group.rows if p.row is given)
        if plan.holder is not None and plan.holder.result.status in _WILL_LOAD:
            plan.holder.result.skip("Skipped: the row has an error.")

    # Holders

    def _holder(
        self, row: SheetRow, group: ZoneGroup, plan: PlacePlan, values: dict
    ) -> HolderPlan | None:
        result = RowResult(row=row.number, key=values["plate_text"])
        row.result.linked = result
        plate = values["plate"]

        holder = self._vehicle(plate, result)
        if holder is None:
            return None
        start, end = values["start_date"], values["end_date"]
        if start is None:
            result.error("Start date is missing: a holder needs the start of their registration.")
        if end is not None and end < self.today:
            result.error(
                f"The end date {end:%d/%m/%Y} has passed. Leave out a registration that has "
                "ended: the hourly pass would end it and offer the space again."
            )
        if start is not None and end is not None and end < start:
            result.error("The end date is before the start date.")
        if holder["vehicle_type"] and holder["vehicle_type"] != group.vehicle_type:
            result.error(
                f"The vehicle is a {_TYPE_NAMES[holder['vehicle_type']]}, but zone "
                f"{group.name} is for {_TYPE_NAMES[group.vehicle_type]}s."
            )
        if result.status == "error":
            return None
        holder_plan = HolderPlan(
            result=result,
            plate=plate,
            vehicle_type=group.vehicle_type,
            company=holder["company"],
            company_id=holder["company_id"],
            vehicle_id=holder["vehicle_id"],
            start=start,
            end=end,
            card_code=values["card_code"],
            card_issued_on=values["card_issued_on"],
            space_limits=holder["space_limits"],
        )
        if self._matched(group, holder_plan):
            return holder_plan
        self._registration_rules(holder_plan)
        if result.status == "error":
            return None
        if holder_plan.card_code:
            self._card(holder_plan)
        if result.status == "error":
            return None
        self._waitlist(holder_plan)
        result.status = "new"
        self.planned.setdefault(_company_key(holder_plan), []).append((start, end))
        self._place(group, plan, holder_plan)
        return holder_plan

    def _vehicle(self, plate: str, result: RowResult) -> dict | None:
        """The holder's vehicle: saved and active, or on the Vehicles sheet."""
        saved = directory.find_vehicle_by_plate(self.session, self.tenant_id, plate)
        if saved is not None:
            if saved.member.deactivated_at or saved.company.deactivated_at:
                result.error(
                    f"The vehicle's owner {saved.member.full_name} or their company is "
                    "deactivated. Reactivate them first."
                )
                return None
            return {
                "vehicle_type": saved.vehicle_type,
                "company": saved.company.name,
                "company_id": saved.company.id,
                "vehicle_id": saved.id,
                "space_limits": None,
            }
        in_file = self.file_vehicles.get(plate)
        if in_file is not None:
            if not in_file.will_load:
                result.skip(
                    f"Skipped: the vehicle's row {in_file.row} on the Vehicles sheet will not load."
                )
                return None
            return {
                "vehicle_type": in_file.vehicle_type,
                "company": in_file.company,
                "company_id": in_file.company_id,
                "vehicle_id": None,
                "space_limits": in_file.space_limits if in_file.company_id is None else None,
            }
        result.error("No active vehicle has this plate. Add it on the Vehicles sheet.")
        return None

    def _matched(self, group: ZoneGroup, holder: HolderPlan) -> bool:
        """The same vehicle, zone and start date as a saved registration: Matched."""
        if group.zone_id is None or holder.vehicle_id is None:
            return False
        saved = self.session.execute(
            select(Allocation, Space.number)
            .join(
                Space,
                and_(Space.tenant_id == Allocation.tenant_id, Space.id == Allocation.space_id),
            )
            .where(
                Allocation.tenant_id == self.tenant_id,
                Space.zone_id == group.zone_id,
                Allocation.vehicle_id == holder.vehicle_id,
                Allocation.start_date == holder.start,
                Allocation.voided_at.is_(None),
            )
            .limit(1)
        ).first()
        if saved is None:
            return False
        saved, number = saved
        result = holder.result
        result.warnings.append(f"Already on space {number}.")
        if saved.end_date != holder.end:
            shown = f"{saved.end_date:%d/%m/%Y}" if saved.end_date else "no end date"
            result.warnings.append(f"Not changed: the saved registration has {shown}.")
        if holder.card_code:
            card = self.session.scalar(
                select(Card.code).where(
                    Card.tenant_id == self.tenant_id,
                    Card.allocation_id == saved.id,
                    Card.status == "active",
                )
            )
            if card != holder.card_code:
                shown = f"card {card}" if card else "no card"
                result.warnings.append(f"Not changed: the saved registration has {shown}.")
        result.status = "matched"
        return True

    def _registration_rules(self, holder: HolderPlan) -> None:
        """Parking's approval rules, as `create_allocation` applies them, in English. The
        place is free by how it is picked (`_place`)."""
        result = holder.result
        start, end = holder.start, holder.end
        if holder.vehicle_id is not None and (
            service._overlaps(
                self.session, self.tenant_id, Allocation.vehicle_id == holder.vehicle_id, start, end
            )
            or service._vehicle_busy(self.session, self.tenant_id, holder.vehicle_id, start, end)
        ):
            result.error("This vehicle already has a space on these dates.")
            return
        self._space_limit(holder)

    def _space_limit(self, holder: HolderPlan) -> None:
        """The company's lease limit for this vehicle type, counting the saved registrations
        and those earlier rows of this file add for the same company."""
        planned = self.planned.get(_company_key(holder), [])
        overlapping = sum(
            1
            for start, end in planned
            if (end is None or end >= holder.start) and (holder.end is None or start <= holder.end)
        )
        if holder.company_id is not None:
            use = service.company_space_use(
                self.session,
                self.tenant_id,
                holder.company_id,
                VehicleType(holder.vehicle_type),
                holder.start,
                holder.end,
            )
            if use is None:
                return
            limit, used = use.limit, use.used + overlapping
        else:
            limit = (holder.space_limits or {}).get(holder.vehicle_type)
            if limit is None:
                return
            used = overlapping
        if used >= limit:
            holder.result.error(
                f"{holder.company} would hold {used + 1} {_TYPE_NAMES[holder.vehicle_type]} "
                f"spaces, past its limit of {limit}. Raise the limit on the company first."
            )

    def _card(self, holder: HolderPlan) -> None:
        """No code: no card. A code in stock is issued; a code not saved yet is added."""
        result = holder.result
        code = holder.card_code
        card = self.session.scalar(
            select(Card).where(Card.tenant_id == self.tenant_id, Card.code == code)
        )
        if card is not None and card.status == "active":
            result.error(f"Card {code} is already in use for another vehicle or registration.")
        elif card is not None and card.status != "in_stock":
            result.error(
                f"Card {code} is {_CARD_STATUS_NAMES[card.status]}. Use another card, or "
                "change it on Parking cards first."
            )
        if holder.vehicle_id is not None:
            other = self.session.scalar(
                select(Card.code).where(
                    Card.tenant_id == self.tenant_id,
                    Card.vehicle_id == holder.vehicle_id,
                    Card.status == "active",
                )
            )
            if other is not None and other != code:
                result.error(f"This vehicle already has an active card, {other}.")

    def _waitlist(self, holder: HolderPlan) -> None:
        """A holder whose plate or company waits for a space: a warning, the entry stays."""
        conditions = [WaitlistEntry.plate == holder.plate]
        if holder.company_id is not None:
            conditions.append(
                and_(
                    WaitlistEntry.company_id == holder.company_id,
                    WaitlistEntry.vehicle_type == holder.vehicle_type,
                )
            )
        waiting = self.session.scalar(
            select(func.count()).where(
                WaitlistEntry.tenant_id == self.tenant_id,
                WaitlistEntry.status.in_(WAITLIST_ACTIVE),
                or_(*conditions),
            )
        )
        if waiting:
            holder.result.warnings.append(
                f"{holder.company} has an open waitlist entry for a "
                f"{_TYPE_NAMES[holder.vehicle_type]} space. It stays: withdraw it on Waitlist "
                "if it is no longer needed."
            )


def _company_key(holder: HolderPlan) -> tuple[str, str]:
    """The company (saved, or by name when the file adds it) and the vehicle type."""
    return (str(holder.company_id or same_text(holder.company)), holder.vehicle_type)


def _text_cell(row: SheetRow, name: str, label: str) -> str | None:
    value = row.cell(name)
    if is_number(value):
        row.result.error(
            f"{label} is a number in Excel, so a leading 0 may be lost. Format the column as "
            "Text and type it again."
        )
        return None
    result = text(value)
    if result and len(result) > MAX_TEXT:
        row.result.error(f"{label} is longer than {MAX_TEXT} characters.")
        return None
    return result


def _active_places(session: Session, tenant_id: uuid.UUID, zone_id: uuid.UUID) -> int:
    return session.scalar(
        select(func.count()).where(
            Space.tenant_id == tenant_id, Space.zone_id == zone_id, Space.status == "active"
        )
    )


# What the load sets off


def _new_free_places(group: ZoneGroup) -> int:
    """The places the load adds (or puts back) that no holder of the file takes."""
    if not group.loading() or group.vehicle_type is None:
        return 0
    return max(group.target - group.current - group.shortfall, 0)


def offers_planned(session: Session, tenant_id: uuid.UUID, plan: SpacesPlan) -> int:
    """How many of the new places left without a holder will be offered to customers waiting
    (US-09), as `offer_new_spaces` will after the load."""
    offers = 0
    for vehicle_type in VehicleType:
        free = sum(
            _new_free_places(zone)
            for zone in plan.zones.values()
            if zone.vehicle_type == vehicle_type.value
        )
        if free:
            waiting = session.scalar(
                select(func.count()).where(
                    WaitlistEntry.tenant_id == tenant_id,
                    WaitlistEntry.vehicle_type == vehicle_type.value,
                    WaitlistEntry.status == "waiting",
                )
            )
            offers += min(free, waiting)
    return offers


# Loading

_LOAD_ERRORS = (
    BusinessRuleError,
    ConfirmationRequiredError,
    ConflictError,
    NotFoundError,
    ValidationError,
)


def load_zone(session: Session, tenant_id: uuid.UUID, group: ZoneGroup, actor: str) -> None:
    """Save one zone's good rows: the zone if new, each holder's registration on the zone's
    next free place (the zone grows by one when none is free), then the zone's Places, each
    in a savepoint. New places are not offered here: the caller commits, then calls
    `offer_new_spaces`, so a new place goes to its file holder before the queue."""
    plans = group.loading()
    if not plans:
        return
    group.taken = set()  # the check's guesses; the load picks again
    if group.zone_id is None:
        try:
            with session.begin_nested():
                # The name was checked against the prefix rule with the rows.
                zone = service._add_zone(session, tenant_id, group.name, group.vehicle_type, actor)
        except _LOAD_ERRORS as exc:
            for plan in plans:
                _refused(plan.row.result, f"the zone {group.name} could not be added", exc)
                if plan.holder is not None and plan.holder.result.status == "new":
                    plan.holder.result.skip("Skipped: the zone was not saved.")
            return
        group.zone_id = zone.id
    else:
        # `_set_capacity` needs the zone row locked: no one else changes its places meanwhile.
        zone = session.scalar(
            select(Zone)
            .where(Zone.tenant_id == tenant_id, Zone.id == group.zone_id, Zone.status == "active")
            .with_for_update()
        )
        if zone is None:
            for plan in plans:
                _refused(plan.row.result, f"the zone {group.name} is gone", NotFoundError(""))
            return
    for plan in plans:
        if plan.holder is not None and plan.holder.result.status == "new":
            _load_holder(session, tenant_id, group, zone, plan, actor)
    saved = _load_places(session, tenant_id, group, zone, actor)
    for plan in plans:
        if plan.row.result.status == "new":
            plan.row.result.loaded = saved or (
                plan.holder is not None and plan.holder.result.loaded
            )


def _load_holder(
    session: Session,
    tenant_id: uuid.UUID,
    group: ZoneGroup,
    zone: Zone,
    plan: PlacePlan,
    actor: str,
) -> None:
    holder = plan.holder
    vehicle_id = holder.vehicle_id
    if vehicle_id is None:
        saved = directory.find_vehicle_by_plate(session, tenant_id, holder.plate)
        if saved is None:
            holder.result.skip("Skipped: the vehicle on the Vehicles sheet was not saved.")
            return
        vehicle_id = saved.id
    space_id = _free_place(session, tenant_id, group, zone, holder, actor)
    if space_id is None:
        return
    data = AllocationCreate(
        vehicle_id=vehicle_id,
        space_id=space_id,
        start_date=holder.start,
        end_date=holder.end,
        issue_card=holder.card_code is not None,
        card_code=holder.card_code,
        # The registration is already running: no notice period applies.
        confirm_short_notice=True,
    )
    try:
        with session.begin_nested():
            service.create_allocation(
                session,
                tenant_id,
                data,
                actor,
                commit=False,
                card_issued_on=holder.card_issued_on or holder.start,
            )
    except _LOAD_ERRORS as exc:
        _refused(holder.result, "the registration was refused", exc)
        return
    group.taken.add(space_id)
    plan.space_id = space_id
    holder.result.loaded = True


def _free_place(
    session: Session,
    tenant_id: uuid.UUID,
    group: ZoneGroup,
    zone: Zone,
    holder: HolderPlan,
    actor: str,
) -> uuid.UUID | None:
    """The zone's first free place for the holder; when none is left, the zone grows by
    one (no offer: the holder takes it). None, with the row refused, when that fails."""
    for grow in (False, True):
        if grow:
            try:
                with session.begin_nested():
                    added = service._set_capacity(
                        session,
                        tenant_id,
                        zone,
                        _active_places(session, tenant_id, zone.id) + 1,
                        actor,
                        offer=False,
                    )
            except _LOAD_ERRORS as exc:
                _refused(holder.result, "no place was free in the zone", exc)
                return None
            group.new_space_ids += [space.id for space in added]
        try:
            return service.first_free_space(
                session,
                tenant_id,
                group.vehicle_type,
                holder.start,
                zone_id=zone.id,
                exclude=group.taken,
            ).space_id
        except ConflictError as exc:
            if grow:
                _refused(holder.result, "no place was free in the zone", exc)
    return None


def _load_places(
    session: Session, tenant_id: uuid.UUID, group: ZoneGroup, zone: Zone, actor: str
) -> bool:
    """Give the zone its Places once the holders are placed: growing adds free places (the
    caller offers them after the commit); shrinking takes free ones away from the top.
    False when refused: the zone keeps its places and the Places row says why."""
    active = _active_places(session, tenant_id, zone.id)
    if group.target == active:
        return True
    try:
        with session.begin_nested():
            added = service._set_capacity(
                session, tenant_id, zone, group.target, actor, offer=False
            )
    except _LOAD_ERRORS as exc:
        row = (group.places_row or group.loading()[0].row).result
        if group.target < active:
            row.error(
                f"Not saved: Places {group.target}, as places of zone {group.name} are in use, "
                f"booked or held for customers since the check. The zone keeps its {active} "
                "places."
            )
        else:
            _refused(row, f"the places of zone {group.name} could not be added", exc)
        return False
    group.new_space_ids += [space.id for space in added]
    return True


def _refused(result: RowResult, what: str, exc: Exception) -> None:
    """A row the save refused: something changed since the check. Parking's own messages are
    Vietnamese, so the row gets an English one."""
    why = (
        "it clashes with a change made since the check"
        if isinstance(exc, ConflictError)
        else "a rule refused it after a change made since the check"
    )
    result.error(f"Not saved: {what}, as {why}. Check the file again.")


def offer_new_spaces(session: Session, tenant_id: uuid.UUID, group: ZoneGroup, actor: str) -> int:
    """After the zone's commit: offer its new places still free to customers waiting (US-09),
    as adding places by hand does. Flushes; the caller commits. Returns the offers made."""
    offered = 0
    for space_id in group.new_space_ids:
        if service.offer_space_to_queue(
            session, tenant_id, space_id, service.tenant_today(), actor
        ):
            offered += 1
    return offered
