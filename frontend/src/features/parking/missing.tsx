import type { ConfirmationDraft } from "./types";

/* Approve stays greyed out until every required detail is there (DC-51). Review change has
 * one Approve at the end of the page for all the request's vehicles, with a summary above it
 * of what each vehicle still lacks. */

/** "Missing: the new plate and the effective date." or null when nothing is missing. */
export function missingText(items: (string | false | null | undefined)[]): string | null {
  const list = items.filter((item): item is string => !!item);
  if (list.length === 0) return null;
  const joined = list.length === 1 ? list[0] : `${list.slice(0, -1).join(", ")} and ${list[list.length - 1]}`;
  return `Missing: ${joined}.`;
}

/** Why the Approve button beside it cannot be clicked yet. */
export function ApproveHint({ text }: { text: string | null }) {
  return text ? <span className="sr-missing-text approve-hint">{text}</span> : null;
}

/** What one approval saved: a line for staff and the confirmation drafts for the reply. */
export type ApprovalResult = { text: string; drafts: ConfirmationDraft[] };

/** One vehicle's part of the page's single Approve, reported by its panel. */
export type ApprovalPlan = {
  /** Required details this vehicle still lacks. */
  missing: string[];
  /** Another reason it cannot be approved yet ("Checking…", no free space, a lease limit). */
  blocked: string | null;
  /** The "How to fix" guide for what stops it (DC-85), when one is written. */
  guide?: string | null;
  /** Saves it. `confirm`: staff accepted the warnings the backend raised the first time. */
  run: (confirm: boolean) => Promise<ApprovalResult>;
  /** The confirmation approving would send, when the panel can show it beforehand (Cancel space). */
  drafts?: ConfirmationDraft[];
};

/** Panels report their plan under their allocation id; null when they go away. */
export type PlanReporter = (allocationId: string, plan: ApprovalPlan | null) => void;

export const CHECKING = "Checking…";
