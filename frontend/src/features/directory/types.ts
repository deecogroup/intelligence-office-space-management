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
  /** DC-77: the limits are the sum of the company's running room leases, not typed. */
  space_limit_from_leases: boolean;
  member_count: number;
  vehicle_count: number;
};

export type MemberListItem = Deactivatable & {
  company_id: string;
  company_name: string;
  full_name: string;
  /** Optional: members loaded from the monthly parking list (#26) have none until staff add it. */
  email: string | null;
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

/** What loading would do with a row's owner or vehicle (#26). */
export type ImportAction = "new" | "existing";

/** One data row of the monthly parking list, as read and checked. `row` is the Excel row. */
export type ImportRow = {
  row: number;
  stt: string | null;
  company: string | null;
  card_code: string | null;
  owner: string | null;
  plate: string | null;
  brand_model: string | null;
  vehicle_type: VehicleType | null;
  /** ISO dates (yyyy-mm-dd). */
  start_date: string | null;
  end_date: string | null;
  fee_basis: "full" | "half" | null;
  amount: number | null;
  vat: number | null;
  total: number | null;
  note: string | null;
  /** Null when the row has errors. */
  member_action: ImportAction | null;
  vehicle_action: ImportAction | null;
  /** Errors stop the row's company from loading; warnings do not. */
  errors: string[];
  warnings: string[];
};

export type ImportCompany = {
  name: string;
  action: ImportAction;
  rows: ImportRow[];
  loaded: boolean;
  /** Why loading failed, when the database refused it. */
  errors: string[];
};

export type ImportReport = {
  sheet: string | null;
  /** First day of the list's month, ISO. */
  month: string | null;
  dry_run: boolean;
  /** Problems with the file itself: nothing is checked further. */
  errors: string[];
  companies: ImportCompany[];
  unassigned_rows: ImportRow[];
};

/** A company's notice address. For sending only: it never matches a sender. */
export type CompanyEmail = {
  id: string;
  company_id: string;
  email: string;
  label: string | null;
  status: "active" | "removed";
  created_at: string;
  created_by: string;
  deactivated_at: string | null;
  deactivated_reason: string | null;
};

/** Another account a member writes from (a second email, Zalo…), linked by staff. */
export type MemberIdentity = {
  id: string;
  member_id: string;
  channel: string;
  external_id: string;
  display_name: string | null;
  status: "active" | "removed";
  verified_at: string | null;
  verified_by: string | null;
  deactivated_at: string | null;
  deactivated_reason: string | null;
};

/** The company detail panel: active notice addresses first, removed ones after. */
export type CompanyProfile = CompanyListItem & { emails: CompanyEmail[] };

/** The member detail panel: active identities first, removed ones after. */
export type MemberProfile = MemberListItem & { identities: MemberIdentity[] };

/** What loading does with a row of the member list (#60). */
export type MemberImportAction = "new" | "fill_email" | "existing";

export type MemberImportRow = {
  row: number;
  company: string | null;
  full_name: string | null;
  email: string | null;
  phone: string | null;
  role: "administrator" | "member" | null;
  /** Null when the row has errors. */
  company_action: ImportAction | null;
  member_action: MemberImportAction | null;
  loaded: boolean;
  /** Errors keep the row out; the other rows still load. Warnings do not stop it. */
  errors: string[];
  warnings: string[];
};

export type MemberImportReport = {
  sheet: string | null;
  dry_run: boolean;
  /** Problems with the file itself: nothing loads. */
  errors: string[];
  rows: MemberImportRow[];
};
