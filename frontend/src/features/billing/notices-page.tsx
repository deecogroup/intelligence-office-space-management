"use client";

import { Alert, App, Button, Input, InputNumber, Modal, Select, Space, Spin, Table, Typography } from "antd";
import type { TableColumnsType } from "antd";
import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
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

function chip(n: Notice) {
  return isHeld(n) ? { label: "Held: rate missing", tone: "danger" as Tone } : STATUS[n.status];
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

/** Group parking lines by (vehicle type, unit, price, VAT rate), like the PDF invoice, so a
 * group's quantity x price is its amount; a hand-set parking line, card fees, office lines
 * (DC-78) and other charges follow one by one. */
function groupLines(lines: NoticeLine[]): GroupedLine[] {
  const map = new Map<string, GroupedLine & { order: number }>();
  const office: GroupedLine[] = [];
  for (const line of lines) {
    if (line.line_type !== "allocation" || line.details?.manual) {
      office.push({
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
  return [...groups, ...office];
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
function buildColumns(outOfSync: Set<string>, handEdited: Set<string>): TableColumnsType<Notice> {
  return [
    { title: "Notice", dataIndex: "notice_number", width: 170 },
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
  const [year, monthNumber] = month.split("-").map(Number);
  const columns = useMemo(() => buildColumns(outOfSync, handEdited), [outOfSync, handEdited]);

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

  const confirmSyncFromParking = () => {
    modal.confirm({
      title: "Sync this month from parking?",
      content:
        "Drafts are rebuilt from current parking data. Any sent or approved notice that no longer matches gets a proposed correction for you to review — sent notices are never changed directly.",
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

  const exportList = async () => {
    setExporting(true);
    try {
      const query = new URLSearchParams({ year: String(year), month: String(monthNumber) });
      const res = await fetch(`/api/v1/billing/notices/export?${query}`, {
        headers: { "X-Tenant-Id": tenantId },
      });
      if (!res.ok) throw new Error("Export failed");
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `danh_sach_dang_ky_dau_xe_thang_${String(monthNumber).padStart(2, "0")}_${year}.xlsx`;
      a.click();
      URL.revokeObjectURL(url);
    } catch {
      message.error("Could not export the parking list.");
    } finally {
      setExporting(false);
    }
  };

  // Sending all ready notices covers every company, so it counts them all.
  const readyRows = rows.filter(isReady);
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
  const shown = company ? rows.filter((n) => n.company_id === company.id) : rows;
  const count = (test: (n: Notice) => boolean) => shown.filter(test).length;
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
  const canSend = selected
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
        <Button onClick={reload}>Reload</Button>
        <Button loading={syncing} onClick={confirmSyncFromParking}>Sync from parking</Button>
        <Button loading={exporting} onClick={exportList}>Export</Button>
        {quota && (
          <span className="ops-note">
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

      <ListCard title="Notices" toolbar={<span className="ops-note">{shown.length} shown</span>}>
        <Table<Notice>
          className="cards-table"
          rowKey="id"
          loading={loading}
          dataSource={shown}
          columns={columns}
          pagination={{ pageSize: 50, hideOnSinglePage: true }}
          scroll={{ x: 980 }}
          locale={{ emptyText: `No notices for ${monthName(year, monthNumber)} yet.` }}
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
        width={700}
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

/** One editable line while the notice is being adjusted by hand. `_key` keys the React row;
 * `_vatTouched` stops the auto VAT from overwriting a value staff typed; `_delete` marks an
 * existing line for removal (brand-new lines are just dropped). */
type EditLine = {
  _key: string;
  id?: string;
  /** Office rent and service lines (DC-78) pass through the editor with their type kept. */
  line_type: NoticeLine["line_type"];
  vehicle_type: "car" | "scooter" | null;
  billing_unit: "full_month" | "half_month" | null;
  description: string | null;
  amount: number;
  /** VAT rate as a whole percent, e.g. 10. */
  vat_percent: number;
  _delete?: boolean;
  /** Parking lines already on the notice are edited in groups (vehicle type, unit, price and
   * VAT as loaded), so a company with 100 vehicles is a few rows, not 100. */
  _group?: string;
};

let nextEditKey = 0;

function toEditLine(line: NoticeLine): EditLine {
  const amount = Math.round(Number(line.amount));
  const vatPercent = Math.round(Number(line.vat_rate ?? "0.1") * 100);
  return {
    _group: line.line_type === "allocation" ? `${getGroupKey(line)}:${amount}:${vatPercent}` : undefined,
    _key: `l${nextEditKey++}`,
    id: line.id,
    line_type: line.line_type,
    vehicle_type: line.vehicle_type,
    billing_unit: line.billing_unit,
    description: line.description,
    amount: Math.round(Number(line.amount)),
    // 0% is a rate too: `|| 0.1` turned a 0% line into 10%.
    vat_percent: Math.round(Number(line.vat_rate ?? "0.1") * 100),
  };
}

/** VND for an input value that may be null while the field is being cleared. */
const num = (v: number | null): number => (v === null || Number.isNaN(v) ? 0 : Math.round(v));

type EditGroup = { key: string; label: string; lines: EditLine[] };
type EditItem = { kind: "group"; group: EditGroup } | { kind: "line"; line: EditLine };

/** The edit table's rows: parking groups first (as on the invoice), then every other line
 * one by one. A group of one vehicle is shown as its line. */
function groupEditLines(lines: EditLine[]): EditItem[] {
  const groups = new Map<string, EditGroup & { order: number; price: number }>();
  const rest: EditItem[] = [];
  for (const line of lines) {
    if (!line._group) {
      rest.push({ kind: "line", line });
      continue;
    }
    const existing = groups.get(line._group);
    if (existing) {
      existing.lines.push(line);
      continue;
    }
    const [groupKey, price] = line._group.split(":");
    groups.set(line._group, {
      key: line._group,
      label: GROUP_LABELS[groupKey as GroupKey],
      lines: [line],
      order: GROUP_ORDER.indexOf(groupKey as GroupKey),
      price: Number(price),
    });
  }
  const sorted = [...groups.values()].sort((a, b) => a.order - b.order || b.price - a.price);
  return [
    ...sorted.map((g): EditItem => (g.lines.length > 1 ? { kind: "group", group: g } : { kind: "line", line: g.lines[0] })),
    ...rest,
  ];
}

/** The one value all lines share, or null when they differ ("Mixed"). */
function shared(values: number[]): number | null {
  return values.length > 0 && values.every((v) => v === values[0]) ? values[0] : null;
}

/** The selected notice body: recipients, lines (view or edit), the admin-ops actions
 * (edit, correction, paid/unpaid, resend) and informational notes. Rendered in the modal. */
function NoticePanel({
  tenantId,
  row,
  onReload,
  onOpenCorrection,
}: {
  tenantId: string;
  row: Notice;
  onReload: () => void;
  onOpenCorrection: (correction: NoticeDetail) => void;
}) {
  const { message } = App.useApp();
  const [detail, setDetail] = useState<NoticeDetail | null>(null);
  const [failed, setFailed] = useState(false);
  const [editing, setEditing] = useState(false);
  const [editLines, setEditLines] = useState<EditLine[]>([]);
  const [saving, setSaving] = useState(false);
  const [acting, setActing] = useState(false);
  const [paidOn, setPaidOn] = useState(todayIso);
  const [openGroups, setOpenGroups] = useState<Set<string>>(new Set());
  const [groupSearch, setGroupSearch] = useState<Record<string, string>>({});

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

  const held = isHeld(row);
  // A manual correction is a 'proposed' notice (B1), editable before accounting approves it.
  const canEdit =
    row.status === "draft" || row.status === "approved" || row.status === "proposed" || row.status === "failed";
  // Saving edits on an approved (or failed) notice sends it back for approval.
  const editResetsApproval = row.status === "approved" || row.status === "failed";
  const canCorrect = row.status === "sent";
  const canApproveCorrection = row.status === "proposed" && !!row.corrects_notice_id;
  const liveLines = editLines.filter((l) => !l._delete);
  const lineVat = (l: EditLine) => Math.round((num(l.amount) * num(l.vat_percent)) / 100);
  const editTotal = liveLines.reduce((sum, l) => sum + num(l.amount) + lineVat(l), 0);

  function enterEdit() {
    if (!detail) return;
    setEditLines(detail.lines.map(toEditLine));
    setOpenGroups(new Set());
    setGroupSearch({});
    setEditing(true);
  }

  function patchLine(key: string, patch: Partial<EditLine>) {
    setEditLines((prev) => prev.map((l) => (l._key === key ? { ...l, ...patch } : l)));
  }

  /** Change every vehicle of a group at once; removed vehicles stay removed. */
  function patchGroup(group: EditGroup, patch: Partial<EditLine>) {
    const keys = new Set(group.lines.map((l) => l._key));
    setEditLines((prev) =>
      prev.map((l) => (keys.has(l._key) && ("_delete" in patch || !l._delete) ? { ...l, ...patch } : l)),
    );
  }

  function toggleGroup(key: string) {
    setOpenGroups((prev) => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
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

  function renderGroup(group: EditGroup) {
    const live = group.lines.filter((l) => !l._delete);
    const removed = group.lines.length - live.length;
    const open = openGroups.has(group.key);
    const query = (groupSearch[group.key] ?? "").trim().toLowerCase();
    const shown = query ? group.lines.filter((l) => (l.description ?? "").toLowerCase().includes(query)) : group.lines;
    const total = live.reduce((sum, l) => sum + num(l.amount) + lineVat(l), 0);
    const price = shared(live.map((l) => num(l.amount)));
    const vat = shared(live.map((l) => num(l.vat_percent)));
    return [
      <tr key={group.key}>
        <td>
          <Button
            size="small"
            type="text"
            aria-expanded={open}
            aria-label={open ? "Hide vehicles" : "Show vehicles"}
            onClick={() => toggleGroup(group.key)}
          >
            {open ? "▾" : "▸"}
          </Button>{" "}
          <strong>{group.label}</strong> × {live.length}
          {removed > 0 && <span className="ops-note"> ({removed} to remove)</span>}
          <div className="ops-note">Price and VAT here apply to every vehicle in the group.</div>
        </td>
        <td>
          <InputNumber<number>
            // Rebuilt when the group turns Mixed, or the input keeps showing the old number.
            key={price === null ? "mixed" : "same"}
            aria-label="Price per vehicle"
            size="small"
            value={price}
            placeholder="Mixed"
            disabled={live.length === 0}
            step={1000}
            precision={0}
            style={{ width: 130 }}
            // The input passes "" while empty; Number("") would show 0 instead of "Mixed".
            formatter={(v) => (v == null || String(v) === "" ? "" : Math.round(Number(v)).toLocaleString("en-US"))}
            parser={(v) => Math.round(Number((v ?? "").replace(/,/g, "")) || 0)}
            onChange={(v) => v !== null && patchGroup(group, { amount: num(v) })}
          />
        </td>
        <td>
          <InputNumber<number>
            key={vat === null ? "mixed" : "same"}
            aria-label="Group VAT percent"
            size="small"
            value={vat}
            placeholder="Mixed"
            disabled={live.length === 0}
            min={0}
            max={99}
            precision={0}
            style={{ width: 90 }}
            addonAfter="%"
            onChange={(v) => v !== null && patchGroup(group, { vat_percent: num(v) })}
          />
        </td>
        <td>{formatVnd(total)}</td>
        <td>
          {live.length > 0 ? (
            <Button size="small" type="link" danger onClick={() => patchGroup(group, { _delete: true })}>
              Delete all
            </Button>
          ) : (
            <Button size="small" type="link" onClick={() => patchGroup(group, { _delete: false })}>
              Undo
            </Button>
          )}
        </td>
      </tr>,
      ...(open && group.lines.length > 8
        ? [
            <tr key={`${group.key}:search`}>
              <td colSpan={5} style={{ paddingLeft: 32 }}>
                <Input.Search
                  aria-label="Find a vehicle by plate or owner"
                  size="small"
                  allowClear
                  placeholder="Find by plate or owner"
                  value={groupSearch[group.key] ?? ""}
                  onChange={(e) => setGroupSearch((prev) => ({ ...prev, [group.key]: e.target.value }))}
                  style={{ maxWidth: 320 }}
                />
                {query && <span className="ops-note"> {shown.length} of {group.lines.length}</span>}
              </td>
            </tr>,
          ]
        : []),
      ...(open ? shown.map((l) => renderLine(l, true)) : []),
    ];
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
        // Edit mode: one row per line so staff can change amounts, add and delete lines.
        // Columns: Line | Amount (pre-VAT) | VAT amount | Total | (remove).
        <div className="ap-table-wrap sr-mt">
          <table className="ap-table" style={{ minWidth: 0 }}>
            <thead>
              <tr>
                <th>Line</th>
                <th>Amount</th>
                <th>VAT %</th>
                <th>Total</th>
                <th aria-label="Remove" />
              </tr>
            </thead>
            <tbody>
              {groupEditLines(editLines).map((item) =>
                item.kind === "line" ? renderLine(item.line, false) : renderGroup(item.group),
              )}
              <tr>
                <td>
                  <strong>Total with VAT</strong>
                </td>
                <td />
                <td />
                <td>
                  <strong>{formatVnd(editTotal)}</strong>
                </td>
                <td />
              </tr>
            </tbody>
          </table>
        </div>
      ) : (
        // View mode. Grouped table: one row per (vehicle_type × billing_unit) and one for all
        // card fees. Columns: Line | Qty | Amount (pre-VAT) | VAT % | Total (VAT-inclusive).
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
              {groupLines(detail.lines).map((group) => (
                <tr key={group.key}>
                  <td>{group.label}</td>
                  <td>{group.qty}</td>
                  <td>{formatVnd(group.amount)}</td>
                  <td>{Math.round(Number(group.vat_rate) * 100)}%</td>
                  <td>{formatVnd(group.total)}</td>
                </tr>
              ))}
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
      {row.status === "sent" && !editing && (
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
