"use client";

import { App, Button, Card, Form, Input, Space, Table, Tag, Typography } from "antd";
import { useCallback, useEffect, useState } from "react";
import { apiRequest } from "@/lib/api";

type User = {
  id: number;
  email: string;
  full_name: string;
  is_active: boolean;
  created_at: string;
};

type UserCreate = Pick<User, "email" | "full_name">;

export function UsersPage() {
  const { message } = App.useApp();
  const [form] = Form.useForm<UserCreate>();
  const [users, setUsers] = useState<User[]>([]);
  const [loading, setLoading] = useState(true);
  const [submitting, setSubmitting] = useState(false);

  const fetchUsers = useCallback(
    () =>
      apiRequest<User[]>("/v1/users?limit=100")
        .then(setUsers)
        .catch(() => message.error("Không tải được danh sách người dùng."))
        .finally(() => setLoading(false)),
    [message],
  );

  useEffect(() => {
    void fetchUsers();
  }, [fetchUsers]);

  async function loadUsers() {
    setLoading(true);
    await fetchUsers();
  }

  async function createUser(values: UserCreate) {
    setSubmitting(true);
    try {
      await apiRequest<User>("/v1/users", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(values),
      });
      message.success("Đã tạo người dùng.");
      form.resetFields();
      await loadUsers();
    } catch (error) {
      message.error(
        error instanceof Error && error.message.includes("409")
          ? "Email này đã tồn tại."
          : "Không tạo được người dùng.",
      );
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <Space orientation="vertical" size="large" style={{ width: "100%" }}>
      <Typography.Title level={2}>Người dùng</Typography.Title>

      <Card title="Thêm người dùng">
        <Form form={form} layout="inline" onFinish={createUser}>
          <Form.Item
            name="full_name"
            rules={[{ required: true, whitespace: true, message: "Nhập họ tên" }]}
          >
            <Input placeholder="Họ tên" maxLength={120} />
          </Form.Item>
          <Form.Item
            name="email"
            rules={[
              { required: true, message: "Nhập email" },
              { type: "email", message: "Email không hợp lệ" },
            ]}
          >
            <Input placeholder="Email" maxLength={254} />
          </Form.Item>
          <Form.Item>
            <Button type="primary" htmlType="submit" loading={submitting}>
              Thêm
            </Button>
          </Form.Item>
        </Form>
      </Card>

      <Card title="Danh sách" extra={<Button onClick={loadUsers}>Tải lại</Button>}>
        <Table<User>
          rowKey="id"
          loading={loading}
          dataSource={users}
          pagination={false}
          columns={[
            { title: "ID", dataIndex: "id", width: 80 },
            { title: "Họ tên", dataIndex: "full_name" },
            { title: "Email", dataIndex: "email" },
            {
              title: "Trạng thái",
              dataIndex: "is_active",
              render: (active: boolean) =>
                active ? <Tag color="green">Hoạt động</Tag> : <Tag>Ngưng</Tag>,
            },
            {
              title: "Ngày tạo",
              dataIndex: "created_at",
              render: (value: string) => new Date(value).toLocaleString("vi-VN"),
            },
          ]}
        />
      </Card>
    </Space>
  );
}
