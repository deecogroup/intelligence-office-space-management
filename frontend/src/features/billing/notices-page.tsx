"use client";

import { Alert, App, Button, Input, Modal, Spin, Table, Typography } from "antd";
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
  type NoticeStatus,
  type SendQuota,
  type SendReadyResult,
  formatVnd,
} from "./types";

/* Payment notices (US-20, #61; ui-guide.md "Payment notices" and the "Admin > Payment
 * notices" mock). Admin, Billing group. Staff make the month's notices, check each one, then
 * approve and send it; every amount is calculated by the backend from the rate cards.
 *
 * Workflow on this page:
 * 1. Pick the month. When a month has no notices, they are generated automatically on first
 *    open. "Regenerate" rebuilds drafts from today's data (a fixed allocation or rate, a
 *    rate set for a held notice); approved and sent notices stay as they are.
 * 2. Pick a notice: its lines (full or half month, amount, VAT, total), its recipients and
 *    the snapshot time. A notice with a line that has no rate is held and cannot be approved.
 * 3. "Approve and send" approves the draft and sends it from the parking mailbox; a failed
 *    one is sent again with "Send again" (never twice). "Approve and send all ready" does
 *    every ready notice of the month within the daily limit.
 * Lines are never edited by hand: staff fix the allocation or the rate card and make the
 * notices again, so every amount stays calculated in code (DC-61 decision 13).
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

type GroupKey = "scooter_full" | "scooter_half" | "car_full" | "car_half" | "card_fee";

interface GroupedLine {
  /** A group key, or the line id for an office line (each lease is its own row, DC-78). */
  key: GroupKey | string;
  label: string;
  qty: number;
  /** Sum of line.amount in the group (pre-VAT). */
  amount: number;
  /** First line's vat_rate string, e.g. "0.10". */
  vat_rate: string;
  /** Sum of line.total in the group (VAT-inclusive). */
  total: number;
}

const GROUP_ORDER: GroupKey[] = ["scooter_full", "scooter_half", "car_full", "car_half", "card_fee"];

const GROUP_LABELS: Record<GroupKey, string> = {
  scooter_full: "Scooter, full month",
  scooter_half: "Scooter, half month",
  car_full: "Car, full month",
  car_half: "Car, half month",
  card_fee: "Card fee",
};

function getGroupKey(line: NoticeLine): GroupKey {
  if (line.line_type === "card_fee") return "card_fee";
  const v = line.vehicle_type === "car" ? "car" : "scooter";
  const u = line.billing_unit === "half_month" ? "half" : "full";
  return `${v}_${u}` as GroupKey;
}

/** The English half of an office line's text ("Office rent: Room 3.02 (…) / Tiền thuê …"). */
function englishPart(description: string | null) {
  return (description ?? "Office space").split(" / ")[0];
}

/** Group allocation lines by (vehicle_type, billing_unit) and all card-fee lines together;
 * office rent and service charge lines (DC-78) follow one by one, each lease its own row.
 * Result is ordered: scooter full, scooter half, car full, car half, card fee, office. */
function groupLines(lines: NoticeLine[]): GroupedLine[] {
  const map = new Map<GroupKey, GroupedLine>();
  const office: GroupedLine[] = [];
  for (const line of lines) {
    if (line.line_type === "office_rent" || line.line_type === "office_service") {
      office.push({
        key: line.id,
        label: englishPart(line.description),
        qty: 1,
        amount: Number(line.amount),
        vat_rate: line.vat_rate,
        total: Number(line.total),
      });
      continue;
    }
    const key = getGroupKey(line);
    const existing = map.get(key);
    if (existing) {
      existing.qty += 1;
      existing.amount += Number(line.amount);
      existing.total += Number(line.total);
    } else {
      map.set(key, {
        key,
        label: GROUP_LABELS[key],
        qty: 1,
        amount: Number(line.amount),
        vat_rate: line.vat_rate,
        total: Number(line.total),
      });
    }
  }
  return [...GROUP_ORDER.filter((k) => map.has(k)).map((k) => map.get(k)!), ...office];
}

const COLUMNS: TableColumnsType<Notice> = [
  { title: "Notice", dataIndex: "notice_number", width: 170 },
  {
    title: "Company",
    dataIndex: "company_name",
    render: (name: string | null) => <strong style={{ fontWeight: 600 }}>{name ?? "Unknown company"}</strong>,
  },
  {
    title: "Total with VAT",
    dataIndex: "total",
    width: 150,
    align: "right",
    render: (total: string) => formatVnd(total),
  },
  {
    title: "Status",
    width: 220,
    render: (_: unknown, n: Notice) => <Chip tone={chip(n).tone}>{chip(n).label}</Chip>,
  },
];

/** "2026-11" for the month containing today, in the building's time zone. */
function thisMonth() {
  return new Date().toLocaleDateString("en-CA", { timeZone: "Asia/Ho_Chi_Minh" }).slice(0, 7);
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
  const [noticesResult, ratesResult, quotaResult] = await Promise.allSettled([
    tenantRequest<Notice[]>(tenantId, `/v1/billing/notices?${query}`),
    tenantRequest<RateCard[]>(tenantId, "/v1/billing/rate-cards"),
    tenantRequest<SendQuota>(tenantId, "/v1/billing/notices/send-quota"),
  ]);
  const notices = noticesResult.status === "fulfilled" ? noticesResult.value : null;
  const rates = ratesResult.status === "fulfilled" ? ratesResult.value : null;
  const quota = quotaResult.status === "fulfilled" ? quotaResult.value : null;
  const rows = notices ? [...notices].sort((a, b) => (a.company_name ?? "").localeCompare(b.company_name ?? "")) : null;
  const errors: string[] = [];
  if (!notices) errors.push("notices");
  if (!rates) errors.push("rate cards");
  if (!quota) errors.push("send quota");
  return { rows, rates, quota, errors };
}

export function PaymentNoticesPage() {
  const { message, modal } = App.useApp();
  // BeBee's sample tenant until sign-in gives the tenant (the tenant box left in #64).
  const [tenantId] = useDevTenant();
  const { company } = useOpsCompany();
  const [month, setMonth] = useState(thisMonth);
  const [rows, setRows] = useState<Notice[]>([]);
  const [rates, setRates] = useState<RateCard[] | null>(null);
  const [quota, setQuota] = useState<SendQuota | null>(null);
  const [batch, setBatch] = useState<SendReadyResult | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [exporting, setExporting] = useState(false);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [year, monthNumber] = month.split("-").map(Number);

  const fetchData = useCallback(
    () =>
      fetchNotices(tenantId, year, monthNumber)
        .then((data) => {
          setRows(data.rows ?? []);
          setRates(data.rates);
          setQuota(data.quota);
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

  // Auto-generate once when a month has no notices (option A).
  // The Set guard prevents an infinite loop when generating produces zero notices:
  // once a month is marked, re-renders or reloads with an empty list do not retrigger.
  const autoAttempted = useRef<Set<string>>(new Set());

  useEffect(() => {
    if (loading || loadError !== null || rows.length > 0 || busy) return;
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
  }, [loading, loadError, rows, busy, month, tenantId, year, monthNumber, message, fetchData]);

  const generate = () =>
    modal.confirm({
      title: `Regenerate the notices for ${monthName(year, monthNumber)}?`,
      content:
        "Draft notices are rebuilt from today's allocations and rates, so a fix to an allocation or a rate card shows here. Approved and sent notices stay as they are.",
      okText: "Regenerate",
      onOk: () => {
        setBusy(true);
        return tenantRequest<Notice[]>(tenantId, "/v1/billing/notices/generate", "POST", {
          period_year: year,
          period_month: monthNumber,
        })
          .then((made) => {
            message.success(made.length ? `${made.length} notice(s) made or changed.` : "Nothing changed: every company already has its notice.");
            reload();
          })
          .catch((e) => message.error(errorMessage(e, "Could not regenerate the notices.")))
          .finally(() => setBusy(false));
      },
    });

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
  const sendAllReady = () =>
    modal.confirm({
      title: `Approve and send ${readyRows.length} notice(s) for ${monthName(year, monthNumber)}?`,
      content: `Every draft that is not held is approved in your name and sent, with the approved and failed ones. ${
        quota ? `Up to ${quota.remaining} can go out today; the rest wait for the next batch.` : ""
      } Sent emails cannot be taken back.`,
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
        addLabel="Regenerate"
        onAdd={generate}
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
          description="Notices with car lines are held until it is set. Set the car rate under the rate cards, then use Regenerate to complete them."
        />
      )}
      {batch && <BatchResult result={batch} onClose={() => setBatch(null)} />}

      <ListCard title="Notices" toolbar={<span className="ops-note">{shown.length} shown</span>}>
        <Table<Notice>
          className="cards-table"
          rowKey="id"
          loading={loading}
          dataSource={shown}
          columns={COLUMNS}
          pagination={{ pageSize: 50, hideOnSinglePage: true }}
          scroll={{ x: 680 }}
          locale={{ emptyText: `No notices for ${monthName(year, monthNumber)} yet. Use Regenerate to rebuild.` }}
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
          <Button
            key="send"
            type="primary"
            loading={busy}
            disabled={!canSend || !(selected?.email_to)}
            onClick={() => selected && approveAndSend(selected)}
          >
            {sendAction}
          </Button>,
        ]}
      >
        {selected && (
          <NoticePanel
            // Remount when the notice changes or after a reload (status or total changes).
            key={`${selected.id}:${selected.status}:${selected.total}`}
            tenantId={tenantId}
            row={selected}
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

/** The selected notice body: recipients, grouped lines, and informational notes.
 * Rendered inside the detail Modal; the action button lives in the modal footer. */
function NoticePanel({
  tenantId,
  row,
}: {
  tenantId: string;
  row: Notice;
}) {
  const [detail, setDetail] = useState<NoticeDetail | null>(null);
  const [failed, setFailed] = useState(false);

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

  return (
    <>
      <p className="ops-note">
        To {row.email_to ?? "no notice address"} · {monthName(row.period_year, row.period_month)}
      </p>
      <Chip tone={chip(row).tone}>{chip(row).label}</Chip>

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
          description="Those lines are not on the notice yet, so it cannot be approved. Set the rate, then use Regenerate."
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
        <Alert type="info" showIcon className="sr-mt" title={`Replaced by ${row.replaced_by_notice_number}.`} />
      )}

      {failed ? (
        <Alert type="error" showIcon className="sr-mt" title="Could not load the lines of this notice." />
      ) : !detail ? (
        <Spin size="small" />
      ) : (
        // Grouped table: one row per (vehicle_type × billing_unit) and one for all card fees.
        // Columns: Line | Qty | Amount (pre-VAT) | VAT % | Total (VAT-inclusive).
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
      <p className="ops-note sr-mt">
        {/* Each rule only where the notice has such lines (DC-78: office lines go by day). */}
        {detail?.lines.some((l) => l.line_type === "allocation") &&
          "Parking: start before the 15th: full month; on or after the 15th: half month. End on or before the 15th: half month; after: full month. "}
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
