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
