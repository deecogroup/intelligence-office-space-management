/** Billing API types (US-20 notices, US-13 recheck, US-14 corrections). Money comes as
 * decimal strings from the API and is shown in whole VND. */

export type NoticeStatus = "draft" | "proposed" | "approved" | "sent" | "failed" | "superseded";

export type Notice = {
  id: string;
  company_id: string | null;
  period_year: number;
  period_month: number;
  notice_number: string | null;
  status: NoticeStatus;
  approved_by: string | null;
  approved_at: string | null;
  sent_at: string | null;
  failed_reason: string | null;
  email_to: string | null;
  corrects_notice_id: string | null;
  created_at: string;
  proposed_by: string | null;
  proposed_at: string | null;
  /** Set on a superseded notice: the approved correction that replaced it. */
  replaced_by_notice_id: string | null;
  replaced_by_notice_number: string | null;
  /** US-20 list view, filled by the backend. */
  company_name: string | null;
  line_count: number;
  total: string;
  /** US-20 admin-ops: the notice's issue and due dates, "YYYY-MM-DD" (null until set). */
  issue_date: string | null;
  due_date: string | null;
  /** Set when staff mark the notice paid; null while it is unpaid. */
  paid_at: string | null;
  /** True once a staff member edited the lines by hand (US-20 admin-ops). */
  manually_adjusted: boolean;
  /** Sent, unpaid and past its due date (Vietnam date). */
  overdue: boolean;
  /** On a correction: the notice it replaces, that notice's total and paid date. */
  replaces_notice_number: string | null;
  replaces_total: string | null;
  replaces_paid_at: string | null;
  /** On a superseded notice: whether the correction that replaced it has been sent. */
  replacement_sent: boolean | null;
  /** Rate cards missing when the lines were made ("car_full_month"): the notice is held. */
  missing_rates: string[];
};

/** One row of a notice's send history (GET /v1/billing/notices/{id}/sends). */
export type NoticeSend = {
  to: string | string[];
  sent_at: string;
  actor: string | null;
  status: string;
  kind: string;
};

/** Billing's share of the mailbox's daily limit, counted over the last 24 hours. */
export type SendQuota = { limit: number; sent_last_24h: number; remaining: number };

/** What "Approve and send all ready" did. */
export type SendReadyResult = {
  sent: Notice[];
  failed: Notice[];
  no_email: number;
  held: number;
  awaiting_correction: number;
  left_over: number;
  stopped_reason: string | null;
  quota: SendQuota;
};

export type NoticeLine = {
  id: string;
  /** DC-78: office rent and service charge from room leases; "other" is a hand-added charge. */
  line_type: "allocation" | "card_fee" | "office_rent" | "office_service" | "other";
  vehicle_type: "car" | "scooter" | null;
  billing_unit: "full_month" | "half_month" | null;
  description: string | null;
  amount: string;
  vat_rate: string;
  vat_amount: string;
  total: string;
  /** What the line was made from, frozen with the notice; `manual` when staff set it by hand. */
  details?: { manual?: boolean; same_month?: boolean; [key: string]: unknown } | null;
};

export type NoticeDetail = Notice & { lines: NoticeLine[] };

export type RecheckLine = {
  line_id: string;
  line_type: string;
  vehicle_type: string | null;
  billing_unit: string | null;
  description: string | null;
  stored_total: string;
  computed_total: string;
  matches: boolean;
};

export type Recheck = {
  notice_id: string;
  outcome: "correct" | "mismatch" | "cannot_tell";
  cannot_tell_reason: string | null;
  lines: RecheckLine[];
};

export type ReplyDraft = { language: "vi" | "en"; subject: string; body: string };

export type Correction = {
  correction: NoticeDetail;
  original: Notice;
  old_total: string;
  new_total: string;
  /** New minus old: negative is a credit for the customer. */
  difference: string;
  needs_second_approver: boolean;
  /** The customer's language first. */
  reply_drafts: ReplyDraft[];
};

/** US-15: accounting's outcome of a dispute sent to them; "open" until they set it. */
export type EscalationStatus = "open" | "mismatch" | "notice_correct" | "handed_back";
export type EscalationOutcome = Exclude<EscalationStatus, "open">;

export type Escalation = {
  id: string;
  request_id: string;
  notice_id: string;
  status: EscalationStatus;
  recheck_reason: string | null;
  outcome_note: string | null;
  resolved_by: string | null;
  resolved_at: string | null;
  created_by: string;
  created_at: string;
};

/** US-15: the holding reply in both languages, the request's language first. */
export type HoldingReply = { reply_drafts: ReplyDraft[]; accounting_configured: boolean };

export const ESCALATION_STATUS_NAMES: Record<EscalationStatus, string> = {
  open: "Waiting for accounting",
  mismatch: "Mismatch: propose a corrected notice",
  notice_correct: "Notice correct: reply to the customer",
  handed_back: "Handed back to staff",
};

export const NOTICE_STATUS_NAMES: Record<NoticeStatus, string> = {
  draft: "Draft",
  proposed: "Waiting for accounting",
  approved: "Approved, not sent",
  sent: "Sent",
  failed: "Send failed",
  superseded: "Replaced",
};

/** Whole VND with thousands separators, e.g. 550,000 VND; `signed` adds + or -. */
export function formatVnd(amount: string | number, signed = false) {
  const value = Math.round(Number(amount));
  const text = Math.abs(value).toLocaleString("en-US");
  const sign = value < 0 ? "-" : signed && value > 0 ? "+" : "";
  return `${sign}${text} VND`;
}

/** "Scooter, full month" for a parking line; the description for a card fee. */
export function lineLabel(line: {
  line_type: string;
  vehicle_type: string | null;
  billing_unit: string | null;
  description: string | null;
}) {
  if (line.line_type !== "allocation") return line.description ?? "Card fee";
  const vehicle = line.vehicle_type === "car" ? "Car" : "Scooter";
  const unit = line.billing_unit === "half_month" ? "half month" : "full month";
  const base = `${vehicle}, ${unit}`;
  return line.description ? `${base} — ${line.description}` : base;
}
