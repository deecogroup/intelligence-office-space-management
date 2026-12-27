import type { ParkedVehicle, SpaceHold, ZoneFree } from "@/features/parking/types";

export type StatusGroup = "needs_staff" | "waiting_on_customer" | "closed";

export type RequestListItem = {
  id: string;
  request_number: number;
  status: string;
  status_group: StatusGroup;
  status_reason: string | null;
  sender_external_id: string;
  sender_name: string | null;
  /** The matched Directory member and company (US-02); empty for an unknown sender. */
  member_id: string | null;
  company_id: string | null;
  company_name: string | null;
  subject: string | null;
  has_text: boolean;
  received_at: string;
  last_message_at: string;
  message_count: number;
  type: string | null;
  type_source: "ai" | "staff" | null;
  /** The AI summary in the customer's language, and the English line for staff (US-03). */
  summary: string | null;
  summary_en: string | null;
  /** US-18: the last reminder went out and no staff action since. */
  overdue: boolean;
  reminder_count: number;
  /** The AI is still working on it: "AI checking" on the queue. */
  ai_pending: AiPending | null;
  /** US-15: the group it is assigned to besides staff ("accounting"), and since when. */
  assigned_group: AssignedGroup | null;
  assigned_at: string | null;
};

/** US-15: a group a request can be assigned to besides staff. */
export type AssignedGroup = "accounting";

/** What the AI is still doing on a request: reading it (labelling) or writing the draft. */
export type AiPending = "reading" | "drafting" | "scanning";

/** US-32: one vehicle read from an attached file, checked by code. */
export type AttachmentRow = {
  owner_name: string | null;
  plate: string | null;
  plate_normalized: string | null;
  /** yyyy-mm-dd, when the date could be read. */
  start_date: string | null;
  start_date_text: string | null;
  brand: string | null;
  vehicle_type: "car" | "scooter" | "bicycle" | null;
  /** plate_format, date_invalid, date_past */
  problems: string[];
};

export type AttachmentScanStatus =
  | "pending"
  | "found"
  | "nothing_found"
  | "unreadable"
  | "failed";

/** US-32: what was read from one attached file (PNG, JPEG, CSV, Excel or PDF). */
export type AttachmentScan = {
  id: string;
  message_id: string;
  attachment_index: number;
  name: string;
  kind: "spreadsheet" | "csv" | "image" | "pdf";
  status: AttachmentScanStatus;
  reason: string | null;
  rows: AttachmentRow[];
  /** Which of owner_name, plate, start_date, brand any row gives. */
  fields_found: string[];
  rows_cut: number;
  scanned_at: string | null;
  decision: "continue" | "ignore" | null;
  decided_by: string | null;
  decided_at: string | null;
};

/** How many requests have this status and type (`type` null: no type yet). */
export type RequestCount = {
  status: string;
  type: string | null;
  /** US-18: Overdue requests are counted apart. */
  overdue: boolean;
  /** US-15: and so are requests assigned to accounting. */
  assigned_group: AssignedGroup | null;
  count: number;
};

export const GROUP_NAMES: Record<StatusGroup, string> = {
  needs_staff: "Needs staff",
  waiting_on_customer: "Waiting on customer",
  closed: "Closed",
};

/** The 14 statuses agreed on 21 Nov (#38), and "Space held" (US-24 #70). */
export const STATUS_NAMES: Record<string, string> = {
  new: "New",
  no_text: "No text",
  unknown_sender: "Unknown sender",
  not_labelled: "Not labelled",
  not_authorised: "Not authorised",
  needs_review: "Needs review",
  ai_draft_ready: "AI draft ready",
  needs_info: "Needs info",
  waiting_for_reply: "Waiting for reply",
  space_held: "Space held",
  sent: "Sent",
  handled_manually: "Handled manually",
  closed_no_reply: "Closed, no reply",
  forwarded: "Forwarded",
  closed: "Closed",
};

/** Which statuses each queue group holds; the same mapping as the backend's `statuses.GROUPS`. */
export const GROUP_STATUSES: Record<StatusGroup, string[]> = {
  needs_staff: [
    "new",
    "no_text",
    "unknown_sender",
    "not_labelled",
    "not_authorised",
    "needs_review",
    "ai_draft_ready",
  ],
  waiting_on_customer: ["needs_info", "waiting_for_reply", "space_held"],
  closed: [
    "sent",
    "handled_manually",
    "closed_no_reply",
    "forwarded",
    "closed",
  ],
};

/** Chip colours (ui-guide.md, Statuses); every chip also has its text label. */
export type Tone = "red" | "amber" | "teal" | "blue" | "green" | "grey";

/** The 14 statuses in the order the staff app lists them, with their chip colour. */
export const STATUSES: [status: string, tone: Tone][] = [
  ["new", "grey"],
  ["unknown_sender", "red"],
  ["no_text", "red"],
  ["not_labelled", "red"],
  ["not_authorised", "red"],
  ["needs_review", "amber"],
  ["ai_draft_ready", "teal"],
  ["needs_info", "blue"],
  ["waiting_for_reply", "blue"],
  ["space_held", "teal"],
  ["sent", "green"],
  ["handled_manually", "grey"],
  ["closed_no_reply", "grey"],
  ["forwarded", "grey"],
  ["closed", "grey"],
];
export const STATUS_TONES: Record<string, Tone> = Object.fromEntries(STATUSES);
export const ALL_STATUSES = STATUSES.map(([status]) => status);

/** Processing stopped before the AI could help; each has a fixed guide (#38). */
export const STALLED = [
  "unknown_sender",
  "no_text",
  "not_labelled",
  "not_authorised",
];

/** Status filter shortcuts. A quick view only ticks statuses; the screen does not depend on it. */
export const QUICK_VIEWS: { name: string; statuses: string[] }[] = [
  { name: "Needs staff", statuses: GROUP_STATUSES.needs_staff },
  { name: "Waiting on customer", statuses: GROUP_STATUSES.waiting_on_customer },
  { name: "Closed", statuses: GROUP_STATUSES.closed },
  { name: "Stalled", statuses: STALLED },
  { name: "Space held", statuses: ["space_held"] },
  { name: "All", statuses: ALL_STATUSES },
];

/** The `type` filter value for a request the AI has not labelled yet. */
export const NO_TYPE = "none";

/** "1 min ago", "3 h ago", "2 d ago": how long since the latest message. */
export function formatAge(value: string, now: number = Date.now()): string {
  const minutes = Math.max(
    0,
    Math.round((now - new Date(value).getTime()) / 60000),
  );
  if (minutes < 1) return "just now";
  if (minutes < 60) return `${minutes} min ago`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours} h ago`;
  return `${Math.floor(hours / 24)} d ago`;
}

export function formatDateTime(value: string): string {
  return new Date(value).toLocaleString("en-GB", {
    day: "2-digit",
    month: "2-digit",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

/** US-03 request types, with the staff-facing name in English and Vietnamese. */
export type RequestType =
  | "new_space"
  | "change_vehicle"
  | "adjust_space"
  | "cancel_space"
  | "fee_dispute"
  | "card_replacement"
  | "other";

export const TYPE_NAMES: Record<RequestType, { en: string; vi: string }> = {
  new_space: { en: "New space", vi: "Đăng ký chỗ mới" },
  change_vehicle: { en: "Change vehicle", vi: "Đổi xe" },
  adjust_space: { en: "Adjust space", vi: "Điều chỉnh chỗ" },
  cancel_space: { en: "Cancel space", vi: "Hủy chỗ" },
  fee_dispute: { en: "Fee dispute", vi: "Khiếu nại phí" },
  card_replacement: { en: "Card replacement", vi: "Cấp lại thẻ" },
  other: { en: "Other", vi: "Khác" },
};

export const REQUEST_TYPES = Object.keys(TYPE_NAMES) as RequestType[];

/** The request type filter buttons: every type, then "No type yet". */
export const TYPE_FILTERS: string[] = [...REQUEST_TYPES, NO_TYPE];

/** "No type yet" before the AI has labelled the request (never "Not labelled", a status). */
export function typeName(type: string | null): string {
  if (!type || type === NO_TYPE) return "No type yet";
  return type in TYPE_NAMES ? TYPE_NAMES[type as RequestType].en : type;
}

/** In the order of BeBee's monthly parking list template (US-06). */
export const FIELD_NAMES: Record<string, string> = {
  vehicle_owner: "Vehicle owner",
  owner_email: "Owner's email",
  plate: "Plate",
  vehicle_model: "Brand and model",
  vehicle_type: "Vehicle type",
  start_date: "Start date",
  end_date: "End date",
  notice_number: "Notice number",
  vehicle_counts: "Number of vehicles",
};

export const REASON_NAMES: Record<string, string> = {
  ai_timeout: "The AI did not answer in time.",
  ai_invalid: "The AI gave an answer that could not be used.",
  empty_body: "The email has no text.",
  details_requested: "Staff asked the customer for the missing details.",
  // DC-41 (one reply): no second automatic reply after the confirming one.
  customer_told_before: "Customer wrote again after the confirmation",
  approved: "Approved, nothing sent",
};

export type PlateValue = {
  text: string;
  normalized: string;
  verified: boolean;
};

export type DateValue = {
  text: string;
  value: string | null;
  /** "period": a part of a month ("giữa tháng sau") read by code as one day; the draft
   * asks the customer to confirm it. */
  source: "text" | "relative" | "period" | null;
  ambiguous: boolean;
  candidates: string[];
};

export type Extracted = {
  vehicle_type: "car" | "scooter" | null;
  /** A bicycle: it takes a scooter space, and `plate` is the reference code gave it. */
  bicycle?: boolean;
  /** US-06: as the customer wrote them. */
  vehicle_owner: string | null;
  vehicle_model: string | null;
  /** The owner's email: approval adds the vehicle for that member. */
  owner_email?: string | null;
  /** The email says the vehicle is the sender's own ("for me"): the sender is the owner. */
  owner_is_sender?: boolean;
  plate: PlateValue | null;
  start_date: DateValue | null;
  end_date: DateValue | null;
  notice_number: string | null;
  missing_fields: string[];
  unclear: boolean;
  not_found: string[];
  /** The start date leaves no full day to register the card: staff decide. */
  start_date_too_soon: boolean;
  /** Two or more vehicles, one entry each; then owner, plate and model above are null. */
  vehicles?: VehicleDetails[];
  /** Normalised plates written for more than one of the vehicles. */
  duplicate_plates?: string[];
};

export type VehicleDetails = {
  vehicle_type: "car" | "scooter" | null;
  bicycle?: boolean;
  vehicle_owner: string | null;
  owner_email?: string | null;
  owner_is_sender?: boolean;
  plate: PlateValue | null;
  vehicle_model: string | null;
  missing_fields: string[];
};

/** Metadata only: the app does not download the file. */
export type Attachment = {
  name: string;
  content_type: string;
  size: number;
};

export type MessageRead = {
  id: string;
  direction: "in" | "out";
  sender_external_id: string;
  sender_name: string | null;
  received_at: string;
  subject: string | null;
  body_text: string;
  has_text: boolean;
  /** US-17, replies sent from the app: who sent it, the AI draft it started from (null when
   * written from scratch) and whether staff changed that draft. */
  sent_by: string | null;
  reply_draft_id: string | null;
  edited_from_draft: boolean | null;
  /** The message without the earlier emails it quotes; null when it quotes nothing. */
  body_new: string | null;
  attachments: Attachment[];
};

export type StatusChange = {
  from_status: string | null;
  to_status: string;
  reason: string | null;
  created_by: string;
  created_at: string;
};

export type AiResult = {
  id: string;
  message_id: string;
  trigger: "ingest" | "retry" | "relabel" | "reply";
  status: "ok" | "invalid" | "error";
  reason: string | null;
  error_type: string | null;
  model: string | null;
  prompt_version: string;
  type: string | null;
  created_at: string;
};

export type LabelCorrection = {
  id: string;
  from_type: string | null;
  from_source: string | null;
  to_type: string;
  reason: string;
  created_by: string;
  created_at: string;
};

export type RequestDetail = {
  id: string;
  request_number: number;
  status: string;
  status_group: StatusGroup;
  status_reason: string | null;
  sender_external_id: string;
  member_id: string | null;
  /** The sender's role in Directory; null when the sender is not a known member. */
  member_role?: "administrator" | "member" | null;
  company_id: string | null;
  company_name: string | null;
  /** Who a reply greets ("<sender name> - <company>"); null when it stays "Dear Customer,". */
  greeting_name?: string | null;
  created_at: string;
  closed_at: string | null;
  /** US-17: why staff closed it without a reply from the app. */
  handled_note: string | null;
  messages: MessageRead[];
  history: StatusChange[];
  type: string | null;
  type_source: "ai" | "staff" | null;
  language: string | null;
  summary: string | null;
  summary_en: string | null;
  extracted: Extracted | null;
  /** US-18: reminders sent in the current wait on staff; Overdue after the last one. */
  overdue: boolean;
  reminder_count: number;
  last_reminder_at: string | null;
  waiting_on_staff_since: string | null;
  /** The AI is still working on it; the page checks back meanwhile. */
  ai_pending: AiPending | null;
  /** US-32: what was read from the customer's attached files, oldest email first. */
  attachment_scans: AttachmentScan[];
  /** US-15: the group it is assigned to, since when, and the group's note when it handed
   * the request back to staff. */
  assigned_group: AssignedGroup | null;
  assigned_at: string | null;
  handback_note: string | null;
  /** US-31: the AI read the latest email as the customer no longer wanting the request
   * (or declining the spaces held). No reply was sent; staff close it as withdrawn. */
  withdrawn: boolean;
  ai_results: AiResult[];
  corrections: LabelCorrection[];
  drafts: ReplyDraft[];
  /** US-05: the latest free-space check (New space requests only). */
  availability: AvailabilityCheck | null;
  /** The latest check per requested vehicle type, in the email's order. */
  availability_checks: AvailabilityCheck[];
  /** What the check waits for before it can run. */
  availability_pending: "vehicle_type" | null;
  /** US-06: the template details the type needs, and those still missing. */
  details_required: string[];
  details_missing: string[];
  /** #38: the fixed guide when processing stopped; `status_reason` picks its line. */
  stall: StallGuide | null;
  /** Unknown sender: the deactivated member (or member of a deactivated company) the
   * address belongs to; null otherwise. */
  deactivated_sender: DeactivatedSender | null;
  /** US-07: allocations approved from this request. */
  allocations: ParkedVehicle[];
  /** US-08: the request's waitlist entries, one per vehicle still without a space (DC-81),
   * oldest first; `position` is null once an entry left the queue. */
  waitlist: RequestWaitlistEntry[];
  /** US-24: spaces held for this request while staff review it (DC-41). */
  hold: RequestHold | null;
};

/** One waitlist entry of a request (US-08, DC-81). `plate` is normalised. */
export type RequestWaitlistEntry = {
  id: string;
  vehicle_type: "car" | "scooter";
  status: string;
  position: number | null;
  plate: string | null;
  request_id: string | null;
  request_vehicle: number;
};

/**
 * US-24 (#70): the spaces held for a request. Approval is blocked until `confirmed`. Times
 * are UTC. DC-41 (one reply): code confirms a new hold itself when it is placed
 * (`answered_by` "system"). DC-100: that hold is released at `expires_at`, 2 working days
 * after the reply, when staff have not approved; `card_ready_at` is the card time the
 * customer was told. Holds from before DC-41 can still wait unconfirmed for the customer's
 * answer.
 */
export type RequestHold = {
  spaces: SpaceHold[];
  expires_at: string;
  /** The reminder: to staff after 1 working day for a hold confirmed by code (DC-100), to
   * the customer 4 working hours before the end for an unconfirmed one. */
  reminder_at: string;
  /** Only for a hold confirmed by code. */
  card_ready_at: string | null;
  confirmed: boolean;
  answer: "confirm" | "decline" | "unclear" | null;
  /** "system" (confirmed by code when placed, DC-41), "ai", or the staff member who
   * marked it. */
  answered_by: string | null;
  answered_at: string | null;
};

/** A button on the stall guide: an existing endpoint under `/v1/requests/{id}`. */
export type StallAction = {
  key: string;
  label: string;
  method: "POST";
  path: string;
  needs_input: boolean;
  /** The `status_reason` values it is for; empty: every reason. */
  reasons: string[];
};

/** Backend `BlockedSenderRead` (DC-82): mail from it is ignored at ingest. `value` is
 * `name@example.com` for an address, `example.com` for a domain. */
export type BlockedSender = {
  id: string;
  value: string;
  kind: "address" | "domain";
  note: string | null;
  /** The staff user who blocked it. */
  created_by: string;
  created_at: string;
};

export type DeactivatedSender = {
  member_id: string;
  full_name: string;
  company_id: string;
  company_name: string;
  member_deactivated: boolean;
  company_deactivated: boolean;
};

export type StallGuide = {
  status: string;
  title: string;
  guide: string;
  reasons: Record<string, string>;
  actions: StallAction[];
  resolved_by: string[];
};

export type SpaceCandidate = {
  space_id: string;
  zone_id: string;
  zone_name: string;
  number: string;
};

/** A snapshot from Parking: approval checks again, since a space may be taken meanwhile. */
export type AvailabilityCheck = {
  id: string;
  trigger: "labelled" | "details_updated" | "staff";
  vehicle_type: "car" | "scooter";
  start_date: string;
  /** `earliest`: no start date could be read, so the first date a card can be ready. */
  start_date_source: "requested" | "earliest";
  free_count: number;
  candidates: SpaceCandidate[];
  checked_at: string;
  created_by: string;
  /** How many of this type the request asks for (several vehicles in one email). */
  requested_count: number | null;
  /** The company's lease for this type: spaces allowed and held from the start date. */
  space_limit: number | null;
  space_used: number | null;
};

export const AVAILABILITY_TRIGGER_NAMES: Record<
  AvailabilityCheck["trigger"],
  string
> = {
  labelled: "on arrival",
  details_updated: "after the customer's details changed",
  staff: "by staff",
};

/** US-04: reply drafts are written in Vietnamese or English only. */
export type DraftLanguage = "vi" | "en";

export const DRAFT_LANGUAGE_NAMES: Record<DraftLanguage, string> = {
  en: "English",
  vi: "Tiếng Việt",
};

export type ReplyDraft = {
  id: string;
  message_id: string;
  language: DraftLanguage;
  /** What labelling found: vi, en or other. */
  detected_language: string | null;
  /** `language_not_supported`: the customer wrote another language. */
  language_note: string | null;
  trigger: "auto" | "staff" | "language_switch" | "reply";
  instruction: string;
  /** At most one draft is `current`; earlier ones are `replaced`; `sent` went out (US-17). */
  status: "current" | "replaced" | "failed" | "sent";
  subject: string | null;
  body: string | null;
  reason: string | null;
  error_type: string | null;
  model: string | null;
  prompt_version: string;
  created_by: string;
  created_at: string;
  replaced_at: string | null;
};

export const DRAFT_TRIGGER_NAMES: Record<ReplyDraft["trigger"], string> = {
  auto: "Drafted on arrival",
  staff: "Drafted again by staff",
  language_switch: "Language switched by staff",
  reply: "Drafted again after the customer replied",
};

/** US-06: drafts that ask the customer for details. Sending one puts the request in Needs info. */
export const ASK_INSTRUCTIONS = [
  "ask_missing_details",
  "ask_remaining_details",
  "ask_vehicle_type",
  "offer_remaining",
];

/** An ISO date (YYYY-MM-DD) as dd/mm/yyyy, the way BeBee writes dates. */
export function formatDate(value: string): string {
  const [year, month, day] = value.split("-");
  return `${day}/${month}/${year}`;
}

/** US-07: the plate is in no company's vehicles yet; approving adds it for the owner the
 * request names (by the owner's email, or the sender for their own vehicle). No member_id:
 * the owner is not known yet, and the "owner" check blocks approving. */
export type NewVehicleSuggestion = {
  member_id: string | null;
  owner_name: string | null;
  owner_email: string | null;
  plate: string;
  plate_verified: boolean;
  brand_model: string | null;
  vehicle_type: "car" | "scooter" | null;
};

/** US-07: whose vehicle the email's plate already is in Directory. */
export type RegisteredPlate = {
  plate: string;
  vehicle_type: "car" | "scooter";
  brand_model: string | null;
  member_name: string;
  company_name: string;
  same_company: boolean;
};

/** US-07: a vehicle of the requesting company, from Directory. */
export type ApprovalVehicle = {
  id: string;
  plate: string;
  vehicle_type: "car" | "scooter";
  brand_model: string | null;
  member_name: string;
  has_space: boolean;
};

/** A line of "Checks before approving": `block` turns Approve off, `confirm` needs a tick. */
export type ApprovalCheck = {
  key: string;
  level: "ok" | "block" | "confirm" | "note";
  text: string;
};

/** The Approve allocation screen, worked out by code (`GET /requests/{id}/approval`). */
export type ApprovalProposal = {
  request_id: string;
  request_number: number;
  status: string;
  company_id: string | null;
  company_name: string | null;
  sender: string;
  asked_at: string;
  plate_text: string | null;
  vehicle_type: "car" | "scooter" | null;
  vehicle: ApprovalVehicle | null;
  vehicles: ApprovalVehicle[];
  /** The plate is new: approving adds this vehicle to the company in Ops Hub. */
  vehicle_to_create: NewVehicleSuggestion | null;
  /** The plate is already in Ops Hub: whose vehicle it is. */
  plate_registered: RegisteredPlate | null;
  /** Whose the vehicle is: Directory's owner of the vehicle picked, or the owner the
   * request names for a new one. Null while the owner is not known. */
  owner_name?: string | null;
  owner_email?: string | null;
  start_date: string;
  start_date_source: "requested" | "earliest" | "staff";
  earliest_start_date: string;
  first_month: "full" | "half";
  free_count: number;
  /** DC-98: staff pick a zone (null: any zone), never a space. The zones of the vehicle's
   * type with their free count; `space` is the space code took there, which the reply names
   * and the approve call sends back as `space_id`. */
  zones: ZoneFree[];
  zone_id: string | null;
  space: SpaceCandidate | null;
  space_id: string | null;
  cards_in_stock: number;
  card_code: string | null;
  card_source: "stock" | "staff" | null;
  checks: ApprovalCheck[];
  reply: {
    language: "vi" | "en";
    to: string;
    subject: string;
    body: string;
  } | null;
  /** The request's current AI draft, offered in the reply box beside the confirmation. */
  ai_draft: {
    id: string;
    language: "vi" | "en";
    subject: string | null;
    body: string;
  } | null;
  approved: ParkedVehicle[];
  /** A request for several vehicles: each of them, approved one at a time. */
  email_vehicles: EmailVehicle[];
  vehicle_index: number | null;
};

/** One vehicle of the approve-all screen (DC-41), worked out like the one-vehicle screen. */
export type ApprovalLine = {
  index: number;
  vehicle_owner: string | null;
  owner_email: string | null;
  vehicle_model: string | null;
  plate_text: string | null;
  duplicate_plate: boolean;
  already_approved: ParkedVehicle | null;
  proposal: ApprovalProposal;
  /** The email gave no plate for it: staff may take it off this approval. */
  removable: boolean;
  /** No space it could take now: staff may leave it for later and approve the others. */
  can_wait: boolean;
};

/** Approve every vehicle of a request at once, with one confirmation. */
export type ApprovalAll = {
  request_id: string;
  request_number: number;
  status: string;
  company_name: string | null;
  sender: string;
  asked_at: string;
  start_date: string;
  start_date_source: "requested" | "earliest" | "staff";
  earliest_start_date: string;
  first_month: "full" | "half";
  cards_in_stock: number;
  lines: ApprovalLine[];
  checks: ApprovalCheck[];
  reply: ApprovalProposal["reply"];
  ai_draft: ApprovalProposal["ai_draft"];
  approved: ParkedVehicle[];
  /** The vehicles staff took off, as the email gives them. */
  removed: EmailVehicle[];
  /** The vehicles staff left for later: not approved now, the request stays open. */
  later: EmailVehicle[];
};

/** DC-41 (one reply): approving sends no email, so `sent` is always false and
 * `send_error` null. */
export type ApprovalAllResult = {
  request: RequestDetail;
  allocations: ParkedVehicle[];
  sent: boolean;
  send_error: string | null;
};

export type EmailVehicle = {
  index: number;
  vehicle_type: "car" | "scooter" | null;
  vehicle_owner: string | null;
  owner_email: string | null;
  owner_is_sender: boolean;
  vehicle_model: string | null;
  plate_text: string | null;
  approved: boolean;
  duplicate_plate: boolean;
};

/** DC-41 (one reply): approving sends no email, so `sent` is always false and
 * `send_error` null. */
export type ApprovalResult = {
  request: RequestDetail;
  allocation: ParkedVehicle;
  sent: boolean;
  send_error: string | null;
};
