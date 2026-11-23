"use client";

import { App, Button, Card, Segmented, Space, Table, Tag, Typography } from "antd";
import type { TableColumnsType } from "antd";
import { useCallback, useEffect, useState } from "react";
import { TenantSelect, tenantRequest, useDevTenant } from "@/features/dev-tenant";
import {
  GROUP_COLORS,
  GROUP_NAMES,
  type RequestListItem,
  STATUS_NAMES,
  type StatusGroup,
  formatDateTime,
} from "./types";

type GroupFilter = StatusGroup | "all";

const columns: TableColumnsType<RequestListItem> = [
  { title: "Số", dataIndex: "request_number", width: 70, render: (n: number) => `#${n}` },
  {
    title: "Trạng thái",
    key: "status",
    width: 180,
    render: (_, row) => (
      <Tag color={GROUP_COLORS[row.status_group]}>{STATUS_NAMES[row.status] ?? row.status}</Tag>
    ),
  },
  {
    title: "Nhận lúc",
    dataIndex: "received_at",
    width: 160,
    render: (value: string) => formatDateTime(value),
  },
  {
    title: "Người gửi",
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
    title: "Tiêu đề",
    key: "subject",
    render: (_, row) => (
      <Space size="small" wrap>
        <span>{row.subject || "(Không có tiêu đề)"}</span>
        {!row.has_text && <Tag>Không có nội dung</Tag>}
      </Space>
    ),
  },
  {
    title: "Thư",
    dataIndex: "message_count",
    width: 70,
    align: "center",
  },
  {
    title: "Thư mới nhất",
    dataIndex: "last_message_at",
    width: 160,
    render: (value: string) => formatDateTime(value),
  },
];

export function RequestsPage() {
  const { message } = App.useApp();
  const [tenantId, setTenantId] = useDevTenant();
  const [group, setGroup] = useState<GroupFilter>("needs_staff");
  const [rows, setRows] = useState<RequestListItem[]>([]);
  const [loading, setLoading] = useState(true);

  const fetchData = useCallback(() => {
    const query = group === "all" ? "" : `?group=${group}`;
    return tenantRequest<RequestListItem[]>(tenantId, `/v1/requests${query}`)
      .then(setRows)
      .catch(() => message.error("Không tải được danh sách yêu cầu."))
      .finally(() => setLoading(false));
  }, [tenantId, group, message]);

  useEffect(() => {
    void fetchData();
  }, [fetchData]);

  return (
    <Space orientation="vertical" size="large" style={{ width: "100%" }}>
      <div>
        <Typography.Title level={2}>Yêu cầu từ email</Typography.Title>
        <Typography.Text type="secondary">
          Mỗi email gửi tới hộp thư bãi xe là một yêu cầu; thư trả lời trong cùng chuỗi được gộp
          vào yêu cầu đó.
        </Typography.Text>
      </div>

      <Card>
        <Space wrap size="middle" align="end">
          <TenantSelect
            value={tenantId}
            onChange={(value) => {
              setLoading(true);
              setTenantId(value);
            }}
          />
          <Segmented<GroupFilter>
            value={group}
            onChange={(value) => {
              setLoading(true);
              setGroup(value);
            }}
            options={[
              ...(Object.keys(GROUP_NAMES) as StatusGroup[]).map((g) => ({
                value: g,
                label: GROUP_NAMES[g],
              })),
              { value: "all", label: "Tất cả" },
            ]}
          />
          <Button
            onClick={() => {
              setLoading(true);
              void fetchData();
            }}
          >
            Tải lại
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
          locale={{ emptyText: "Chưa có yêu cầu nào." }}
        />
      </Card>
    </Space>
  );
}
