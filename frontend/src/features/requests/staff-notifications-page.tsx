"use client";

import { Alert, App, Button, Empty, Input, Switch, Table } from "antd";
import type { TableColumnsType } from "antd";
import { useCallback, useEffect, useState } from "react";
import { ListCard, Panel, SectionHeader } from "@/components/ops";
import { tenantRequest, useDevTenant } from "@/features/dev-tenant";
import { errorMessage } from "@/lib/api";

/** Backend `StaffRecipientsRead` (US-16): who gets the staff emails. */
type StaffRecipients = {
  recipients: { id: string; email: string; label: string | null; active: boolean }[];
  /** The parking mailbox: it gets the emails while no address is active. */
  fallback: string | null;
};

/** A row being edited; `key` is local only. */
type Row = { key: string; email: string; label: string; active: boolean };

const PATH = "/v1/requests/staff-recipients";
let nextKey = 0;

function toRows(data: StaffRecipients): Row[] {
  return data.recipients.map((r) => ({
    key: r.id,
    email: r.email,
    label: r.label ?? "",
    active: r.active,
  }));
}

/** The list's content without the local keys, to tell whether there is anything to save. */
function sameList(rows: Row[]): string {
  return JSON.stringify(rows.map((row) => [row.email, row.label, row.active]));
}

const EVENTS = [
  "A request stops and needs staff (unknown sender, no text, not labelled): its number, type, company, the reason and a link. New requests and customer replies are not emailed; Service requests shows them as they arrive.",
  "A customer joins the waitlist.",
  "A freed space is held for the first customer in the queue (offer ready), and an offer is declined or runs out.",
  "A request has waited for staff too long (reminders).",
];

export function StaffNotificationsPage() {
  const { message } = App.useApp();
  const [tenantId] = useDevTenant();
  const [saved, setSaved] = useState<StaffRecipients | null>(null);
  const [rows, setRows] = useState<Row[]>([]);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);

  const load = useCallback(() => {
    return tenantRequest<StaffRecipients>(tenantId, PATH)
      .then((data) => {
        setSaved(data);
        setRows(toRows(data));
      })
      .catch(() => message.error("Could not load the staff email list."))
      .finally(() => setLoading(false));
  }, [tenantId, message]);

  useEffect(() => {
    void load();
  }, [load]);

  function update(key: string, change: Partial<Row>) {
    setRows((current) => current.map((row) => (row.key === key ? { ...row, ...change } : row)));
  }

  function add() {
    nextKey += 1;
    setRows((current) => [...current, { key: `new-${nextKey}`, email: "", label: "", active: true }]);
  }

  function remove(key: string) {
    setRows((current) => current.filter((row) => row.key !== key));
  }

  async function save() {
    const recipients = rows
      .filter((row) => row.email.trim())
      .map((row) => ({ email: row.email.trim(), label: row.label.trim() || null, active: row.active }));
    setSaving(true);
    try {
      const data = await tenantRequest<StaffRecipients>(tenantId, PATH, "PUT", { recipients });
      setSaved(data);
      setRows(toRows(data));
      message.success("Saved. The next staff email uses this list.");
    } catch (error) {
      message.error(errorMessage(error, "Could not save the list. Check the addresses."));
    } finally {
      setSaving(false);
    }
  }

  const changed = saved !== null && sameList(rows) !== sameList(toRows(saved));
  const anyActive = rows.some((row) => row.active && row.email.trim());

  const columns: TableColumnsType<Row> = [
    {
      title: "Email address",
      dataIndex: "email",
      render: (_, row) => (
        <Input
          aria-label="Email address"
          type="email"
          placeholder="name@bebee.example"
          value={row.email}
          onChange={(e) => update(row.key, { email: e.target.value })}
        />
      ),
    },
    {
      title: "Label",
      dataIndex: "label",
      width: 240,
      render: (_, row) => (
        <Input
          aria-label="Label"
          placeholder="For example: Parking desk"
          maxLength={100}
          value={row.label}
          onChange={(e) => update(row.key, { label: e.target.value })}
        />
      ),
    },
    {
      title: "Gets emails",
      dataIndex: "active",
      width: 120,
      render: (_, row) => (
        <Switch
          aria-label={`Send staff emails to ${row.email || "this address"}`}
          checked={row.active}
          onChange={(active) => update(row.key, { active })}
        />
      ),
    },
    {
      key: "remove",
      width: 100,
      render: (_, row) => (
        <Button type="link" danger onClick={() => remove(row.key)}>
          Remove
        </Button>
      ),
    },
  ];

  return (
    <>
      <SectionHeader
        title="Staff notifications"
        lead="Who gets an email when a request needs staff, so they do not have to watch the app for it."
        extra={
          <Button onClick={add} disabled={loading}>
            Add address
          </Button>
        }
      />

      {!loading && !anyActive && (
        <Alert
          type="info"
          showIcon
          style={{ marginBottom: 16 }}
          message={
            saved?.fallback
              ? `No address gets the emails, so they go to the parking mailbox (${saved.fallback}).`
              : "No address gets the emails, and this tenant has no parking mailbox to send them."
          }
        />
      )}

      <ListCard
        title="Addresses"
        toolbar={
          <Button type="primary" onClick={save} loading={saving} disabled={loading || !changed}>
            Save
          </Button>
        }
      >
        <Table
          rowKey="key"
          columns={columns}
          dataSource={rows}
          loading={loading}
          pagination={false}
          locale={{ emptyText: <Empty description="No addresses yet. Add a shared inbox or named staff." /> }}
        />
      </ListCard>

      <div style={{ marginTop: 16 }}>
        <Panel title="What staff are emailed about">
          <ul style={{ margin: 0, paddingLeft: 18 }}>
            {EVENTS.map((line) => (
              <li key={line}>{line}</li>
            ))}
          </ul>
          <p className="ops-note" style={{ marginTop: 12, marginBottom: 0 }}>
            Emails are in English and are sent once per event. The AI summary stays in the customer&apos;s
            language, with an English line.
          </p>
        </Panel>
      </div>
    </>
  );
}
