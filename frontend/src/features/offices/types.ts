import { apiRequest } from "@/lib/api";

/** DC-75 office spaces: what `/v1/offices` returns. */

export type Point = [number, number];
/** A room's outline on the plan: points as fractions (0 to 1) of the image's width and height. */
export type Outline = Point[];

export type PlanInfo = {
  content_type: string;
  size_bytes: number;
  width: number;
  height: number;
  uploaded_at: string;
};

export type Floor = {
  id: string;
  name: string;
  sort_order: number;
  status: "active" | "inactive";
  room_count: number;
  rooms_to_check: number;
  plan: PlanInfo | null;
};

export type RoomKind = "private_office" | "cowork";
export type RoomFeature =
  | "window"
  | "furnished"
  | "air_conditioning"
  | "meeting_table"
  | "private_toilet"
  | "lockable";

export type Room = {
  id: string;
  floor_id: string;
  name: string;
  kind: RoomKind;
  max_seats: number;
  car_parking: number;
  scooter_parking: number;
  area_m2: string;
  monthly_fee: number;
  service_fee_per_m2: number | null;
  monthly_service_fee: number | null;
  deposit_months: number;
  features: RoomFeature[];
  notes: string | null;
  outline: Outline | null;
  outline_source: "ai" | "staff" | null;
  outline_to_check: boolean;
  status: "active" | "inactive";
  /** DC-77: today's running leases; null when nobody leases the room today. */
  occupancy: RoomOccupancy | null;
};

export type RoomOccupancy = {
  companies: string[];
  seats_used: number;
  car_parking_used: number;
  scooter_parking_used: number;
};

/** Room types in English, with the Vietnamese customers see. */
export const ROOM_KIND_NAMES: Record<RoomKind, { en: string; vi: string }> = {
  private_office: { en: "Private office", vi: "Văn phòng riêng" },
  cowork: { en: "Cowork", vi: "Chỗ ngồi chung" },
};

export const ROOM_FEATURE_NAMES: Record<RoomFeature, { en: string; vi: string }> = {
  window: { en: "Window", vi: "Cửa sổ" },
  furnished: { en: "Furnished", vi: "Có nội thất" },
  air_conditioning: { en: "Air conditioning", vi: "Máy lạnh" },
  meeting_table: { en: "Meeting table", vi: "Bàn họp" },
  private_toilet: { en: "Private toilet", vi: "Nhà vệ sinh riêng" },
  lockable: { en: "Lockable", vi: "Có khóa" },
};

export const PLAN_ACCEPT = "image/png,image/jpeg,image/webp";
export const PLAN_MAX_BYTES = 10 * 1024 * 1024;

export function floorHref(floorId: string) {
  return `/admin/offices?floor=${encodeURIComponent(floorId)}`;
}

export function plural(n: number, one: string, many = `${one}s`) {
  return `${n} ${n === 1 ? one : many}`;
}

/** Upload or replace a floor's plan (multipart, so not `tenantRequest`). */
export function uploadPlan(tenantId: string, floorId: string, file: File): Promise<Floor> {
  const body = new FormData();
  body.append("file", file);
  return apiRequest<Floor>(`/v1/offices/floors/${floorId}/plan`, {
    method: "PUT",
    headers: { "X-Tenant-Id": tenantId },
    body,
  });
}

/**
 * The plan image as an object URL. An `<img src>` cannot send the tenant header, so the
 * image is fetched and shown from memory; the caller revokes the URL when done.
 */
export async function fetchPlanUrl(tenantId: string, floorId: string): Promise<string> {
  const response = await fetch(`/api/v1/offices/floors/${floorId}/plan`, {
    headers: { "X-Tenant-Id": tenantId },
  });
  if (!response.ok) throw new Error(`Plan request failed (${response.status})`);
  return URL.createObjectURL(await response.blob());
}

/** DC-76: a room the AI found on the plan. A suggestion only: staff keep, change or discard it. */
export type RoomSuggestion = {
  label: string;
  kind: RoomKind | null;
  kind_hint: RoomKind | "meeting_room" | "unknown";
  area_m2: string | null;
  /** Desks the AI counted inside the room; null when none are drawn. */
  desks: number | null;
  /** Suggested max seats: the desks counted, else area ÷ m² per seat (worked out in code). */
  seats: number | null;
  seats_source: "desks" | "area" | null;
  outline: Outline;
  /** A room already on the floor with this name: keeping the suggestion sets its outline. */
  existing_room_id: string | null;
};

/** `OFFICES_M2_PER_SEAT`: the floor area one seat needs, for suggesting max seats. */
export type SeatRule = { m2_per_seat: string };

/** Seats an area fits at the rule: rounded down, none when not even one fits (as the API). */
export function seatsForArea(area: number | null | undefined, m2PerSeat: number | null): number | null {
  if (!area || !m2PerSeat || area <= 0) return null;
  const seats = Math.floor(area / m2PerSeat);
  return seats >= 1 ? seats : null;
}

export type DetectRoomsResult = { rooms: RoomSuggestion[]; dropped: number; model: string };

export const KIND_HINT_NAMES: Record<RoomSuggestion["kind_hint"], string> = {
  private_office: "Private office",
  cowork: "Cowork",
  meeting_room: "Meeting room",
  unknown: "Type not clear",
};

// Room leases (DC-77). Money is whole VND a month before VAT, worked out by the API.

export type LeaseStatus = "upcoming" | "running" | "ended" | "voided";

export type Lease = {
  id: string;
  room_id: string;
  room_name: string;
  floor_id: string;
  floor_name: string;
  company_id: string;
  company_name: string;
  kind: RoomKind;
  seats: number | null;
  car_parking: number;
  scooter_parking: number;
  monthly_fee: number;
  seat_fee: number | null;
  service_fee: number | null;
  deposit: number;
  deposit_received_on: string | null;
  deposit_returned_on: string | null;
  start_date: string;
  end_date: string | null;
  status: LeaseStatus;
  voided_reason: string | null;
  notes: string | null;
};

export type LeaseQuote = {
  kind: RoomKind;
  seats: number | null;
  seat_fee: number | null;
  monthly_fee: number;
  service_fee: number | null;
  deposit_months: number;
  deposit: number;
  free_seats: number | null;
  free_car_parking: number;
  free_scooter_parking: number;
};

export const LEASE_STATUS_NAMES: Record<LeaseStatus, string> = {
  upcoming: "Upcoming",
  running: "Running",
  ended: "Ended",
  voided: "Voided",
};

/** "Acme" for a private office; "8 of 20 seats · Acme, Lotus" for cowork; "Free" otherwise. */
export function occupancyText(room: Room): string {
  const o = room.occupancy;
  if (!o) return "Free";
  if (room.kind === "cowork") return `${o.seats_used} of ${room.max_seats} seats · ${o.companies.join(", ")}`;
  return o.companies.join(", ");
}
