import type { VehicleType } from "@/features/parking/types";

type Deactivatable = {
  id: string;
  is_active: boolean;
  deactivated_at: string | null;
  deactivated_reason: string | null;
};

export type CompanyListItem = Deactivatable & {
  name: string;
  tax_code: string | null;
  billing_address: string | null;
  phone: string | null;
  unit: string | null;
  language: "vi" | "en" | null;
  /** Spaces the lease allows; null means no limit set. */
  car_space_limit: number | null;
  scooter_space_limit: number | null;
  member_count: number;
  vehicle_count: number;
};

export type MemberListItem = Deactivatable & {
  company_id: string;
  company_name: string;
  full_name: string;
  email: string;
  phone: string | null;
  role: "administrator" | "member";
  job_title: string | null;
  is_company_contact: boolean;
  language: "vi" | "en" | null;
  vehicle_count: number;
};

export type VehicleListItem = Deactivatable & {
  member_id: string;
  member_name: string;
  company_id: string;
  company_name: string;
  plate: string;
  plate_raw: string;
  plate_verified: boolean;
  vehicle_type: VehicleType;
  brand_model: string | null;
};
