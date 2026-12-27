import { isBicycle } from "@/lib/plate";

export type VehicleType = "car" | "scooter";

export type ParkedVehicle = {
  vehicle_id: string;
  vehicle_type: VehicleType;
  plate: string;
  brand_model: string | null;
  member_id: string;
  member_name: string;
  company_id: string;
  company_name: string;
  allocation_id: string;
  space_id: string;
  zone_name: string;
  space_number: string;
  start_date: string;
  end_date: string | null;
  card_code: string | null;
  card_status: string | null;
  end_reason: string | null;
  /** Fee basis of the first month, and of the last one when an end date is set. */
  first_month: "full" | "half" | null;
  last_month: "full" | "half" | null;
  /** When it was approved; only on a request's allocations. */
  approved_at?: string | null;
};


export type CompanyVehicles = { company_id: string; company_name: string; vehicle_count: number };

export type Availability = {
  free_count: number;
  candidates: { space_id: string; zone_name: string; number: string }[];
};

export const VEHICLE_TYPE_NAMES: Record<VehicleType, string> = {
  car: "Car",
  scooter: "Scooter",
};

/** What the vehicle is: a bicycle takes a scooter space, so its type alone says "Scooter". */
export function vehicleTypeName(type: VehicleType, plate: string | null | undefined): string {
  return isBicycle(plate) ? "Bicycle" : VEHICLE_TYPE_NAMES[type];
}

export const END_REASONS = {
  ended_by_staff: "Ended by staff",
  cancelled: "Cancelled by customer",
  swapped: "Swapped to another space",
} as const;

export function localToday() {
  return new Date().toLocaleDateString("en-CA", { timeZone: "Asia/Ho_Chi_Minh" });
}

/** The earliest start date: a card is registered 1 day ahead (BeBee). */
export function localTomorrow() {
  const [year, month, day] = localToday().split("-").map(Number);
  return new Date(Date.UTC(year, month - 1, day + 1)).toISOString().slice(0, 10);
}

export function formatDate(value: string) {
  const [year, month, day] = value.split("-");
  return `${day}/${month}/${year}`;
}

export type CardStatus = "in_stock" | "active" | "locked" | "lost" | "damaged" | "retired";

export type ParkingCard = {
  id: string;
  code: string;
  status: CardStatus;
  allocation_id: string | null;
  vehicle_id: string | null;
  vehicle_type: VehicleType | null;
  plate: string | null;
  member_name: string | null;
  company_id: string | null;
  company_name: string | null;
  issued_on: string | null;
  warranty_ends_on: string | null;
  updated_at: string;
};

export type CardEvent = {
  id: string;
  action: string;
  from_status: CardStatus | null;
  to_status: CardStatus;
  reason: string | null;
  actor: string;
  occurred_at: string;
  allocation_id: string | null;
  plate: string | null;
  company_name: string | null;
};

export type CardDetail = ParkingCard & { history: CardEvent[] };

export type CardBulkResult = { added: string[]; duplicates: string[]; invalid: string[] };

export const CARD_STATUSES: CardStatus[] = ["in_stock", "active", "locked", "lost", "damaged", "retired"];

/** Label and chip colours from the mock's "Parking cards" page. */
export const CARD_STATUS_STYLES: Record<CardStatus, { label: string; background: string; color: string }> = {
  in_stock: { label: "In stock", background: "#E4EEF1", color: "#1F5568" },
  active: { label: "Active", background: "#DDF0E3", color: "#1F5A33" },
  locked: { label: "Locked", background: "#FFF0D1", color: "#6B4200" },
  lost: { label: "Lost", background: "#FBE4E1", color: "#7A2018" },
  damaged: { label: "Damaged", background: "#FBE4E1", color: "#7A2018" },
  retired: { label: "Retired", background: "#E8ECEF", color: "#3E4E5C" },
};

export const CARD_ACTIONS: Record<string, string> = {
  add: "Added to stock",
  issue: "Issued",
  lock: "Locked",
  unlock: "Unlocked",
  mark_lost: "Reported lost",
  mark_damaged: "Reported damaged",
  retire: "Retired",
  return_to_stock: "Returned to stock",
  replace: "Replaced",
  move_vehicle: "Moved to the new vehicle",
};

export function formatDateTime(value: string) {
  return new Date(value).toLocaleString("en-GB", {
    timeZone: "Asia/Ho_Chi_Minh",
    day: "2-digit",
    month: "short",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

/** Card replacement (US-23). */
export type ReplacementReason = "lost" | "damaged" | "chip_fault";

export const REPLACEMENT_REASONS: { value: ReplacementReason; label: string; hint: string }[] = [
  { value: "lost", label: "Lost", hint: "The customer no longer has the card." },
  { value: "damaged", label: "Damaged", hint: "Cracked, bent, deformed, or damaged by water, humidity or chemicals." },
  { value: "chip_fault", label: "Chip does not work", hint: "No physical damage; the chip fails at the gate." },
];

/** Statuses a card can be replaced from (backend `_REPLACEABLE`). */
export const REPLACEABLE_STATUSES: CardStatus[] = ["active", "locked", "lost", "damaged"];

export type FeeLine = {
  under_warranty: boolean;
  fee_amount: number;
  vat_rate_percent: number;
  vat_amount: number;
  total_amount: number;
  billing_month: string;
};

export type StockCard = { id: string; code: string };

export type PastReplacement = {
  id: string;
  old_card_code: string;
  new_card_code: string;
  reason: ReplacementReason;
  replaced_on: string;
};

export type ReplacementPreview = {
  card: ParkingCard;
  reason: ReplacementReason;
  fee: FeeLine;
  in_stock: number;
  suggested_card: StockCard | null;
  stock_cards: StockCard[];
  recent_replacements: PastReplacement[];
  repeat_window_days: number;
  blocked_reason: string | null;
};

export type ConfirmationDraft = { language: "vi" | "en"; subject: string; body: string };

export type CardReplacement = {
  id: string;
  reason: ReplacementReason;
  note: string | null;
  old_card: ParkingCard;
  new_card: ParkingCard;
  fee: FeeLine;
  replaced_on: string;
  replaced_by: string;
  source_request_id: string | null;
  already_saved: boolean;
  recent_replacements: PastReplacement[];
  drafts: ConfirmationDraft[];
};

export function formatVnd(amount: number) {
  return `${amount.toLocaleString("en-US")} VND`;
}

export function formatMonth(value: string) {
  const [year, month] = value.split("-").map(Number);
  return new Date(Date.UTC(year, month - 1, 1)).toLocaleDateString("en-GB", {
    month: "long",
    year: "numeric",
    timeZone: "UTC",
  });
}

/** Whole months from `from` to `to` (ISO dates), for "issued 3 months ago". */
export function monthsBetween(from: string, to: string) {
  const [fy, fm, fd] = from.split("-").map(Number);
  const [ty, tm, td] = to.split("-").map(Number);
  return (ty - fy) * 12 + (tm - fm) - (td < fd ? 1 : 0);
}

/** Waitlist (US-08, US-11, US-21): one queue per vehicle type, new-space and swap entries. */
export type WaitlistStatus = "waiting" | "offered" | "allocated" | "declined" | "expired" | "withdrawn" | "removed";

/** US-09: a freed space held for the first customer in the queue; US-24: a space held for
 * a service request (`request_id`), while staff review it (DC-41: confirmed by code at once;
 * holds from before waited for the customer to confirm). */
export type SpaceHold = {
  id: string;
  space_id: string;
  space_number: string;
  zone_name: string;
  vehicle_type: VehicleType;
  waitlist_entry_id: string | null;
  request_id: string | null;
  held_from: string;
  /** End of the last day to confirm (UTC). */
  expires_at: string;
  status: "offered" | "confirmed" | "converted" | "expired" | "declined" | "released";
  status_reason: string | null;
  allocation_id: string | null;
};

export type WaitlistEntry = {
  id: string;
  member_id: string;
  member_name: string;
  company_id: string;
  company_name: string;
  vehicle_type: VehicleType;
  /** Normalised, e.g. "59F199999"; null until the customer gives it. */
  plate: string | null;
  request_id: string | null;
  kind: "new" | "swap";
  /** Swap entries: the registration the member keeps while waiting. */
  swap_from_allocation_id: string | null;
  /** Swap entries: the space the member keeps while waiting. */
  swap_from_zone_name: string | null;
  swap_from_space_number: string | null;
  queued_at: string;
  status: WaitlistStatus;
  status_reason: string | null;
  /** Place in line; null once the entry has left the queue. */
  position: number | null;
  /** US-09: the space held for this entry while it is offered. */
  hold: SpaceHold | null;
};

/** Only waiting and offered entries are listed; offers come with US-09. Grey and teal as in the mock. */
export const WAITLIST_STATUS_STYLES: Partial<Record<WaitlistStatus, { label: string; tone: "inactive" | "info" }>> = {
  waiting: { label: "Waiting", tone: "inactive" },
  offered: { label: "Offer held", tone: "info" },
};

/** Zones, spaces and usage (US-21 #62). Counts are for one day (backend `list_zones`). */
export type Zone = {
  id: string;
  name: string;
  vehicle_type: VehicleType;
  status: "active" | "inactive";
  space_count: number;
  held_count: number;
  free_count: number;
  /** No registration on the day, but one starting later. */
  booked_count: number;
  /** US-09: free spaces held for the first customer in the queue. */
  offered_count: number;
  disabled_count: number;
  /** DC-98: the zone's number of places (its active spaces). Code numbers them `B1-001`. */
  places: number;
};

/** DC-98: a zone of one vehicle type with its spaces free from a day, for the zone pickers
 * (`GET /parking/zones/free`). Code takes the zone's first free space. */
export type ZoneFree = { zone_id: string; zone_name: string; vehicle_type: VehicleType; free_count: number };

/** "B1 · 3 free" (or "no free space"), for a zone picker option. */
export function zoneFreeLabel(zone: ZoneFree) {
  return `${zone.zone_name} · ${zone.free_count ? `${zone.free_count} free` : "no free space"}`;
}

export type SpaceHolder = {
  allocation_id: string;
  member_id: string;
  member_name: string;
  company_id: string;
  company_name: string;
  vehicle_id: string;
  plate: string;
  start_date: string;
  end_date: string | null;
  card_code: string | null;
  card_status: CardStatus | null;
};

export type ParkingSpace = {
  id: string;
  zone_id: string;
  zone_name: string;
  vehicle_type: VehicleType;
  number: string;
  /** DC-98: the number before code renumbered the spaces; null for spaces made since. */
  legacy_number: string | null;
  status: "active" | "disabled";
  disabled_reason: string | null;
  holder: SpaceHolder | null;
  /** With no holder: the first day of a registration that starts later. */
  booked_from: string | null;
  /** That later registration, with its card (issued on approval, before the first day). */
  booked: SpaceHolder | null;
  /** US-09: held for the first customer in the queue. */
  hold: SpaceHold | null;
};

export type UsageDay = {
  on_date: string;
  types: { vehicle_type: VehicleType; in_use: number; capacity: number; waiting: number }[];
  vehicles: ParkedVehicle[];
};

/** Link to a card on the Parking cards page, which opens it (US-22 actions live there). */
/** "1 Dec" for a hold's deadline, in the building's time zone. */
export function formatDay(value: string) {
  return new Date(value).toLocaleDateString("en-GB", {
    timeZone: "Asia/Ho_Chi_Minh",
    day: "numeric",
    month: "short",
  });
}

/**
 * The Registration tab narrowed to one space (who holds it and with which vehicle): its zone in
 * the Zone filter, its number in the search box, and the company holding it when known.
 */
export function spaceRegistrationHref(
  space: { zone_id: string; number: string },
  companyId?: string | null,
) {
  const query = new URLSearchParams({ zone: space.zone_id, q: space.number });
  if (companyId) query.set("company", companyId);
  return `/admin/registration?${query}`;
}

/** DC-70: the Spaces tab with one zone chosen. */
export function zoneSpacesHref(zoneId: string) {
  return `/admin/spaces?zone=${encodeURIComponent(zoneId)}`;
}

export function cardHref(code: string) {
  return `/admin/cards?card=${encodeURIComponent(code)}`;
}
