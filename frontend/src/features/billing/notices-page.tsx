"use client";

import { Alert, App, Button, Input, InputNumber, Modal, Select, Space, Spin, Table, Typography } from "antd";
import type { TableColumnsType } from "antd";
import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";
import { Chip, ListCard, SectionHeader, StatTile } from "@/components/ops";
import { useOpsCompany } from "@/components/ops-company";
import { tenantRequest, useDevTenant } from "@/features/dev-tenant";
import { errorMessage } from "@/lib/api";
import {
  type Notice,
  type NoticeDetail,
  type NoticeLine,
  type NoticeSend,
  type NoticeStatus,
  type SendQuota,
  type SendReadyResult,
  formatVnd,
  lineLabel,
} from "./types";
import {
  type EditLine,
  FoldHeader,
  VehicleEditor,
  isVehicleLine,
  lineVat,
  num,
  vehicleFields,
} from "./vehicle-editor";

/** A card fee line already on the notice: shown folded with the other card fees. */
const isCardLine = (l: EditLine) => !!l.id && l.line_type === "card_fee";

/** "Lost card × 2 · Damaged card × 1" from the card fee lines' English text. */
function cardSummary(descriptions: (string | null)[]): string {
  const counts = new Map<string, number>();
  for (const d of descriptions) {
    const kind = englishPart(d).split(":")[0].trim() || "Card fee";
    counts.set(kind, (counts.get(kind) ?? 0) + 1);
  }
  return [...counts].map(([kind, n]) => `${kind} × ${n}`).join(" · ");
}

/* Payment notices (US-20, #61; ui-guide.md "Payment notices" and the "Admin > Payment
 * notices" mock). Admin, Billing group. Staff make the month's notices, check each one, then
 * approve and send it; every amount is calculated by the backend from the rate cards.
 *
 * Workflow on this page:
 * 1. Pick the month. Drafts are generated automatically on every month load; the backend is
 *    idempotent and also picks up newly-active companies, so there is no manual "Regenerate".
 * 2. Pick a notice: its lines (full or half month, amount, VAT, total), its recipients and
 *    the snapshot time. A notice with a line that has no rate is held and cannot be approved.
 * 3. "Approve and send" approves the draft and sends it from the parking mailbox; a failed
 *    one is sent again with "Send again" (never twice). "Approve and send all ready" does
 *    every ready notice of the month within the daily limit.
 * 4. Admin-ops (US-20): staff can edit a draft/approved notice's amounts by hand (a manual
 *    adjustment), raise a correction for a sent one, mark it paid/unpaid, and resend it or
 *    send it to another address. The AI never writes these amounts: staff do (DC-61).
 * Decisions: docs/decisions/DC-61-us-20-payment-notices.md. */

type RateCard = { vehicle_type: "car" | "scooter"; billing_unit: string; amount: string };
type Tone = "warn" | "info" | "active" | "danger" | "inactive" | "new";

// Status chips: words from the mock ("Ready to approve"), never colour alone.
const STATUS: Record<NoticeStatus, { label: string; tone: Tone }> = {
  draft: { label: "Ready to approve", tone: "warn" },
  proposed: { label: "Correction waiting for accounting", tone: "new" },
  approved: { label: "Approved, not sent", tone: "info" },
  sent: { label: "Sent", tone: "active" },
  failed: { label: "Send failed", tone: "danger" },
  superseded: { label: "Replaced", tone: "inactive" },
};

const isHeld = (n: Notice) => n.status === "draft" && n.missing_rates.length > 0;
/** What "Approve and send all ready" sends: the backend uses the same rule. */
const isReady = (n: Notice) =>
  (n.status === "draft" || n.status === "approved" || n.status === "failed") && !isHeld(n) && !!n.email_to;

/** A correction of this notice still waiting for approval, if any: the notice is then not
 * sent or resent (the backend refuses it too). */
function pendingCorrectionOf(rows: Notice[], n: Notice) {
  return rows.find((c) => c.corrects_notice_id === n.id && (c.status === "proposed" || c.status === "draft")) ?? null;
}

function chip(n: Notice) {
  return isHeld(n) ? { label: "Held: rate missing", tone: "danger" as Tone } : STATUS[n.status];
}

/** The status filter of the list; the export takes the same key (backend
 * `EXPORT_STATUS_FILTERS`). "All" lists every notice with its related versions grouped
 * (`groupVersions`); its export holds each notice's latest version only (a pending correction
 * in place of the notice it corrects), so a total never counts a notice twice. The `all` test
 * is that latest version, used for the export count. */
const STATUS_FILTERS = [
  { key: "all", label: "All", test: (n: Notice) => n.status !== "proposed" && n.status !== "superseded" },
  { key: "ready", label: "Ready to approve", test: (n: Notice) => n.status === "draft" && !isHeld(n) },
  { key: "held", label: "Held: rate missing", test: isHeld },
  { key: "approved", label: "Approved, not sent", test: (n: Notice) => n.status === "approved" },
  { key: "sent_unpaid", label: "Sent, not paid", test: (n: Notice) => n.status === "sent" && !n.paid_at },
  {
    key: "paid",
    label: "Paid",
    test: (n: Notice) => !!n.paid_at && n.status !== "proposed" && n.status !== "superseded",
  },
  { key: "failed", label: "Send failed", test: (n: Notice) => n.status === "failed" },
  { key: "proposed", label: "Correction waiting for accounting", test: (n: Notice) => n.status === "proposed" },
  { key: "superseded", label: "Replaced", test: (n: Notice) => n.status === "superseded" },
] as const;
type StatusFilter = (typeof STATUS_FILTERS)[number]["key"];
const isStatusFilter = (v: string | null): v is StatusFilter => STATUS_FILTERS.some((f) => f.key === v);

/** Every version of each notice, grouped (BeBee, 13 Dec 2026), newest version on top: a
 * correction waiting for approval above the notice it corrects, then older versions. A group
 * is listed when any of its numbers matches the search. Returns the rows and the ids listed
 * under another version of the same notice. */
function groupVersions(items: Notice[], search: string) {
  const byId = new Map(items.map((n) => [n.id, n]));
  const rootOf = (n: Notice) => {
    let c = n;
    const seen = new Set<string>();
    while (c.corrects_notice_id && byId.has(c.corrects_notice_id) && !seen.has(c.id)) {
      seen.add(c.id);
      c = byId.get(c.corrects_notice_id)!;
    }
    return c.id;
  };
  const groups = new Map<string, Notice[]>();
  for (const n of items) {
    const root = rootOf(n);
    groups.set(root, [...(groups.get(root) ?? []), n]);
  }
  const listed: Notice[] = [];
  const nested = new Set<string>();
  for (const group of groups.values()) {
    if (!group.some((n) => matchesNumber(n, search))) continue;
    const ordered = [...group].sort((a, b) => b.created_at.localeCompare(a.created_at));
    ordered.forEach((n, i) => {
      listed.push(n);
      if (i > 0) nested.add(n.id);
    });
  }
  return { listed, nested };
}

/** Notice number search: part of the number, any case (the backend does the same). */
function matchesNumber(n: Notice, search: string) {
  return (n.notice_number ?? "").toLowerCase().includes(search.trim().toLowerCase());
}

/** Write a list setting to the URL, so a reload keeps it and the link can be shared. */
function setUrlParam(name: string, value: string | null) {
  if (typeof window === "undefined") return;
  const url = new URL(window.location.href);
  if (value) url.searchParams.set(name, value);
  else url.searchParams.delete(name);
  window.history.replaceState(window.history.state, "", url);
}

/** "car_full_month" -> "car, full month". */
function rateLabel(key: string) {
  const [vehicle, ...unit] = key.split("_");
  return `${vehicle}, ${unit.join(" ")}`;
}

// --- Grouped line table helpers ---

type GroupKey = "scooter_full" | "scooter_half" | "car_full" | "car_half";

interface GroupedLine {
  /** A group key, or the line id for an office line (each lease is its own row, DC-78). */
  key: GroupKey | string;
  label: string;
  qty: number;
  /** Sum of line.amount in the group (pre-VAT). */
  amount: number;
  /** The group's VAT rate string, e.g. "0.10" (lines of one group share price and rate). */
  vat_rate: string;
  /** Sum of line.total in the group (VAT-inclusive). */
  total: number;
}

const GROUP_ORDER: GroupKey[] = ["scooter_full", "scooter_half", "car_full", "car_half"];

const GROUP_LABELS: Record<GroupKey, string> = {
  scooter_full: "Scooter, full month",
  scooter_half: "Scooter, half month",
  car_full: "Car, full month",
  car_half: "Car, half month",
};

function getGroupKey(line: Pick<NoticeLine, "vehicle_type" | "billing_unit">): GroupKey {
  const v = line.vehicle_type === "car" ? "car" : "scooter";
  const u = line.billing_unit === "half_month" ? "half" : "full";
  return `${v}_${u}` as GroupKey;
}

/** The English half of an office line's text ("Office rent: Room 3.02 (…) / Tiền thuê …"). */
function englishPart(description: string | null) {
  return (description ?? "Office space").split(" / ")[0];
}

/** The notice's lines for the view: every fee other than parking one by one (card fees,
 * office lines (DC-78), other charges), and parking grouped by (vehicle type, unit, price,
 * VAT rate) like the PDF invoice, so a group's quantity x price is its amount; a hand-set
 * parking line stays on its own. */
function groupLines(lines: NoticeLine[]): { fees: GroupedLine[]; cards: GroupedLine[]; parking: GroupedLine[] } {
  const map = new Map<string, GroupedLine & { order: number }>();
  const fees: GroupedLine[] = [];
  const cards: GroupedLine[] = [];
  const handSet: GroupedLine[] = [];
  for (const line of lines) {
    if (line.line_type !== "allocation" || line.details?.manual) {
      (line.line_type === "allocation" ? handSet : line.line_type === "card_fee" ? cards : fees).push({
        key: line.id,
        label: line.line_type === "allocation" ? lineLabel(line) : englishPart(line.description),
        qty: 1,
        amount: Number(line.amount),
        vat_rate: line.vat_rate,
        total: Number(line.total),
      });
      continue;
    }
    const group = getGroupKey(line);
    const key = `${group}:${Number(line.amount)}:${Number(line.vat_rate)}`;
    const existing = map.get(key);
    if (existing) {
      existing.qty += 1;
      existing.amount += Number(line.amount);
      existing.total += Number(line.total);
    } else {
      map.set(key, {
        key,
        label: GROUP_LABELS[group],
        qty: 1,
        amount: Number(line.amount),
        vat_rate: line.vat_rate,
        total: Number(line.total),
        order: GROUP_ORDER.indexOf(group),
      });
    }
  }
  const groups = [...map.values()].sort((a, b) => a.order - b.order || b.amount / b.qty - a.amount / a.qty);
  return { fees, cards, parking: [...groups, ...handSet] };
}

/** A "YYYY-MM-DD" (or ISO) date as "03 Dec 2026"; the dash for an empty value. */
function formatDate(value: string | null): string {
  if (!value) return "—";
  const date = new Date(`${value.slice(0, 10)}T00:00:00Z`);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleDateString("en-GB", { day: "2-digit", month: "short", year: "numeric", timeZone: "UTC" });
}

/** Payment status cell: the paid date, or "Unpaid" once sent, or a dash before that. */
function paymentStatus(n: Notice) {
  if (n.paid_at) return `Paid ${formatDate(n.paid_at)}`;
  return n.status === "sent" ? "Unpaid" : "—";
}

/** Columns, built with the set of "out of sync" notice ids so the Status cell can flag them. */
function buildColumns(
  outOfSync: Set<string>,
  handEdited: Set<string>,
  nested: Set<string>,
): TableColumnsType<Notice> {
  return [
    {
      title: "Notice",
      dataIndex: "notice_number",
      width: 170,
      // Another version of the notice above it (a pending correction or a replaced notice).
      render: (num: string | null, n: Notice) =>
        nested.has(n.id) ? <span style={{ paddingLeft: 12 }}>↳ {num}</span> : num,
    },
    {
      title: "Company",
      dataIndex: "company_name",
      render: (name: string | null) => <strong style={{ fontWeight: 600 }}>{name ?? "Unknown company"}</strong>,
    },
    {
      title: "Issue date",
      dataIndex: "issue_date",
      width: 130,
      render: (value: string | null) => formatDate(value),
    },
    {
      title: "Due date",
      dataIndex: "due_date",
      width: 130,
      render: (value: string | null) => formatDate(value),
    },
    {
      title: "Total with VAT",
      dataIndex: "total",
      width: 150,
      align: "right",
      render: (total: string) => formatVnd(total),
    },
    {
      title: "Payment status",
      width: 150,
      render: (_: unknown, n: Notice) => paymentStatus(n),
    },
    {
      title: "Status",
      width: 240,
      render: (_: unknown, n: Notice) => (
        <Space size={4} wrap>
          <Chip tone={chip(n).tone}>{chip(n).label}</Chip>
          {outOfSync.has(n.id) && (
            <Chip
              tone="warn"
              title="This notice no longer matches current parking, rates or VAT. Use Sync from parking to raise a correction."
            >
              Out of sync
            </Chip>
          )}
          {handEdited.has(n.id) && (
            <Chip tone="info" title="Edited by hand: not compared with parking. Check it yourself if parking changed.">
              Hand-edited
            </Chip>
          )}
          {n.overdue && (
            <Chip tone="danger" title={`Due ${formatDate(n.due_date)} and not marked paid.`}>
              Overdue
            </Chip>
          )}
          {n.status === "superseded" && n.replacement_sent === false && (
            <Chip tone="warn" title="The correction is approved but not sent: the customer still holds this notice.">
              Correction not sent
            </Chip>
          )}
        </Space>
      ),
    },
  ];
}

/** "2026-11" for the month containing today, in the building's time zone. */
function thisMonth() {
  return new Date().toLocaleDateString("en-CA", { timeZone: "Asia/Ho_Chi_Minh" }).slice(0, 7);
}

/** "YYYY-MM" with a real month 01-12. */
const MONTH_RE = /^\d{4}-(0[1-9]|1[0-2])$/;

/** The month in the ?month= query, if it is a valid "YYYY-MM"; otherwise null. */
function monthFromUrl(): string | null {
  if (typeof window === "undefined") return null;
  const m = new URLSearchParams(window.location.search).get("month");
  return m && MONTH_RE.test(m) ? m : null;
}

function monthName(year: number, month: number) {
  return new Date(Date.UTC(year, month - 1, 1)).toLocaleDateString("en-GB", {
    month: "long",
    year: "numeric",
    timeZone: "UTC",
  });
}

/** Fetch notices, rates and quota independently so one failure does not block the others. */
async function fetchNotices(tenantId: string, year: number, month: number) {
  const query = new URLSearchParams({ year: String(year), month: String(month) });
  const [noticesResult, ratesResult, quotaResult, driftResult] = await Promise.allSettled([
    tenantRequest<Notice[]>(tenantId, `/v1/billing/notices?${query}`),
    tenantRequest<RateCard[]>(tenantId, "/v1/billing/rate-cards"),
    tenantRequest<SendQuota>(tenantId, "/v1/billing/notices/send-quota"),
    tenantRequest<{ out_of_sync: string[]; hand_edited?: string[] }>(
      tenantId,
      `/v1/billing/notices/out-of-sync?${query}`,
    ),
  ]);
  const notices = noticesResult.status === "fulfilled" ? noticesResult.value : null;
  const rates = ratesResult.status === "fulfilled" ? ratesResult.value : null;
  const quota = quotaResult.status === "fulfilled" ? quotaResult.value : null;
  // Drift is a non-critical hint; if it fails, just show no "out of sync" flags.
  const outOfSync = driftResult.status === "fulfilled" ? driftResult.value.out_of_sync : [];
  const handEdited = driftResult.status === "fulfilled" ? (driftResult.value.hand_edited ?? []) : [];
  const rows = notices ? [...notices].sort((a, b) => (a.company_name ?? "").localeCompare(b.company_name ?? "")) : null;
  const errors: string[] = [];
  if (!notices) errors.push("notices");
  if (!rates) errors.push("rate cards");
  if (!quota) errors.push("send quota");
  return { rows, rates, quota, errors, outOfSync, handEdited };
}

/** GET /notices/sync-preview: what Sync would change, read before it runs. */
type SyncPreviewChange = {
  kind: "added" | "removed" | "changed" | "orphan";
  description: string;
  before: number | null;
  after: number | null;
};
type SyncPreviewNotice = {
  notice_id: string | null;
  notice_number: string | null;
  company_name: string;
  status: string | null;
  action: "update_draft" | "new_correction" | "update_correction" | "new_notice" | "drop_correction";
  hand_edited: boolean;
  kept_hand_set: number;
  total_before: number;
  total_after: number;
  missing_rates: string[];
  changes: SyncPreviewChange[];
};
type SyncPreview = { notices: SyncPreviewNotice[]; skipped: string[] };

const SYNC_ACTION_LABEL: Record<SyncPreviewNotice["action"], string> = {
  update_draft: "Draft updated in place",
  new_correction: "New correction to approve",
  update_correction: "Correction to approve, refilled",
  new_notice: "New draft notice",
  drop_correction: "Matches current data again: the correction Sync made is removed",
};
const CHANGE_MARK: Record<SyncPreviewChange["kind"], string> = {
  added: "+",
  removed: "−",
  changed: "~",
  orphan: "!",
};

/** One notice in the Sync confirm: what its next version changes and what it keeps. */
function SyncPreviewItem({ n }: { n: SyncPreviewNotice }) {
  const diff = n.total_after - n.total_before;
  const shown = n.changes.slice(0, 8);
  return (
    <div style={{ borderTop: "1px solid #f0f0f0", padding: "8px 0" }}>
      <div style={{ display: "flex", justifyContent: "space-between", gap: 8 }}>
        <Typography.Text strong>
          {n.notice_number ?? "New"} · {n.company_name}
        </Typography.Text>
        <Typography.Text type={diff === 0 ? "secondary" : diff > 0 ? "warning" : "success"}>
          {formatVnd(String(n.total_before))} → {formatVnd(String(n.total_after))}
        </Typography.Text>
      </div>
      <Typography.Text type="secondary" style={{ fontSize: 12 }}>
        {SYNC_ACTION_LABEL[n.action]}
        {n.hand_edited
          ? ` · edited by hand: ${n.kept_hand_set} hand-set line(s) kept as they are`
          : ""}
      </Typography.Text>
      {n.missing_rates.length > 0 && (
        <div>
          <Typography.Text type="danger" style={{ fontSize: 12 }}>
            Held: no rate for {n.missing_rates.join(", ")}; those lines are left out until the rate is set.
          </Typography.Text>
        </div>
      )}
      <ul style={{ margin: "4px 0 0", paddingLeft: 18, fontSize: 12 }}>
        {shown.map((c, i) => (
          <li key={i}>
            {CHANGE_MARK[c.kind]} {c.description}
            {c.kind === "changed"
              ? `: ${formatVnd(String(c.before))} → ${formatVnd(String(c.after))}`
              : ` (${formatVnd(String(c.after ?? c.before))})`}
            {c.kind === "orphan" && " — set by hand, but its vehicle, card or lease has ended; still charged"}
          </li>
        ))}
        {n.changes.length > shown.length && <li>… {n.changes.length - shown.length} more line(s)</li>}
      </ul>
    </div>
  );
}

/** Result of POST /notices/sync-from-parking. */
type SyncResult = {
  drafts_synced: number;
  corrections_created: number;
  corrections_updated: number;
  unchanged: number;
};

export function PaymentNoticesPage() {
  const { message, modal } = App.useApp();
  // BeBee's sample tenant until sign-in gives the tenant (the tenant box left in #64).
  const [tenantId] = useDevTenant();
  // The company chosen in the sidebar narrows the list and the export.
  const { company } = useOpsCompany();
  // Start from the ?month= in the URL (if valid), else this month. setMonth writes the
  // choice back to the URL, so a reload keeps the month and the link is shareable.
  const [month, setMonthState] = useState(() => monthFromUrl() ?? thisMonth());
  const setMonth = useCallback((next: string) => {
    setMonthState(next);
    if (typeof window !== "undefined") {
      const url = new URL(window.location.href);
      url.searchParams.set("month", next);
      window.history.replaceState(window.history.state, "", url);
    }
  }, []);
  const [statusFilter, setStatusFilterState] = useState<StatusFilter>(() => {
    const v = typeof window === "undefined" ? null : new URLSearchParams(window.location.search).get("status");
    return isStatusFilter(v) ? v : "all";
  });
  const setStatusFilter = (next: StatusFilter) => {
    setStatusFilterState(next);
    setUrlParam("status", next === "all" ? null : next);
  };
  const [search, setSearchState] = useState(() =>
    typeof window === "undefined" ? "" : (new URLSearchParams(window.location.search).get("number") ?? ""),
  );
  const setSearch = (next: string) => {
    setSearchState(next);
    setUrlParam("number", next.trim() || null);
  };
  const [rows, setRows] = useState<Notice[]>([]);
  const [rates, setRates] = useState<RateCard[] | null>(null);
  const [quota, setQuota] = useState<SendQuota | null>(null);
  const [batch, setBatch] = useState<SendReadyResult | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [exporting, setExporting] = useState(false);
  const [syncing, setSyncing] = useState(false);
  const [outOfSync, setOutOfSync] = useState<Set<string>>(new Set());
  const [handEdited, setHandEdited] = useState<Set<string>>(new Set());
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [panelEditing, setPanelEditing] = useState(false);
  const [year, monthNumber] = month.split("-").map(Number);

  const fetchData = useCallback(
    () =>
      fetchNotices(tenantId, year, monthNumber)
        .then((data) => {
          setRows(data.rows ?? []);
          setRates(data.rates);
          setQuota(data.quota);
          setOutOfSync(new Set(data.outOfSync ?? []));
          setHandEdited(new Set(data.handEdited ?? []));
          if (data.errors.length > 0) {
            const msg = `Could not load: ${data.errors.join(", ")}. Other data loaded OK.`;
            setLoadError(msg);
            message.warning(msg);
          } else {
            setLoadError(null);
          }
        })
        .catch(() => {
          setLoadError("Could not load the payment notices. Check that the backend is running and the database is up to date.");
          message.error("Could not load the payment notices.");
        })
        .finally(() => setLoading(false)),
    [tenantId, year, monthNumber, message],
  );

  useEffect(() => {
    void fetchData();
  }, [fetchData]);

  function reload() {
    setLoading(true);
    setLoadError(null);
    void fetchData();
  }

  // Re-sync the whole displayed month to current parking data. Drafts are rebuilt in place;
  // a sent/approved notice that no longer matches gets a proposed correction to review
  // (never changed directly). Reuses the correction flow already on this page.
  const syncFromParking = async () => {
    setSyncing(true);
    try {
      const r = await tenantRequest<SyncResult>(
        tenantId,
        "/v1/billing/notices/sync-from-parking",
        "POST",
        { period_year: year, period_month: monthNumber },
      );
      const parts: string[] = [];
      if (r.drafts_synced) parts.push(`${r.drafts_synced} draft(s) updated`);
      if (r.corrections_created) parts.push(`${r.corrections_created} correction(s) created`);
      if (r.corrections_updated) parts.push(`${r.corrections_updated} correction(s) updated`);
      if (r.unchanged) parts.push(`${r.unchanged} already in sync`);
      message.success(
        parts.length > 0 ? `Synced from parking: ${parts.join(", ")}.` : "Already in sync with parking.",
      );
      reload();
    } catch {
      message.error("Could not sync this month from parking.");
    } finally {
      setSyncing(false);
    }
  };

  // Show what Sync would change, notice by notice, before it runs (BeBee, 13 Dec 2026).
  // A hand-edited notice's new version keeps staff's lines; the dialog says how many.
  const confirmSyncFromParking = async () => {
    setSyncing(true);
    let preview: SyncPreview;
    try {
      const query = new URLSearchParams({ year: String(year), month: String(monthNumber) });
      preview = await tenantRequest<SyncPreview>(tenantId, `/v1/billing/notices/sync-preview?${query}`);
    } catch (err) {
      message.error(errorMessage(err, "Could not check what Sync would change."));
      setSyncing(false);
      return;
    }
    setSyncing(false);
    if (preview.notices.length === 0) {
      message.info(
        preview.skipped.length > 0
          ? `Nothing to sync. Left alone (a correction you made is open): ${preview.skipped.join(", ")}.`
          : "Already in sync with parking.",
      );
      return;
    }
    const handEdited = preview.notices.filter((n) => n.hand_edited).length;
    modal.confirm({
      title: `Sync changes ${preview.notices.length} notice(s)`,
      width: 640,
      content: (
        <div>
          <Typography.Paragraph type="secondary" style={{ marginBottom: 8 }}>
            Each change is made on the latest version of the notice. Drafts change in place; a sent or
            approved notice gets a correction to approve and is never changed directly.
            {handEdited > 0 &&
              ` ${handEdited} notice(s) were edited by hand: their hand-set lines stay as they are, lines you deleted stay out.`}
          </Typography.Paragraph>
          <div style={{ maxHeight: 420, overflowY: "auto" }}>
            {preview.notices.map((n) => (
              <SyncPreviewItem key={n.notice_id ?? n.company_name} n={n} />
            ))}
          </div>
          {preview.skipped.length > 0 && (
            <Typography.Paragraph type="secondary" style={{ marginTop: 8, marginBottom: 0 }}>
              Left alone (a correction you made is open): {preview.skipped.join(", ")}.
            </Typography.Paragraph>
          )}
        </div>
      ),
      okText: "Sync",
      cancelText: "Cancel",
      onOk: syncFromParking,
    });
  };

  // Auto-generate drafts on every month load. The backend is idempotent and also covers
  // newly-active companies, so this runs for every month, not only an empty one. The Set
  // guard keeps it to once per month load, so re-renders and reloads do not retrigger it.
  const autoAttempted = useRef<Set<string>>(new Set());

  useEffect(() => {
    if (loading || loadError !== null || busy) return;
    if (autoAttempted.current.has(month)) return;
    // Mark before firing so a re-render of the same month does not retrigger.
    autoAttempted.current.add(month);
    setBusy(true);
    void tenantRequest<Notice[]>(tenantId, "/v1/billing/notices/generate", "POST", {
      period_year: year,
      period_month: monthNumber,
    })
      .then(() => {
        setLoading(true);
        setLoadError(null);
        void fetchData();
      })
      .catch(() => message.error("Could not auto-generate notices for this month."))
      .finally(() => setBusy(false));
  }, [loading, loadError, busy, month, tenantId, year, monthNumber, message, fetchData]);

  // Open a correction returned by the backend in the detail modal straight away. The new draft
  // belongs to the same month, so add it to the list optimistically (no flicker) and refresh.
  const openCorrection = (correction: NoticeDetail) => {
    setRows((prev) =>
      [...prev.filter((r) => r.id !== correction.id), correction].sort((a, b) =>
        (a.company_name ?? "").localeCompare(b.company_name ?? ""),
      ),
    );
    setSelectedId(correction.id);
    void fetchData();
  };

  // Send straight away (no extra confirm dialog): the detail modal already shows the amount
  // and recipients, so the button there is the deliberate step. The batch "Approve and send
  // all ready" keeps its own confirm because it fires for many companies at once.
  const approveAndSend = async (row: Notice) => {
    setBusy(true);
    try {
      if (row.status === "draft") {
        await tenantRequest(tenantId, `/v1/billing/notices/${row.id}/approve`, "POST", {});
      }
      const sent = await tenantRequest<Notice>(tenantId, `/v1/billing/notices/${row.id}/send`, "POST");
      if (sent.status === "sent") message.success(`${row.notice_number} sent.`);
      else message.error(`${row.notice_number} was not sent (${sent.failed_reason ?? "send failed"}). Try again later.`);
    } catch (e) {
      // An approved notice stays approved when only the sending failed.
      message.error(errorMessage(e, "Could not send the notice."));
    } finally {
      setBusy(false);
      reload();
    }
  };

  // Export what the list shows: the same month, status filter, search and company.
  const exportList = async () => {
    setExporting(true);
    try {
      const query = new URLSearchParams({ year: String(year), month: String(monthNumber), status: statusFilter });
      if (search.trim()) query.set("number", search.trim());
      if (company) query.set("company_id", company.id);
      const res = await fetch(`/api/v1/billing/notices/export?${query}`, {
        headers: { "X-Tenant-Id": tenantId },
      });
      if (!res.ok) throw new Error("Export failed");
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      // The server names the file (with the company's name when one is chosen).
      const disposition = res.headers.get("content-disposition") ?? "";
      const utf8Name = /filename\*=UTF-8''([^;]+)/.exec(disposition)?.[1];
      a.download =
        (utf8Name && decodeURIComponent(utf8Name)) ??
        /filename="([^"]+)"/.exec(disposition)?.[1] ??
        `bang_ke_phi_${year}_${String(monthNumber).padStart(2, "0")}.xlsx`;
      a.click();
      URL.revokeObjectURL(url);
    } catch {
      message.error("Could not export the notices.");
    } finally {
      setExporting(false);
    }
  };

  // Sending all ready notices covers every company, so it counts them all.
  const readyRows = rows.filter((n) => isReady(n) && !pendingCorrectionOf(rows, n));
  const readyDrafts = readyRows.filter((n) => n.status === "draft");
  const readyTotal = readyRows.reduce((sum, n) => sum + Number(n.total), 0);
  const draftTotal = readyDrafts.reduce((sum, n) => sum + Number(n.total), 0);
  const sendAllReady = () =>
    modal.confirm({
      title: `Approve and send ${readyRows.length} notice(s) for ${monthName(year, monthNumber)}?`,
      content: (
        <>
          <p>
            <strong>{readyDrafts.length}</strong> draft(s) that no one has approved yet will be approved in your name (
            {formatVnd(draftTotal)}), then sent with {readyRows.length - readyDrafts.length} approved or failed
            notice(s). Total {formatVnd(readyTotal)}.
          </p>
          {readyDrafts.length > 0 && (
            <p className="ops-note">
              Drafts: {readyDrafts.map((n) => n.notice_number ?? n.company_name).join(", ")}
            </p>
          )}
          <p>
            {quota ? `Up to ${quota.remaining} can go out today; the rest wait for the next batch. ` : ""}Sent
            emails cannot be taken back.
          </p>
        </>
      ),
      okText: "Approve and send all",
      onOk: async () => {
        setBusy(true);
        try {
          const result = await tenantRequest<SendReadyResult>(tenantId, "/v1/billing/notices/send-ready", "POST", {
            period_year: year,
            period_month: monthNumber,
          });
          setBatch(result);
          message.success(`${result.sent.length} notice(s) sent.`);
        } catch (e) {
          message.error(errorMessage(e, "Could not send the notices."));
        } finally {
          setBusy(false);
          reload();
        }
      },
    });

  // The company chosen in the Ops Hub sidebar narrows the tiles and the table only.
  const inCompany = company ? rows.filter((n) => n.company_id === company.id) : rows;
  const count = (test: (n: Notice) => boolean) => inCompany.filter(test).length;
  // The table and the export: the status filter and the search on top of the company.
  const filterTest = STATUS_FILTERS.find((f) => f.key === statusFilter)?.test ?? STATUS_FILTERS[0].test;
  // "All" lists every version, grouped; the export (and its count) holds the latest only.
  const grouped = statusFilter === "all" ? groupVersions(inCompany, search) : null;
  const listed = grouped?.listed ?? inCompany.filter((n) => filterTest(n) && matchesNumber(n, search));
  const shown = grouped
    ? listed.filter((n) => n.status !== "superseded" && !pendingCorrectionOf(inCompany, n))
    : listed;
  const columns = buildColumns(outOfSync, handEdited, grouped?.nested ?? new Set());
  // With no filter, the export also lists companies parked this month that have no notice yet.
  const exportBlocked = shown.length === 0 && (statusFilter !== "all" || search.trim() !== "");
  const missingCarRate =
    rates !== null && !["full_month", "half_month"].every((u) => rates.some((r) => r.vehicle_type === "car" && r.billing_unit === u));
  const selected = rows.find((r) => r.id === selectedId) ?? null;
  const batchBlocked =
    readyRows.length === 0
      ? "No notice is ready to send."
      : quota && quota.remaining === 0
        ? `Today's limit of ${quota.limit} notices is reached. Try again tomorrow.`
        : null;

  // Compute send action labels from the selected row for the modal footer.
  const selectedHeld = selected ? isHeld(selected) : false;
  const replacedBy = selected ? pendingCorrectionOf(rows, selected) : null;
  const canSend =
    selected && !replacedBy
      ? (selected.status === "draft" && !selectedHeld) || selected.status === "approved" || selected.status === "failed"
      : false;
  const sendAction = selected
    ? selected.status === "draft"
      ? "Approve and send"
      : selected.status === "failed"
        ? "Send again"
        : "Send"
    : "Send";

  return (
    <>
      <SectionHeader
        title={`Payment notices · ${monthName(year, monthNumber)}`}
        lead="Check each notice, then approve. Approved notices are sent by email. Use the snapshot to recheck a notice later."
        extra={
          <Button loading={busy} disabled={batchBlocked !== null} title={batchBlocked ?? undefined} onClick={sendAllReady}>
            {company ? "Approve and send all ready, all companies" : "Approve and send all ready"} (
            {readyRows.length})
          </Button>
        }
      />

      <div className="stat-tiles">
        <StatTile label="Ready to approve" value={count((n) => n.status === "draft" && !isHeld(n))} loading={loading} />
        <StatTile label="Held: rate missing" value={count(isHeld)} loading={loading} />
        <StatTile label="Approved, not sent" value={count((n) => n.status === "approved")} loading={loading} />
        <StatTile label="Sent" value={count((n) => n.status === "sent")} loading={loading} />
        <StatTile label="Send failed" value={count((n) => n.status === "failed")} loading={loading} />
      </div>

      <div className="filter-bar">
        <label className="filter-field">
          <Typography.Text type="secondary">Month</Typography.Text>
          <Input
            aria-label="Month"
            type="month"
            style={{ width: 180 }}
            value={month}
            onChange={(e) => {
              if (!e.target.value) return;
              setLoading(true);
              setSelectedId(null);
              setBatch(null);
              setMonth(e.target.value);
            }}
          />
        </label>
        <label className="filter-field">
          <Typography.Text type="secondary">Status</Typography.Text>
          <Select<StatusFilter>
            aria-label="Status"
            style={{ width: 260 }}
            value={statusFilter}
            onChange={setStatusFilter}
            options={STATUS_FILTERS.map((f) => ({
              value: f.key,
              label: `${f.label} (${f.key === "all" ? inCompany.length : count(f.test)})`,
            }))}
          />
        </label>
        <label className="filter-field">
          <Typography.Text type="secondary">Notice number</Typography.Text>
          <Input.Search
            aria-label="Notice number"
            allowClear
            placeholder="e.g. BEE-2026-12-008"
            style={{ width: 220 }}
            value={search}
            onChange={(e) => setSearch(e.target.value)}
          />
        </label>
        {/* Actions on their own row under the filters, left-aligned. */}
        <div style={{ flexBasis: "100%", display: "flex", flexWrap: "wrap", alignItems: "center", gap: 8 }}>
          <Button onClick={reload}>Reload</Button>
          <Button loading={syncing} onClick={confirmSyncFromParking}>
            Sync from parking
          </Button>
          <Button
            loading={exporting}
            disabled={exportBlocked}
            title={exportBlocked ? "No notice matches the filter." : undefined}
            onClick={exportList}
          >
            Export {shown.length} notice(s) · Excel
          </Button>
        </div>
        {quota && (
          <span className="ops-note" style={{ flexBasis: "100%" }}>
            {quota.remaining} more notice(s) can be sent in the next 24 hours ({quota.sent_last_24h} of {quota.limit}{" "}
            sent).
          </span>
        )}
      </div>

      {loadError && (
        <Alert
          type="error"
          showIcon
          style={{ marginBottom: 16 }}
          message={loadError}
          action={<Button size="small" onClick={reload}>Retry</Button>}
        />
      )}
      {missingCarRate && (
        <Alert
          type="warning"
          showIcon
          style={{ marginBottom: 16 }}
          title="The car rate is not set."
          description="Notices with car lines are held until it is set. Set the car rate under the rate cards, then reload the page to complete them."
        />
      )}
      {outOfSync.size > 0 && (
        <Alert
          type="warning"
          showIcon
          style={{ marginBottom: 16 }}
          message={`${outOfSync.size} approved/sent notice(s) charge something other than current data (parking, card fees, office rent, rates or VAT).`}
          description="Sync from parking raises a proposed correction for each; review and approve it to replace the sent notice."
          action={
            <Button size="small" loading={syncing} onClick={confirmSyncFromParking}>
              Sync from parking
            </Button>
          }
        />
      )}
      {batch && <BatchResult result={batch} onClose={() => setBatch(null)} />}

      <ListCard
        title="Notices"
        toolbar={
          <span className="ops-note">
            {listed.length} of {inCompany.length} shown
          </span>
        }
      >
        <Table<Notice>
          className="cards-table"
          rowKey="id"
          loading={loading}
          dataSource={listed}
          columns={columns}
          pagination={{ pageSize: 50, hideOnSinglePage: true }}
          scroll={{ x: 980 }}
          locale={{
            emptyText:
              inCompany.length > 0
                ? "No notice matches the filter."
                : `No notices for ${monthName(year, monthNumber)} yet.`,
          }}
          rowClassName={(row) => (row.id === selectedId ? "card-row-selected" : "card-row")}
          onRow={(row) => ({
            onClick: () => setSelectedId(row.id),
            onKeyDown: (e) => {
              if (e.key === "Enter" || e.key === " ") setSelectedId(row.id);
            },
            tabIndex: 0,
            "aria-selected": row.id === selectedId,
          })}
        />
      </ListCard>

      {/* Notice detail modal — opens when a row is selected, closes when selectedId is cleared. */}
      <Modal
        open={selected !== null}
        onCancel={() => setSelectedId(null)}
        title={
          selected
            ? `${selected.company_name ?? "Unknown company"} · ${selected.notice_number}`
            : ""
        }
        width={panelEditing ? 1040 : 700}
        footer={[
          <Button key="close" onClick={() => setSelectedId(null)}>
            Close
          </Button>,
          // Show Send only when the notice can actually be sent (draft/approved/failed). A
          // sent notice is re-sent with Resend in the body; a proposed correction needs
          // approving first — so no greyed-out Send button for those.
          ...(canSend
            ? [
                <Button
                  key="send"
                  type="primary"
                  loading={busy}
                  disabled={!selected?.email_to}
                  onClick={() => selected && approveAndSend(selected)}
                >
                  {sendAction}
                </Button>,
              ]
            : []),
        ]}
      >
        {selected && (
          <NoticePanel
            // Remount when the notice changes or after a reload (status, total, paid or
            // manual-adjustment state), so the body always reflects the latest list row.
            key={`${selected.id}:${selected.status}:${selected.total}:${selected.paid_at}:${selected.manually_adjusted}`}
            tenantId={tenantId}
            row={selected}
            onReload={reload}
            onOpenCorrection={openCorrection}
            onEditingChange={setPanelEditing}
            replacedBy={replacedBy?.notice_number ?? null}
          />
        )}
      </Modal>
    </>
  );
}

/** What the last "Approve and send all ready" did, until staff close it. */
function BatchResult({ result, onClose }: { result: SendReadyResult; onClose: () => void }) {
  const notSent = [
    result.failed.length && `${result.failed.length} failed (send them again later)`,
    result.held && `${result.held} held for a missing rate`,
    result.no_email && `${result.no_email} without a notice address`,
    result.awaiting_correction &&
      `${result.awaiting_correction} waiting for a correction to be approved`,
    result.left_over && `${result.left_over} left for the next batch`,
  ].filter(Boolean);
  return (
    <Alert
      type={result.failed.length || result.stopped_reason ? "warning" : "success"}
      showIcon
      closable={{ onClose }}
      style={{ marginBottom: 16 }}
      title={`${result.sent.length} notice(s) sent.`}
      description={
        <>
          {notSent.length > 0 && <div>Not sent: {notSent.join("; ")}.</div>}
          {result.stopped_reason && <div>{result.stopped_reason}</div>}
        </>
      }
    />
  );
}

let nextEditKey = 0;

function toEditLine(line: NoticeLine): EditLine {
  const amount = Math.round(Number(line.amount));
  // 0% is a rate too: `|| 0.1` turned a 0% line into 10%.
  const vatPercent = Math.round(Number(line.vat_rate ?? "0.1") * 100);
  return {
    _key: `l${nextEditKey++}`,
    id: line.id,
    line_type: line.line_type,
    vehicle_type: line.vehicle_type,
    billing_unit: line.billing_unit,
    description: line.description,
    amount,
    vat_percent: vatPercent,
    _origAmount: amount,
    _origVat: vatPercent,
    ...(line.line_type === "allocation" ? vehicleFields(line) : {}),
  };
}

/** The selected notice body: recipients, lines (view or edit), the admin-ops actions
 * (edit, correction, paid/unpaid, resend) and informational notes. Rendered in the modal. */
function NoticePanel({
  tenantId,
  row,
  onReload,
  onOpenCorrection,
  onEditingChange,
  replacedBy = null,
}: {
  tenantId: string;
  row: Notice;
  onReload: () => void;
  onOpenCorrection: (correction: NoticeDetail) => void;
  /** The number of a correction of this notice waiting for approval: no send or resend. */
  replacedBy?: string | null;
  /** The modal widens while lines are edited (the vehicle table needs the room). */
  onEditingChange?: (editing: boolean) => void;
}) {
  const { message } = App.useApp();
  const [detail, setDetail] = useState<NoticeDetail | null>(null);
  const [failed, setFailed] = useState(false);
  const [editing, setEditing] = useState(false);
  const [editLines, setEditLines] = useState<EditLine[]>([]);
  const [saving, setSaving] = useState(false);
  const [acting, setActing] = useState(false);
  const [paidOn, setPaidOn] = useState(todayIso);
  const [showParking, setShowParking] = useState(false);
  const [showCards, setShowCards] = useState(false);
  const [editCards, setEditCards] = useState(false);

  useEffect(() => {
    let live = true;
    tenantRequest<NoticeDetail>(tenantId, `/v1/billing/notices/${row.id}`)
      .then((d) => {
        if (live) setDetail(d);
      })
      .catch(() => {
        if (live) setFailed(true);
      });
    return () => {
      live = false;
    };
  }, [tenantId, row.id]);

  useEffect(() => {
    onEditingChange?.(editing);
  }, [editing, onEditingChange]);

  const held = isHeld(row);
  // A manual correction is a 'proposed' notice (B1), editable before accounting approves it.
  const canEdit =
    row.status === "draft" || row.status === "approved" || row.status === "proposed" || row.status === "failed";
  // Saving edits on an approved (or failed) notice sends it back for approval.
  const editResetsApproval = row.status === "approved" || row.status === "failed";
  const canCorrect = row.status === "sent";
  const canApproveCorrection = row.status === "proposed" && !!row.corrects_notice_id;
  const liveLines = editLines.filter((l) => !l._delete);
  const editTotal = liveLines.reduce((sum, l) => sum + num(l.amount) + lineVat(l), 0);

  function enterEdit() {
    if (!detail) return;
    setEditLines(detail.lines.map(toEditLine));
    setEditing(true);
  }

  function patchLine(key: string, patch: Partial<EditLine>) {
    setEditLines((prev) => prev.map((l) => (l._key === key ? { ...l, ...patch } : l)));
  }

  /** Change several lines at once (the vehicle table's bulk actions). A removed vehicle keeps
   * its amount and VAT unless it is restored first. */
  function patchLines(keys: string[], patch: Partial<EditLine>) {
    const wanted = new Set(keys);
    setEditLines((prev) =>
      prev.map((l) => (wanted.has(l._key) && ("_delete" in patch || !l._delete) ? { ...l, ...patch } : l)),
    );
  }

  function setAmount(line: EditLine, value: number | null) {
    // VAT is a percent, independent of the amount; the VAT đồng is recomputed for display.
    patchLine(line._key, { amount: num(value) });
  }

  function addLine() {
    setEditLines((prev) => [
      ...prev,
      {
        _key: `l${nextEditKey++}`,
        line_type: "other",
        vehicle_type: null,
        billing_unit: null,
        description: "",
        amount: 0,
        vat_percent: 10,
      },
    ]);
  }

  function renderLine(line: EditLine, nested: boolean) {
    return (
                line._delete ? (
                  <tr key={line._key} style={{ opacity: 0.5 }}>
                    <td colSpan={4} style={nested ? { paddingLeft: 32 } : undefined}>
                      <s>{lineLabel(line) || "New line"}</s> — will be removed
                    </td>
                    <td>
                      <Button size="small" type="link" onClick={() => patchLine(line._key, { _delete: false })}>
                        Undo
                      </Button>
                    </td>
                  </tr>
                ) : (
                  <tr key={line._key}>
                    <td style={nested ? { paddingLeft: 32 } : undefined}>
                      {!line.id && (
                        <Space size={4} wrap style={{ marginBottom: 4 }}>
                          <Select
                            aria-label="Line type"
                            size="small"
                            value={line.line_type}
                            style={{ width: 150 }}
                            options={LINE_TYPE_OPTIONS}
                            onChange={(value: EditLine["line_type"]) =>
                              patchLine(line._key, {
                                line_type: value,
                                vehicle_type: value === "allocation" ? (line.vehicle_type ?? "scooter") : null,
                                billing_unit: value === "allocation" ? (line.billing_unit ?? "full_month") : null,
                              })
                            }
                          />
                          {line.line_type === "allocation" && (
                            <>
                              <Select
                                aria-label="Vehicle type"
                                size="small"
                                value={line.vehicle_type ?? "scooter"}
                                style={{ width: 100 }}
                                options={[
                                  { value: "scooter", label: "Scooter" },
                                  { value: "car", label: "Car" },
                                ]}
                                onChange={(value: "car" | "scooter") => patchLine(line._key, { vehicle_type: value })}
                              />
                              <Select
                                aria-label="Billing unit"
                                size="small"
                                value={line.billing_unit ?? "full_month"}
                                style={{ width: 120 }}
                                options={[
                                  { value: "full_month", label: "Full month" },
                                  { value: "half_month", label: "Half month" },
                                ]}
                                onChange={(value: "full_month" | "half_month") =>
                                  patchLine(line._key, { billing_unit: value })
                                }
                              />
                            </>
                          )}
                        </Space>
                      )}
                      {line.id && line.line_type === "allocation" ? (
                        lineLabel(line)
                      ) : (
                        <Input
                          aria-label="Line description"
                          size="small"
                          placeholder={
                            line.line_type === "allocation"
                              ? "Plate and owner, e.g. 59-B1 234.56 (Đặng Hoàng Giang)"
                              : "What it charges, English / Vietnamese"
                          }
                          value={line.description ?? ""}
                          onChange={(e) => patchLine(line._key, { description: e.target.value })}
                          style={{ minWidth: 220 }}
                        />
                      )}
                    </td>
                    <td>
                      <InputNumber<number>
                        aria-label="Amount"
                        size="small"
                        value={line.amount}
                        step={1000}
                        precision={0}
                        style={{ width: 130 }}
                        formatter={(v) => (v == null ? "" : Math.round(Number(v)).toLocaleString("en-US"))}
                        parser={(v) => Math.round(Number((v ?? "").replace(/,/g, "")) || 0)}
                        onChange={(v) => setAmount(line, v)}
                      />
                    </td>
                    <td>
                      <InputNumber<number>
                        aria-label="VAT percent"
                        size="small"
                        value={line.vat_percent}
                        min={0}
                        max={99}
                        step={1}
                        precision={0}
                        style={{ width: 90 }}
                        addonAfter="%"
                        onChange={(v) => patchLine(line._key, { vat_percent: num(v) })}
                      />
                    </td>
                    <td>{formatVnd(num(line.amount) + lineVat(line))}</td>
                    <td>
                      <Button size="small" type="link" danger onClick={() => patchLine(line._key, { _delete: true })}>
                        Delete
                      </Button>
                    </td>
                  </tr>
                )
    );
  }

  async function saveEdit() {
    setSaving(true);
    try {
      const lines = editLines
        // Drop brand-new lines that were added then deleted; they never reached the server.
        .filter((l) => !(l._delete && !l.id))
        .map((l) => ({
          ...(l.id ? { id: l.id } : {}),
          line_type: l.line_type,
          ...(l.vehicle_type ? { vehicle_type: l.vehicle_type } : {}),
          ...(l.billing_unit ? { billing_unit: l.billing_unit } : {}),
          description: l.description,
          amount: num(l.amount),
          vat_percent: num(l.vat_percent),
          ...(l._delete ? { delete: true } : {}),
        }));
      const updated = await tenantRequest<NoticeDetail>(tenantId, `/v1/billing/notices/${row.id}/lines`, "PUT", {
        lines,
      });
      setDetail(updated);
      message.success("Notice updated.");
      setEditing(false);
      onReload();
    } catch (e) {
      message.error(errorMessage(e, "Could not save the notice lines."));
    } finally {
      setSaving(false);
    }
  }

  async function createCorrection() {
    setActing(true);
    try {
      const correction = await tenantRequest<NoticeDetail>(
        tenantId,
        `/v1/billing/notices/${row.id}/correction`,
        "POST",
      );
      message.success("Correction draft created.");
      onOpenCorrection(correction);
    } catch (e) {
      message.error(errorMessage(e, "Could not create a correction."));
    } finally {
      setActing(false);
    }
  }

  async function approveCorrection() {
    setActing(true);
    try {
      await tenantRequest(tenantId, `/v1/billing/corrections/${row.id}/approve`, "POST");
      message.success("Correction approved. You can send it now.");
      onReload();
    } catch (e) {
      message.error(errorMessage(e, "Could not approve the correction (accounting only)."));
    } finally {
      setActing(false);
    }
  }

  async function markPaid() {
    setActing(true);
    try {
      await tenantRequest<Notice>(tenantId, `/v1/billing/notices/${row.id}/paid`, "POST", { paid_on: paidOn });
      message.success("Marked as paid.");
      onReload();
    } catch (e) {
      message.error(errorMessage(e, "Could not mark the notice paid."));
    } finally {
      setActing(false);
    }
  }

  async function markUnpaid() {
    setActing(true);
    try {
      await tenantRequest<Notice>(tenantId, `/v1/billing/notices/${row.id}/unpaid`, "POST");
      message.success("Marked as unpaid.");
      onReload();
    } catch (e) {
      message.error(errorMessage(e, "Could not mark the notice unpaid."));
    } finally {
      setActing(false);
    }
  }

  return (
    <>
      <p className="ops-note">
        To {row.email_to ?? "no notice address"} · {monthName(row.period_year, row.period_month)}
      </p>
      <Space size={6} wrap>
        <Chip tone={chip(row).tone}>{chip(row).label}</Chip>
        {row.manually_adjusted && (
          <Chip tone="info" title="A staff member edited this notice's amounts by hand.">
            Manually adjusted
          </Chip>
        )}
      </Space>

      {replacedBy && (
        <Alert
          type="warning"
          showIcon
          className="sr-mt"
          title={`${replacedBy} already corrects this notice, so this notice can no longer be sent.`}
          description={`Check and approve ${replacedBy}; it replaces this notice and is the one to send.`}
        />
      )}
      {!row.email_to && (
        <Alert
          type="error"
          showIcon
          className="sr-mt"
          title="The company has no notice address."
          description="Add one under Customer companies; the notice cannot be sent without it."
        />
      )}
      {held && (
        <Alert
          type="error"
          showIcon
          className="sr-mt"
          title={`Held: there is no rate for ${row.missing_rates.map(rateLabel).join("; ")}.`}
          description="Those lines are not on the notice yet, so it cannot be approved. Set the rate, then reload the page."
        />
      )}
      {row.status === "failed" && (
        <Alert
          type="error"
          showIcon
          className="sr-mt"
          title="The email was not sent."
          description={`${row.failed_reason ?? ""} Use Send again; the customer never gets it twice.`}
        />
      )}
      {row.status === "superseded" && row.replaced_by_notice_number && (
        <Alert
          type={row.replacement_sent ? "info" : "warning"}
          showIcon
          className="sr-mt"
          title={
            row.replacement_sent
              ? `Replaced by ${row.replaced_by_notice_number}.`
              : `Replaced by ${row.replaced_by_notice_number} (not sent yet).`
          }
          description={
            row.replacement_sent ? undefined : "The customer still holds this notice until the correction is sent."
          }
        />
      )}
      {row.replaces_notice_number && (
        <Alert
          type="info"
          showIcon
          className="sr-mt"
          title={`Corrects ${row.replaces_notice_number}: ${formatVnd(row.replaces_total ?? 0)} → ${formatVnd(
            row.total,
          )} (difference ${formatVnd(Number(row.total) - Number(row.replaces_total ?? 0))}).`}
          description={
            row.replaces_paid_at
              ? `The customer paid ${row.replaces_notice_number} on ${formatDate(row.replaces_paid_at)}: settle only the difference.`
              : `${row.replaces_notice_number} is not marked paid.`
          }
        />
      )}

      {failed ? (
        <Alert type="error" showIcon className="sr-mt" title="Could not load the lines of this notice." />
      ) : !detail ? (
        <Spin size="small" />
      ) : editing ? (
        // Edit mode: every other fee first, one by one; parking last, folded to its total
        // until staff open the vehicle table (search, pages, bulk changes); then the total.
        <>
        {editLines.some((l) => !isVehicleLine(l) && !isCardLine(l)) && (
        <div className="ap-table-wrap sr-mt">
          <table className="ap-table" style={{ minWidth: 0 }}>
            <thead>
              <tr>
                <th>Fees</th>
                <th>Amount</th>
                <th>VAT %</th>
                <th>Total</th>
                <th aria-label="Remove" />
              </tr>
            </thead>
            <tbody>
              {editLines.filter((l) => !isVehicleLine(l) && !isCardLine(l)).map((l) => renderLine(l, false))}
            </tbody>
          </table>
        </div>
        )}
        {editLines.some(isCardLine) && (
          <section className="sr-mt" aria-label="Card fee lines">
            <FoldHeader
              title={`Card replacement · ${editLines.filter((l) => isCardLine(l) && !l._delete).length} card(s)`}
              note={cardSummary(editLines.filter((l) => isCardLine(l) && !l._delete).map((l) => l.description))}
              total={editLines
                .filter((l) => isCardLine(l) && !l._delete)
                .reduce((sum, l) => sum + num(l.amount) + lineVat(l), 0)}
              open={editCards}
              onToggle={() => setEditCards(!editCards)}
              openLabel="Show and edit cards"
              closeLabel="Hide cards"
            />
            {editCards && (
              <div className="ap-table-wrap">
                <table className="ap-table" style={{ minWidth: 0 }}>
                  <tbody>{editLines.filter(isCardLine).map((l) => renderLine(l, false))}</tbody>
                </table>
              </div>
            )}
          </section>
        )}
        <VehicleEditor lines={editLines} onPatch={patchLines} />
        <div className="sr-mt" style={{ display: "flex", justifyContent: "space-between", padding: "0 12px" }}>
          <strong>Total with VAT</strong>
          <strong>{formatVnd(editTotal)}</strong>
        </div>
        </>
      ) : (
        // View mode: every other fee first, then parking as one row (vehicles and total) that
        // opens to its groups. Columns: Line | Qty | Amount (pre-VAT) | VAT % | Total.
        <div className="ap-table-wrap sr-mt">
          <table className="ap-table" style={{ minWidth: 0 }}>
            <thead>
              <tr>
                <th>Line</th>
                <th>Qty</th>
                <th>Amount</th>
                <th>VAT</th>
                <th>Total</th>
              </tr>
            </thead>
            <tbody>
              {(() => {
                const { fees, cards, parking } = groupLines(detail.lines);
                const row = (group: GroupedLine, nested = false) => (
                  <tr key={group.key}>
                    <td style={nested ? { paddingLeft: 28 } : undefined}>{group.label}</td>
                    <td>{group.qty}</td>
                    <td>{formatVnd(group.amount)}</td>
                    <td>{Math.round(Number(group.vat_rate) * 100)}%</td>
                    <td>{formatVnd(group.total)}</td>
                  </tr>
                );
                // One row for a set of lines (card fees, parking): count, amounts and total;
                // it opens to the lines.
                const fold = (key: string, label: string, items: GroupedLine[], open: boolean, toggle: () => void) => {
                  if (items.length === 0) return [];
                  const rates = [...new Set(items.map((g) => Math.round(Number(g.vat_rate) * 100)))];
                  return [
                    <tr key={key}>
                      <td>
                        <Button size="small" type="text" aria-expanded={open} aria-label={`Show ${label}`} onClick={toggle}>
                          {open ? "▾" : "▸"}
                        </Button>{" "}
                        <strong>{label}</strong>
                      </td>
                      <td>{items.reduce((n, g) => n + g.qty, 0)}</td>
                      <td>{formatVnd(items.reduce((n, g) => n + g.amount, 0))}</td>
                      <td>{rates.length === 1 ? `${rates[0]}%` : "—"}</td>
                      <td>
                        <strong>{formatVnd(items.reduce((n, g) => n + g.total, 0))}</strong>
                      </td>
                    </tr>,
                    ...(open ? items.map((g) => row(g, true)) : []),
                  ];
                };
                return [
                  ...fees.map((g) => row(g)),
                  ...fold("cards", "Card replacement", cards, showCards, () => setShowCards(!showCards)),
                  ...fold("parking", "Parking", parking, showParking, () => setShowParking(!showParking)),
                ];
              })()}
              <tr>
                <td>
                  <strong>Total with VAT</strong>
                </td>
                <td />
                <td />
                <td />
                <td>
                  <strong>{formatVnd(row.total)}</strong>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      )}

      {/* Admin-ops actions. Edit is for a draft/approved notice; a correction for a sent one. */}
      {detail && !failed && (
        <div className="sr-mt">
          {editing ? (
            <Space wrap>
              <Button type="primary" loading={saving} onClick={saveEdit}>
                Save
              </Button>
              <Button disabled={saving} onClick={() => setEditing(false)}>
                Cancel
              </Button>
              <Button disabled={saving} onClick={addLine}>
                Add a line
              </Button>
              {editResetsApproval && (
                <span className="ops-note">Saving sends this notice back for approval.</span>
              )}
            </Space>
          ) : (
            <Space wrap>
              {canEdit && <Button onClick={enterEdit}>Edit lines</Button>}
              <Button onClick={() => openPdf(tenantId, row.id, "invoice")}>Invoice PDF</Button>
              <Button onClick={() => openPdf(tenantId, row.id, "vehicle-list")}>Vehicle list PDF</Button>
              {canCorrect && (
                <Button loading={acting} onClick={createCorrection}>
                  Create correction
                </Button>
              )}
              {canApproveCorrection && (
                <Button type="primary" loading={acting} onClick={approveCorrection}>
                  Approve correction
                </Button>
              )}
            </Space>
          )}
        </div>
      )}

      {/* Payment status (C1): mark paid with a date, or unmark a paid notice. */}
      {(row.status === "sent" || row.paid_at) && !editing && (
        <div className="sr-mt">
          {row.paid_at ? (
            <Space wrap>
              <span className="ops-note">Paid {formatDate(row.paid_at)}.</span>
              <Button size="small" loading={acting} onClick={markUnpaid}>
                Mark as unpaid
              </Button>
            </Space>
          ) : (
            <Space wrap>
              <Input
                aria-label="Paid on"
                type="date"
                style={{ width: 170 }}
                value={paidOn}
                max={todayIso()}
                onChange={(e) => e.target.value && setPaidOn(e.target.value)}
              />
              <Button size="small" loading={acting} onClick={markPaid}>
                Mark as paid
              </Button>
            </Space>
          )}
        </div>
      )}

      {/* Resend or send to another address, with the send history (sent notices only). */}
      {row.status === "sent" && !editing && !replacedBy && (
        <ResendControl tenantId={tenantId} notice={row} onReload={onReload} />
      )}

      <p className="ops-note sr-mt">
        {/* DC-78: office lines go by day. */}
        {detail?.lines.some((l) => l.line_type === "office_rent" || l.line_type === "office_service") &&
          "Office rent and service charge: a part month is charged by day. "}
        Snapshot saved{" "}
        {new Date(row.created_at).toLocaleString("en-GB", { timeZone: "Asia/Ho_Chi_Minh" })}.
      </p>
      {row.corrects_notice_id && (
        <p className="ops-note">This notice corrects an earlier one (US-14).</p>
      )}
      <p className="ops-note sr-mt">
        A customer disputing this notice? Open their fee dispute request in{" "}
        <Link href="/requests">Service requests</Link> and use Open fee check.
      </p>
    </>
  );
}

const LINE_TYPE_OPTIONS = [
  { value: "other", label: "Other charge" },
  { value: "allocation", label: "Parking" },
  { value: "card_fee", label: "Card fee" },
  { value: "office_rent", label: "Office rent" },
  { value: "office_service", label: "Service charge" },
];

/** Open a notice's invoice or vehicle list PDF (as emailed, from the stored notice). */
async function openPdf(tenantId: string, noticeId: string, kind: "invoice" | "vehicle-list") {
  const tab = window.open("", "_blank");
  const res = await fetch(`/api/v1/billing/notices/${noticeId}/${kind}.pdf`, {
    headers: { "X-Tenant-Id": tenantId },
  });
  if (!res.ok) {
    tab?.close();
    return;
  }
  const url = URL.createObjectURL(await res.blob());
  if (tab) tab.location.href = url;
  else window.location.href = url;
}

/** Today in the building's time zone as "YYYY-MM-DD", for the paid-on date default. */
function todayIso() {
  return new Date().toLocaleDateString("en-CA", { timeZone: "Asia/Ho_Chi_Minh" });
}

/** Resend a sent notice (optionally to other, comma-separated, addresses) and show the send
 * history. The server limits resends; when it refuses, its reason is shown to staff. */
function ResendControl({
  tenantId,
  notice,
  onReload,
}: {
  tenantId: string;
  notice: Notice;
  onReload: () => void;
}) {
  const { message } = App.useApp();
  const [to, setTo] = useState("");
  const [sending, setSending] = useState(false);
  const [sends, setSends] = useState<NoticeSend[] | null>(null);

  const loadSends = useCallback(() => {
    tenantRequest<NoticeSend[]>(tenantId, `/v1/billing/notices/${notice.id}/sends`)
      .then(setSends)
      .catch(() => setSends([]));
  }, [tenantId, notice.id]);

  useEffect(() => {
    loadSends();
  }, [loadSends]);

  async function resend() {
    const addresses = to
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean);
    setSending(true);
    try {
      await tenantRequest(
        tenantId,
        `/v1/billing/notices/${notice.id}/resend`,
        "POST",
        addresses.length > 0 ? { to: addresses } : {},
      );
      message.success(addresses.length > 0 ? "Sent to the address given." : "Notice resent.");
      setTo("");
      loadSends();
      onReload();
    } catch (e) {
      message.error(errorMessage(e, "Could not resend the notice."));
    } finally {
      setSending(false);
    }
  }

  return (
    <div className="sr-mt">
      <Space.Compact style={{ width: "100%", maxWidth: 460 }}>
        <Input
          aria-label="Resend to"
          placeholder={`Resend to (blank = ${notice.email_to ?? "the notice address"})`}
          value={to}
          onChange={(e) => setTo(e.target.value)}
          onPressEnter={() => !sending && resend()}
        />
        <Button loading={sending} onClick={resend}>
          Resend
        </Button>
      </Space.Compact>
      {sends && sends.length > 0 && (
        <ul className="ops-note" style={{ margin: "8px 0 0", paddingLeft: 18 }}>
          {sends.map((s, i) => (
            <li key={`${s.sent_at}-${i}`}>
              {s.kind} · {Array.isArray(s.to) ? s.to.join(", ") : s.to} ·{" "}
              {new Date(s.sent_at).toLocaleString("en-GB", { timeZone: "Asia/Ho_Chi_Minh" })} · {s.status}
              {s.actor ? ` · ${s.actor}` : ""}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
