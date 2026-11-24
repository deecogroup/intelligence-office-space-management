"use client";

import { App, Button, Card, Segmented, Select, Space, Table, Tag, Typography } from "antd";
import type { TableColumnsType } from "antd";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import { TenantSelect, tenantRequest, useDevTenant } from "@/features/dev-tenant";
import { RequestDrawer } from "./request-drawer";
import {
  GROUP_COLORS,
  GROUP_NAMES,
  GROUP_STATUSES,
  type RequestListItem,
  type RequestType,
  STATUS_NAMES,
  type StatusGroup,
  TYPE_COLORS,
  formatDateTime,
  typeName,
} from "./types";

type GroupFilter = StatusGroup | "all";

const GROUP_FILTERS: GroupFilter[] = [...(Object.keys(GROUP_NAMES) as StatusGroup[]), "all"];
const ALL_STATUSES = Object.values(GROUP_STATUSES).flat();

/**
 * The queue's filters and the open request live in the URL (`?group=&status=&request=`), so
 * a link from a staff email (US-16) opens the request, and Back closes it.
 */
function useQueueParams() {
  const params = useSearchParams();
  const router = useRouter();
  const pathname = usePathname();

  const groupParam = params.get("group") as GroupFilter | null;
  const group: GroupFilter = groupParam && GROUP_FILTERS.includes(groupParam) ? groupParam : "needs_staff";
  const allowed = group === "all" ? ALL_STATUSES : GROUP_STATUSES[group];
  const statusParam = params.get("status");
  const status = statusParam && allowed.includes(statusParam) ? statusParam : null;
  const openId = params.get("request");

  const update = (changes: Record<string, string | null>, push = false) => {
    const next = new URLSearchParams(params.toString());
    for (const [key, value] of Object.entries(changes)) {
      if (value === null) next.delete(key);
      else next.set(key, value);
    }
    const query = next.toString();
    const url = query ? `${pathname}?${query}` : pathname;
    if (push) router.push(url, { scroll: false });
    else router.replace(url, { scroll: false });
  };

  return { group, status, allowed, openId, update };
}

const columns: TableColumnsType<RequestListItem> = [
  { title: "No.", dataIndex: "request_number", width: 70, render: (n: number) => `#${n}` },
  {
    title: "Status",
    key: "status",
    width: 180,
    render: (_, row) => (
      <Tag color={GROUP_COLORS[row.status_group]}>{STATUS_NAMES[row.status] ?? row.status}</Tag>
    ),
  },
  {
    title: "Type",
    key: "type",
    width: 170,
    render: (_, row) =>
      row.type ? (
        <Space size={4}>
          <Tag color={TYPE_COLORS[row.type as RequestType] ?? "default"}>{typeName(row.type)}</Tag>
          {row.type_source === "staff" && (
            <Typography.Text type="secondary" title="Set by staff">
              ✎
            </Typography.Text>
          )}
        </Space>
      ) : (
        <Typography.Text type="secondary">—</Typography.Text>
      ),
  },
  {
    title: "Received",
    dataIndex: "received_at",
    width: 160,
    render: (value: string) => formatDateTime(value),
  },
  {
    title: "Sender",
    key: "sender",
    width: 260,
    render: (_, row) => (
      <Space orientation="vertical" size={0}>
        {row.sender_name && <Typography.Text>{row.sender_name}</Typography.Text>}
        <Typography.Text type="secondary">{row.sender_external_id}</Typography.Text>
      </Space>
    ),
  },
  {
    title: "Subject",
    key: "subject",
    render: (_, row) => (
      <Space size="small" wrap>
        <span>{row.subject || "(No subject)"}</span>
        {!row.has_text && <Tag>No text</Tag>}
      </Space>
    ),
  },
  {
    title: "Messages",
    dataIndex: "message_count",
    width: 70,
    align: "center",
  },
  {
    title: "Latest message",
    dataIndex: "last_message_at",
    width: 160,
    render: (value: string) => formatDateTime(value),
  },
];

export function RequestsPage() {
  const { message } = App.useApp();
  const [tenantId, setTenantId] = useDevTenant();
  const { group, status, allowed, openId, update } = useQueueParams();
  const [rows, setRows] = useState<RequestListItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [exporting, setExporting] = useState(false);

  const fetchData = useCallback(() => {
    const query = new URLSearchParams();
    if (group !== "all") query.set("group", group);
    if (status) query.set("status", status);
    const suffix = query.size ? `?${query}` : "";
    return tenantRequest<RequestListItem[]>(tenantId, `/v1/requests${suffix}`)
      .then(setRows)
      .catch(() => message.error("Could not load the request list."))
      .finally(() => setLoading(false));
  }, [tenantId, group, status, message]);

  useEffect(() => {
    void fetchData();
  }, [fetchData]);

  // Staff relabels as JSON Lines, for the AI test set after masking (US-03).
  const exportCorrections = () => {
    setExporting(true);
    fetch("/api/v1/requests/label-corrections/export", { headers: { "X-Tenant-Id": tenantId } })
      .then(async (response) => {
        if (!response.ok) throw new Error(String(response.status));
        const url = URL.createObjectURL(await response.blob());
        const link = document.createElement("a");
        link.href = url;
        link.download = "label-corrections.jsonl";
        link.click();
        URL.revokeObjectURL(url);
      })
      .catch(() => message.error("Could not export the label corrections."))
      .finally(() => setExporting(false));
  };

  return (
    <Space orientation="vertical" size="large" style={{ width: "100%" }}>
      <div>
        <Typography.Title level={2}>Requests from email</Typography.Title>
        <Typography.Text type="secondary">
          Every email to the parking mailbox becomes one request; replies in the same thread join
          that request.
        </Typography.Text>
      </div>

      <Card>
        <Space wrap size="middle" align="end">
          <TenantSelect
            value={tenantId}
            onChange={(value) => {
              setLoading(true);
              setTenantId(value);
              update({ request: null });
            }}
          />
          <Segmented<GroupFilter>
            value={group}
            onChange={(value) => {
              setLoading(true);
              // A status from the old group would not match the new one.
              update({ group: value, status: null });
            }}
            options={GROUP_FILTERS.map((g) => ({
              value: g,
              label: g === "all" ? "All" : GROUP_NAMES[g],
            }))}
          />
          <Select<string>
            aria-label="Status"
            placeholder="Any status"
            allowClear
            style={{ minWidth: 180 }}
            value={status ?? undefined}
            onChange={(value) => {
              setLoading(true);
              update({ status: value ?? null });
            }}
            options={allowed.map((s) => ({ value: s, label: STATUS_NAMES[s] ?? s }))}
          />
          <Button
            onClick={() => {
              setLoading(true);
              void fetchData();
            }}
          >
            Reload
          </Button>
          <Button onClick={exportCorrections} loading={exporting}>
            Export label corrections
          </Button>
        </Space>
      </Card>

      <Card>
        <Table<RequestListItem>
          rowKey="id"
          columns={columns}
          dataSource={rows}
          loading={loading}
          pagination={{ pageSize: 50, hideOnSinglePage: true }}
          scroll={{ x: 1000 }}
          locale={{ emptyText: "No requests yet." }}
          onRow={(row) => ({
            // Pushed, so Back closes the request.
            onClick: () => update({ request: row.id }, true),
            style: { cursor: "pointer" },
          })}
        />
      </Card>

      <RequestDrawer
        key={openId ?? "closed"}
        tenantId={tenantId}
        requestId={openId}
        onClose={() => update({ request: null })}
        onChanged={() => void fetchData()}
      />
    </Space>
  );
}
