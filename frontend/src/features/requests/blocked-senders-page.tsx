"use client";

import { App, Button, Empty, Input, Popconfirm, Table } from "antd";
import type { TableColumnsType } from "antd";
import { useCallback, useEffect, useState } from "react";
import { ListCard, Panel, SectionHeader } from "@/components/ops";
import { tenantRequest, useDevTenant } from "@/features/dev-tenant";
import { errorMessage } from "@/lib/api";
import { type BlockedSender, formatDateTime } from "./types";

const PATH = "/v1/requests/blocked-senders";

/** How a row reads: the address, or `@example.com` for a domain. */
export function blockedLabel(row: Pick<BlockedSender, "kind" | "value">): string {
  return row.kind === "domain" ? `@${row.value}` : row.value;
}

/** Admin > Settings > Blocked senders (DC-82): mail from these is ignored at ingest. */
export function BlockedSendersPage() {
  const { message } = App.useApp();
  const [tenantId] = useDevTenant();
  const [rows, setRows] = useState<BlockedSender[]>([]);
  const [loading, setLoading] = useState(true);
  const [value, setValue] = useState("");
  const [note, setNote] = useState("");
  const [saving, setSaving] = useState(false);

  const load = useCallback(() => {
    return tenantRequest<BlockedSender[]>(tenantId, PATH)
      .then(setRows)
      .catch(() => message.error("Could not load the blocked senders."))
      .finally(() => setLoading(false));
  }, [tenantId, message]);

  useEffect(() => {
    void load();
  }, [load]);

  async function add() {
    if (!value.trim()) return;
    setSaving(true);
    try {
      const row = await tenantRequest<BlockedSender & { closed_request_ids: string[] }>(
        tenantId,
        PATH,
        "POST",
        { value: value.trim(), note: note.trim() || null },
      );
      const n = row.closed_request_ids.length;
      message.success(
        `Blocked ${blockedLabel(row)}` +
          (n === 0 ? "." : n === 1 ? "; 1 open request from it is closed." : `; ${n} open requests from it are closed.`),
      );
      setValue("");
      setNote("");
      await load();
    } catch (error) {
      message.error(errorMessage(error, "Could not block. Check the address or domain."));
    } finally {
      setSaving(false);
    }
  }

  async function unblock(row: BlockedSender) {
    try {
      const result = await tenantRequest<{ reopened_request_ids: string[] }>(
        tenantId,
        `${PATH}/${row.id}`,
        "DELETE",
      );
      const n = result.reopened_request_ids.length;
      message.success(
        `Unblocked ${blockedLabel(row)}. New emails from it become requests again` +
          (n === 0
            ? "."
            : n === 1
              ? "; 1 blocked request is back in Unknown sender."
              : `; ${n} blocked requests are back in Unknown sender.`),
      );
      await load();
    } catch (error) {
      message.error(errorMessage(error, "Could not unblock."));
    }
  }

  const columns: TableColumnsType<BlockedSender> = [
    {
      title: "Address or domain",
      dataIndex: "value",
      render: (_, row) => blockedLabel(row),
    },
    {
      title: "Kind",
      dataIndex: "kind",
      width: 110,
      render: (kind: BlockedSender["kind"]) => (kind === "domain" ? "Domain" : "Address"),
    },
    { title: "Blocked by", dataIndex: "created_by", width: 160 },
    {
      title: "When",
      dataIndex: "created_at",
      width: 170,
      render: (at: string) => formatDateTime(at),
    },
    { title: "Note", dataIndex: "note", render: (n: string | null) => n ?? "" },
    {
      key: "unblock",
      width: 110,
      render: (_, row) => (
        <Popconfirm
          title={`Unblock ${blockedLabel(row)}?`}
          description="New emails become requests again, and the requests closed by blocking it from the past 30 days go back to Unknown sender. Emails ignored meanwhile stay ignored."
          okText="Unblock"
          cancelText="Cancel"
          onConfirm={() => unblock(row)}
        >
          <Button type="link">Unblock</Button>
        </Popconfirm>
      ),
    },
  ];

  return (
    <>
      <SectionHeader
        title="Blocked senders"
        lead="Emails from these addresses and domains are ignored: no request, no AI reply and no staff email."
      />

      <ListCard
        title="Block an address or domain"
        toolbar={
          <Button type="primary" onClick={add} loading={saving} disabled={!value.trim()}>
            Block
          </Button>
        }
      >
        <div style={{ display: "flex", gap: 12, padding: 16 }}>
          <Input
            aria-label="Address or domain"
            placeholder="name@example.com or @example.com"
            maxLength={254}
            value={value}
            onChange={(e) => setValue(e.target.value)}
            onPressEnter={add}
            style={{ flex: 1 }}
          />
          <Input
            aria-label="Note"
            placeholder="Note (optional)"
            maxLength={500}
            value={note}
            onChange={(e) => setNote(e.target.value)}
            style={{ flex: 1 }}
          />
        </div>
      </ListCard>

      <div style={{ marginTop: 16 }}>
        <ListCard title="Blocked">
          <Table
            rowKey="id"
            columns={columns}
            dataSource={rows}
            loading={loading}
            pagination={false}
            locale={{
              emptyText: (
                <Empty description='Nothing is blocked. Use "Block sender" on an Unknown sender request, or add one above.' />
              ),
            }}
          />
        </ListCard>
      </div>

      <div style={{ marginTop: 16 }}>
        <Panel title="How blocking works">
          <ul style={{ margin: 0, paddingLeft: 18 }}>
            <li>Addresses are matched in lower case. A domain blocks every address at it, not its subdomains.</li>
            <li>An address an active member uses cannot be blocked, nor a domain active members write from.</li>
            <li>Emails from an active member always get through, even when their domain is blocked.</li>
            <li>Replies in an existing request&apos;s thread from a blocked sender are ignored too.</li>
            <li>
              Blocking closes every open request from the address or domain as handled manually
              (&ldquo;Sender blocked&rdquo;). Spaces held for them are released.
            </li>
            <li>
              Unblocking: new emails become requests again, and the requests closed by blocking whose
              sender last wrote in the past 30 days go back to Unknown sender. Older ones stay closed,
              and emails ignored while it was blocked stay ignored.
            </li>
          </ul>
        </Panel>
      </div>
    </>
  );
}
