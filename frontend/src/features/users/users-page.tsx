"use client";

import { App, Button, Form, Input, Table } from "antd";
import { useCallback, useEffect, useState } from "react";
import { Chip, ListCard, Panel, SectionHeader } from "@/components/ops";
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
        .catch(() => message.error("Could not load the user list."))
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
      message.success("User created.");
      form.resetFields();
      await loadUsers();
    } catch (error) {
      message.error(
        error instanceof Error && error.message.includes("409")
          ? "This email already exists."
          : "Could not create the user.",
      );
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <>
      <SectionHeader title="Users" lead="Staff accounts that can sign in to the operations app." />

      <Panel title="Add user">
        <Form form={form} layout="inline" onFinish={createUser}>
          <Form.Item
            name="full_name"
            rules={[{ required: true, whitespace: true, message: "Enter the full name" }]}
          >
            <Input placeholder="Full name" maxLength={120} />
          </Form.Item>
          <Form.Item
            name="email"
            rules={[
              { required: true, message: "Enter an email" },
              { type: "email", message: "Invalid email" },
            ]}
          >
            <Input placeholder="Email" maxLength={254} />
          </Form.Item>
          <Form.Item>
            <Button type="primary" htmlType="submit" loading={submitting}>
              Add
            </Button>
          </Form.Item>
        </Form>
      </Panel>

      <ListCard title={`${users.length} users`} toolbar={<Button onClick={loadUsers}>Reload</Button>}>
        <Table<User>
          rowKey="id"
          loading={loading}
          dataSource={users}
          pagination={false}
          columns={[
            { title: "ID", dataIndex: "id", width: 80 },
            {
              title: "Name",
              dataIndex: "full_name",
              render: (name: string) => <strong style={{ fontWeight: 600 }}>{name}</strong>,
            },
            { title: "Email", dataIndex: "email" },
            {
              title: "Status",
              dataIndex: "is_active",
              render: (active: boolean) =>
                active ? <Chip tone="active">Active</Chip> : <Chip tone="inactive">Inactive</Chip>,
            },
            {
              title: "Created",
              dataIndex: "created_at",
              render: (value: string) => new Date(value).toLocaleString("en-GB"),
            },
          ]}
        />
      </ListCard>
    </>
  );
}
