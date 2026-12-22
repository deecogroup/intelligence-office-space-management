import { type AiPending, STATUS_NAMES, STATUS_TONES, typeName } from "./types";

/**
 * Status and request type never look alike (ui-guide.md, principle 7): status is a filled
 * square chip, type an outlined rounded chip with a tag icon. Both always carry text, so
 * colour is never the only signal. Styles live in globals.css (`.sr-chip`, `.sr-type`).
 */

export function StatusChip({ status }: { status: string }) {
  return (
    <span className={`sr-chip sr-tone-${STATUS_TONES[status] ?? "grey"}`}>
      {STATUS_NAMES[status] ?? status}
    </span>
  );
}

export function TypeChip({ type }: { type: string | null }) {
  return (
    <span className={type ? "sr-type" : "sr-type sr-type-none"}>
      <TagIcon />
      {typeName(type)}
    </span>
  );
}

/** US-18: no staff action after the last reminder. Text, not only colour. */
export function OverdueChip() {
  return <span className="sr-chip sr-overdue">Overdue</span>;
}

/** US-15: the request waits for accounting (a fee dispute the recheck cannot settle). */
export function AccountingChip() {
  return <span className="sr-chip sr-tone-amber">With accounting</span>;
}

/** The AI is still reading the request or writing its draft. */
export function AiCheckingChip({ pending }: { pending: AiPending }) {
  return (
    <span className="sr-chip sr-ai-checking" title={AI_PENDING_TEXT[pending]}>
      <span className="sr-ai-dot" aria-hidden />
      AI checking
    </span>
  );
}

export const AI_PENDING_TEXT: Record<AiPending, string> = {
  reading: "The AI is reading the email: type, details and summary.",
  drafting: "The AI is checking free spaces and writing the draft reply.",
  scanning:
    "The attached files are being read for vehicle details; the reply waits for them.",
};

function TagIcon() {
  return (
    <svg width="11" height="11" viewBox="0 0 16 16" aria-hidden="true" focusable="false">
      <path
        d="M1.5 1.5h6l7 7-6 6-7-7z"
        fill="none"
        stroke="currentColor"
        strokeWidth="1.5"
        strokeLinejoin="round"
      />
      <circle cx="5" cy="5" r="1.2" fill="currentColor" />
    </svg>
  );
}
