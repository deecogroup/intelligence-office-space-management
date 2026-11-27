"use client";

import { Alert, App, Button, Empty, Input, Table, Typography } from "antd";
import type { TableColumnsType } from "antd";
import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { Chip, ListCard, SectionHeader, StatTile } from "@/components/ops";
import type { CompanyListItem } from "@/features/directory/types";
import { TenantSelect, tenantRequest, useDevTenant } from "@/features/dev-tenant";
import { errorMessage } from "@/lib/api";
import { type Notice, type NoticeDetail, type NoticeStatus, formatVnd, lineLabel } from "./types";

/* Payment notices (US-20, #61; ui-guide.md "Payment notices" and the "Admin > Payment
 * notices" mock). Admin, Billing group. Staff make the month's notices, check each one, then
 * approve and send it; every amount is calculated by the backend from the rate cards.
 *
 * Workflow on this page:
 * 1. Pick the month. "Make notices" generates the draft notices of every company with a
 *    space or a card fee that month (a second run adds nothing).
 * 2. Pick a notice: its lines (full or half month, amount, VAT, total), its recipients and
 *    the snapshot time. Warnings show what the backend cannot price (a missing car rate).
 * 3. "Approve and send" approves the draft and sends it from the parking mailbox.
 * Batch sending within Gmail's daily limit, sending a failed notice again and editing lines
 * come with the rest of US-20's backend; their buttons say so (ui-guide principle 6).
 * Decisions: docs/decisions/DC-61-us-20-payment-notices.md. */

type RateCard = { vehicle_type: "car" | "scooter"; billing_unit: string; amount: string };

/** A notice with what the list shows: company name, line count and total. */
type Row = Notice & { company_name: string; lines: number; total: number };

// Status chips: words from the mock ("Ready to approve"), never colour alone.
const STATUS: Record<NoticeStatus, { label: string; tone: "warn" | "info" | "active" | "danger" | "inactive" | "new" }> = {
  draft: { label: "Ready to approve", tone: "warn" },
  proposed: { label: "Correction waiting for accounting", tone: "new" },
  approved: { label: "Approved, not sent", tone: "info" },
  sent: { label: "Sent", tone: "active" },
  failed: { label: "Send failed", tone: "danger" },
  superseded: { label: "Replaced", tone: "inactive" },
};

const COLUMNS: TableColumnsType<Row> = [
  { title: "Notice", dataIndex: "notice_number", width: 170 },
  {
    title: "Company",
    dataIndex: "company_name",
    render: (name: string) => <strong style={{ fontWeight: 600 }}>{name}</strong>,
  },
  { title: "Lines", dataIndex: "lines", width: 70, align: "center" },
  {
    title: "Total with VAT",
    dataIndex: "total",
    width: 150,
    align: "right",
    render: (total: number) => formatVnd(total),
  },
  {
    title: "Status",
    dataIndex: "status",
    width: 220,
    render: (status: NoticeStatus) => <Chip tone={STATUS[status].tone}>{STATUS[status].label}</Chip>,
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

/** The month's notices with their lines (for counts and totals), the company names and the
 * rate cards. */
async function fetchNotices(tenantId: string, year: number, month: number) {
  const query = new URLSearchParams({ year: String(year), month: String(month) });
  const [notices, companies, rates] = await Promise.all([
    tenantRequest<Notice[]>(tenantId, `/v1/billing/notices?${query}`),
    tenantRequest<CompanyListItem[]>(tenantId, "/v1/directory/companies?include_inactive=true"),
    tenantRequest<RateCard[]>(tenantId, "/v1/billing/rate-cards"),
  ]);
  // CONFIRM(#61): the list has no totals yet, so each notice's lines are read once here.
  const full = await Promise.all(
    notices.map((n) => tenantRequest<NoticeDetail>(tenantId, `/v1/billing/notices/${n.id}`)),
  );
  const names = Object.fromEntries(companies.map((c) => [c.id, c.name]));
  const rows: Row[] = full
    .map((d) => ({
      ...d,
      company_name: (d.company_id && names[d.company_id]) || "Unknown company",
      lines: d.lines.length,
      total: d.lines.reduce((sum, line) => sum + Number(line.total), 0),
    }))
    .sort((a, b) => a.company_name.localeCompare(b.company_name));
  return { rows, rates, details: Object.fromEntries(full.map((d) => [d.id, d])) };
}

export function PaymentNoticesPage() {
  const { message, modal } = App.useApp();
  const [tenantId, setTenantId] = useDevTenant();
  const [month, setMonth] = useState(thisMonth);
  const [rows, setRows] = useState<Row[]>([]);
  const [details, setDetails] = useState<Record<string, NoticeDetail>>({});
  const [rates, setRates] = useState<RateCard[] | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [year, monthNumber] = month.split("-").map(Number);

  // State is only set in .then, once everything has arrived.
  const fetchData = useCallback(
    () =>
      fetchNotices(tenantId, year, monthNumber)
        .then((data) => {
          setDetails(data.details);
          setRows(data.rows);
          setRates(data.rates);
        })
        .catch(() => message.error("Could not load the payment notices."))
        .finally(() => setLoading(false)),
    [tenantId, year, monthNumber, message],
  );

  useEffect(() => {
    void fetchData();
  }, [fetchData]);

  function reload() {
    setLoading(true);
    void fetchData();
  }

  const generate = () =>
    modal.confirm({
      title: `Make the notices for ${monthName(year, monthNumber)}?`,
      content:
        "A draft notice is made for every company with a space or a card fee that month. Companies that already have one are left as they are.",
      okText: "Make notices",
      onOk: () => {
        setBusy(true);
        return tenantRequest<Notice[]>(tenantId, "/v1/billing/notices/generate", "POST", {
          period_year: year,
          period_month: monthNumber,
        })
          .then((made) => {
            message.success(made.length ? `${made.length} notice(s) made.` : "Every company already has its notice.");
            reload();
          })
          .catch((e) => message.error(errorMessage(e, "Could not make the notices.")))
          .finally(() => setBusy(false));
      },
    });

  const approveAndSend = (row: Row) =>
    modal.confirm({
      title: `Approve and send ${row.notice_number}?`,
      content: `${formatVnd(row.total)} to ${row.email_to ?? "the company"}. A sent email cannot be taken back.`,
      okText: "Approve and send",
      onOk: async () => {
        setBusy(true);
        try {
          if (row.status === "draft") {
            await tenantRequest(tenantId, `/v1/billing/notices/${row.id}/approve`, "POST", {});
          }
          await tenantRequest(tenantId, `/v1/billing/notices/${row.id}/send`, "POST");
          message.success(`${row.notice_number} sent.`);
        } catch (e) {
          // An approved notice stays approved when only the sending failed.
          message.error(errorMessage(e, "Could not send the notice."));
        } finally {
          setBusy(false);
          reload();
        }
      },
    });

  const ready = rows.filter((r) => r.status === "draft").length;
  const count = (status: NoticeStatus) => rows.filter((r) => r.status === status).length;
  const missingCarRate =
    rates !== null && !["full_month", "half_month"].every((u) => rates.some((r) => r.vehicle_type === "car" && r.billing_unit === u));
  const selected = rows.find((r) => r.id === selectedId) ?? null;

  return (
    <>
      <SectionHeader
        title={`Payment notices · ${monthName(year, monthNumber)}`}
        lead="Check each notice, then approve. Approved notices are sent by email. Use the snapshot to recheck a notice later."
        extra={
          <Button
            disabled
            title="Sending in batches within Gmail's daily limit comes with the rest of US-20's backend."
          >
            Approve and send all ready ({ready})
          </Button>
        }
        addLabel="Make notices"
        onAdd={generate}
      />

      <div className="stat-tiles">
        <StatTile label="Ready to approve" value={ready} loading={loading} />
        <StatTile label="Approved, not sent" value={count("approved")} loading={loading} />
        <StatTile label="Sent" value={count("sent")} loading={loading} />
        <StatTile label="Send failed" value={count("failed")} loading={loading} />
      </div>

      <div className="filter-bar">
        <TenantSelect
          value={tenantId}
          onChange={(value) => {
            setLoading(true);
            setSelectedId(null);
            setTenantId(value);
          }}
        />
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
              setMonth(e.target.value);
            }}
          />
        </label>
        <Button onClick={reload}>Reload</Button>
        <span className="ops-note">Batch sending is off until US-20&apos;s backend sends within Gmail&apos;s daily limit.</span>
      </div>

      {missingCarRate && (
        <Alert
          type="warning"
          showIcon
          style={{ marginBottom: 16 }}
          title="The car rate is not set."
          description="Car lines cannot be priced, so they are left out of the notices. Set the car rate before making the month's notices."
        />
      )}

      <div className="cards-layout">
        <ListCard title="Notices" toolbar={<span className="ops-note">{rows.length} shown</span>}>
          <Table<Row>
            className="cards-table"
            rowKey="id"
            loading={loading}
            dataSource={rows}
            columns={COLUMNS}
            pagination={{ pageSize: 50, hideOnSinglePage: true }}
            scroll={{ x: 680 }}
            locale={{ emptyText: `No notices for ${monthName(year, monthNumber)} yet. Use "Make notices".` }}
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

        <aside className="panel card-detail" aria-label="Notice detail">
          {selected && details[selected.id] ? (
            <NoticePanel
              row={selected}
              detail={details[selected.id]}
              missingCarRate={missingCarRate}
              busy={busy}
              onSend={() => approveAndSend(selected)}
            />
          ) : (
            <Empty description="Choose a notice to see its lines." />
          )}
        </aside>
      </div>
    </>
  );
}

/** The selected notice: recipients, lines and totals, and the actions it allows. */
function NoticePanel({
  row,
  detail,
  missingCarRate,
  busy,
  onSend,
}: {
  row: Row;
  detail: NoticeDetail;
  missingCarRate: boolean;
  busy: boolean;
  onSend: () => void;
}) {
  const vat = detail.lines.reduce((sum, line) => sum + Number(line.vat_amount), 0);
  const canSend = row.status === "draft" || row.status === "approved";
  return (
    <>
      <h2 style={{ marginTop: 0 }}>
        {row.company_name} · {row.notice_number}
      </h2>
      <p className="ops-note">
        To {row.email_to ?? "no notice address"} · {monthName(row.period_year, row.period_month)}
      </p>
      <Chip tone={STATUS[row.status].tone}>{STATUS[row.status].label}</Chip>

      {!row.email_to && (
        <Alert
          type="error"
          showIcon
          className="sr-mt"
          title="The company has no notice address."
          description="Add one under Customer companies; the notice cannot be sent without it."
        />
      )}
      {missingCarRate && (
        <Alert type="warning" showIcon className="sr-mt" title="Car rate is not set: car lines are not on this notice." />
      )}
      {row.status === "failed" && (
        <Alert type="error" showIcon className="sr-mt" title="The email was not sent." description={row.failed_reason ?? undefined} />
      )}
      {row.status === "superseded" && row.replaced_by_notice_number && (
        <Alert type="info" showIcon className="sr-mt" title={`Replaced by ${row.replaced_by_notice_number}.`} />
      )}

      <div className="ap-table-wrap sr-mt">
        <table className="ap-table" style={{ minWidth: 0 }}>
          <thead>
            <tr>
              <th>Line</th>
              <th>Amount</th>
              <th>VAT</th>
              <th>Total</th>
            </tr>
          </thead>
          <tbody>
            {detail.lines.map((line) => (
              <tr key={line.id}>
                <td>{lineLabel(line)}</td>
                <td>{formatVnd(line.amount)}</td>
                <td>{formatVnd(line.vat_amount)}</td>
                <td>{formatVnd(line.total)}</td>
              </tr>
            ))}
            <tr>
              <td>
                <strong>Total with VAT</strong>
              </td>
              <td />
              <td>{formatVnd(vat)}</td>
              <td>
                <strong>{formatVnd(row.total)}</strong>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <p className="ops-note sr-mt">
        Start before the 15th: full month; on or after the 15th: half month. End on or before the
        15th: half month; after: full month. Snapshot saved{" "}
        {new Date(row.created_at).toLocaleString("en-GB", { timeZone: "Asia/Ho_Chi_Minh" })}.
      </p>

      <div className="card-actions">
        <Button type="primary" loading={busy} disabled={!canSend || !row.email_to} onClick={onSend}>
          {row.status === "draft" ? "Approve and send" : "Send"}
        </Button>
        <Button disabled title="Editing lines comes with the rest of US-20's backend.">
          Edit lines
        </Button>
        {row.status === "failed" && (
          <span className="ops-note">Sending a failed notice again comes with the rest of US-20&apos;s backend.</span>
        )}
        {row.corrects_notice_id && (
          <span className="ops-note">This notice corrects an earlier one (US-14).</span>
        )}
      </div>
      <p className="ops-note sr-mt">
        A customer disputing this notice? Open their fee dispute request in{" "}
        <Link href="/requests">Service requests</Link> and use Open fee check.
      </p>
    </>
  );
}
