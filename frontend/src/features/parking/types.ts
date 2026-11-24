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
