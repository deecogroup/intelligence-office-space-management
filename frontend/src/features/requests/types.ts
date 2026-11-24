export type StatusGroup = "needs_staff" | "waiting_on_customer" | "closed";

export type RequestListItem = {
  id: string;
  request_number: number;
  status: string;
  status_group: StatusGroup;
  status_reason: string | null;
  sender_external_id: string;
  sender_name: string | null;
  subject: string | null;
  has_text: boolean;
  received_at: string;
  last_message_at: string;
  message_count: number;
  type: string | null;
  type_source: "ai" | "staff" | null;
};

export const GROUP_NAMES: Record<StatusGroup, string> = {
  needs_staff: "Needs staff",
  waiting_on_customer: "Waiting on customer",
  closed: "Closed",
};

/** The 14 statuses agreed on 21 Nov (#38). */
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
  waiting_on_customer: ["needs_info", "waiting_for_reply"],
  closed: ["sent", "handled_manually", "closed_no_reply", "forwarded", "closed"],
};

export const GROUP_COLORS: Record<StatusGroup, string> = {
  needs_staff: "orange",
  waiting_on_customer: "blue",
  closed: "default",
};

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

export const TYPE_COLORS: Record<RequestType, string> = {
  new_space: "green",
  change_vehicle: "cyan",
  adjust_space: "geekblue",
  cancel_space: "volcano",
  fee_dispute: "gold",
  card_replacement: "purple",
  other: "default",
};

export function typeName(type: string | null): string {
  return type && type in TYPE_NAMES ? TYPE_NAMES[type as RequestType].en : "Not labelled";
}

/** In the order of BeBee's monthly parking list template (US-06). */
export const FIELD_NAMES: Record<string, string> = {
  vehicle_owner: "Vehicle owner",
  plate: "Plate",
  vehicle_model: "Brand and model",
  vehicle_type: "Car or scooter",
  start_date: "Start date",
  end_date: "End date",
  notice_number: "Notice number",
};

export const REASON_NAMES: Record<string, string> = {
  ai_timeout: "The AI did not answer in time.",
  ai_invalid: "The AI gave an answer that could not be used.",
  empty_body: "The email has no text.",
  details_requested: "Staff asked the customer for the missing details.",
};

export type PlateValue = { text: string; normalized: string; verified: boolean };

export type DateValue = {
  text: string;
  value: string | null;
  source: "text" | "relative" | null;
  ambiguous: boolean;
  candidates: string[];
};

export type Extracted = {
  vehicle_type: "car" | "scooter" | null;
  /** US-06: as the customer wrote them. */
  vehicle_owner: string | null;
  vehicle_model: string | null;
  plate: PlateValue | null;
  start_date: DateValue | null;
  end_date: DateValue | null;
  notice_number: string | null;
  missing_fields: string[];
  unclear: boolean;
  not_found: string[];
  /** The start date leaves no full day to register the card: staff decide. */
  start_date_too_soon: boolean;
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
  created_at: string;
  closed_at: string | null;
  messages: MessageRead[];
  history: StatusChange[];
  type: string | null;
  type_source: "ai" | "staff" | null;
  language: string | null;
  summary: string | null;
  summary_en: string | null;
  extracted: Extracted | null;
  ai_results: AiResult[];
  corrections: LabelCorrection[];
  drafts: ReplyDraft[];
  /** US-05: the latest free-space check (New space requests only). */
  availability: AvailabilityCheck | null;
  /** What the check waits for before it can run. */
  availability_pending: "vehicle_type" | null;
  /** US-06: the template details the type needs, and those still missing. */
  details_required: string[];
  details_missing: string[];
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
};

export const AVAILABILITY_TRIGGER_NAMES: Record<AvailabilityCheck["trigger"], string> = {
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
  /** At most one draft is `current`; earlier ones are `replaced`. */
  status: "current" | "replaced" | "failed";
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
export const ASK_INSTRUCTIONS = ["ask_missing_details", "ask_remaining_details", "ask_vehicle_type"];

/** An ISO date (YYYY-MM-DD) as dd/mm/yyyy, the way BeBee writes dates. */
export function formatDate(value: string): string {
  const [year, month, day] = value.split("-");
  return `${day}/${month}/${year}`;
}
