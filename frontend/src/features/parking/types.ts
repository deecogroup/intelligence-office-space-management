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

export type CardStock = { in_stock: number; next_code: string | null };

export type CompanyVehicles = { company_id: string; company_name: string; vehicle_count: number };

export type Availability = {
  free_count: number;
  candidates: { space_id: string; zone_name: string; number: string }[];
};

export const VEHICLE_TYPE_NAMES: Record<VehicleType, string> = {
  car: "Ô tô (xe 04 bánh)",
  scooter: "Xe máy (xe 02 bánh)",
};

export const END_REASONS = {
  ended_by_staff: "Nhân viên kết thúc",
  cancelled: "Khách hủy",
  swapped: "Đổi sang chỗ khác",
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
