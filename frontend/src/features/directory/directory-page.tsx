"use client";

import {
  App,
  Button,
  Card,
  Checkbox,
  Dropdown,
  Form,
  Input,
  Modal,
  Select,
  Space,
  Switch,
  Table,
  Tabs,
  Tag,
  Typography,
} from "antd";
import type { TableColumnsType } from "antd";
import { type ReactNode, useCallback, useEffect, useState } from "react";
import { TenantSelect, tenantRequest, useDevTenant } from "@/features/dev-tenant";
import { VEHICLE_TYPE_NAMES } from "@/features/parking/types";
import { ApiError, errorMessage } from "@/lib/api";
import type { CompanyListItem, MemberListItem, VehicleListItem } from "./types";

type Kind = "companies" | "members" | "vehicles";
type Row = CompanyListItem | MemberListItem | VehicleListItem;

const NAMES: Record<Kind, string> = { companies: "công ty", members: "thành viên", vehicles: "xe" };

const ROLE_NAMES = { administrator: "Quản trị công ty", member: "Thành viên" } as const;

function StatusTag({ row }: { row: Row }) {
  return row.is_active ? (
    <Tag color="green">Hoạt động</Tag>
  ) : (
    <Tag title={row.deactivated_reason ?? undefined}>Ngưng dùng</Tag>
  );
}

/** A list with search, "show inactive", add, edit, deactivate and reactivate. */
function useDirectoryList<T extends Row>(tenantId: string, kind: Kind, extraQuery = "") {
  const { message } = App.useApp();
  const [rows, setRows] = useState<T[]>([]);
  const [loading, setLoading] = useState(true);
  const [search, setSearch] = useState("");
  const [includeInactive, setIncludeInactive] = useState(false);

  const fetchRows = useCallback(() => {
    const query = new URLSearchParams(extraQuery);
    if (search) query.set("search", search);
    if (includeInactive) query.set("include_inactive", "true");
    return tenantRequest<T[]>(tenantId, `/v1/directory/${kind}?${query}`)
      .then(setRows)
      .catch(() => message.error(`Không tải được danh sách ${NAMES[kind]}.`))
      .finally(() => setLoading(false));
  }, [tenantId, kind, extraQuery, search, includeInactive, message]);

  useEffect(() => {
    void fetchRows();
  }, [fetchRows]);

  function reload() {
    setLoading(true);
    void fetchRows();
  }

  const toolbar = (
    <Space wrap>
      <Input.Search
        allowClear
        placeholder="Tìm kiếm"
        style={{ width: 240 }}
        onSearch={(value) => {
          setLoading(true);
          setSearch(value.trim());
        }}
      />
      <Space size={6}>
        <Switch
          size="small"
          checked={includeInactive}
          onChange={(checked) => {
            setLoading(true);
            setIncludeInactive(checked);
          }}
        />
        <Typography.Text type="secondary">Hiện cả đã ngưng dùng</Typography.Text>
      </Space>
    </Space>
  );
  return { rows, loading, reload, toolbar };
}

function ActionsCell({
  row,
  onEdit,
  onDeactivate,
  onReactivate,
}: {
  row: Row;
  onEdit: () => void;
  onDeactivate: () => void;
  onReactivate: () => void;
}) {
  return (
    <Dropdown
      trigger={["click"]}
      menu={{
        items: row.is_active
          ? [
              { key: "edit", label: "Sửa" },
              { key: "deactivate", label: "Ngưng dùng", danger: true },
            ]
          : [{ key: "reactivate", label: "Dùng lại" }],
        onClick: ({ key }) => {
          const handlers: Record<string, () => void> = {
            edit: onEdit,
            deactivate: onDeactivate,
            reactivate: onReactivate,
          };
          handlers[key]?.();
        },
      }}
    >
      <Button size="small">Thao tác ▾</Button>
    </Dropdown>
  );
}

/**
 * Sends a change and, when the server asks for confirmation (a company's last
 * administrator), asks staff and sends it again. False when staff decline.
 */
function useConfirmedSend() {
  const { modal } = App.useApp();
  return async (send: (confirmed: boolean) => Promise<unknown>): Promise<boolean> => {
    try {
      await send(false);
      return true;
    } catch (error) {
      if (!(error instanceof ApiError && error.code === "confirmation_required")) throw error;
      const confirmed = await modal.confirm({
        title: "Công ty sẽ không còn quản trị viên",
        content: error.detail,
        okText: "Vẫn tiếp tục",
        okButtonProps: { danger: true },
        cancelText: "Hủy",
      });
      if (!confirmed) return false;
      await send(true);
      return true;
    }
  };
}

/** Shared add/edit modal: `initial` null means add; `onSubmit` returns false when cancelled. */
function EditModal<T extends object>({
  title,
  open,
  initial,
  onClose,
  onSubmit,
  children,
}: {
  title: string;
  open: boolean;
  initial: Partial<T> | null;
  onClose: () => void;
  onSubmit: (values: T) => Promise<unknown>;
  children: ReactNode;
}) {
  const { message } = App.useApp();
  const [form] = Form.useForm<T>();
  const [saving, setSaving] = useState(false);
  return (
    <Modal
      title={title}
      open={open}
      okText="Lưu"
      cancelText="Hủy"
      confirmLoading={saving}
      onOk={() => form.submit()}
      onCancel={onClose}
      destroyOnHidden
    >
      <Form
        form={form}
        layout="vertical"
        preserve={false}
        initialValues={initial ?? undefined}
        onFinish={async (values) => {
          setSaving(true);
          try {
            if ((await onSubmit(values)) === false) return;
            message.success("Đã lưu.");
            onClose();
          } catch (error) {
            message.error(errorMessage(error, "Không lưu được. Vui lòng thử lại."));
          } finally {
            setSaving(false);
          }
        }}
      >
        {children}
      </Form>
    </Modal>
  );
}

function useRowActions(tenantId: string, kind: Kind, reload: () => void) {
  const { message, modal } = App.useApp();
  const confirmedSend = useConfirmedSend();

  function deactivate(row: Row, label: string) {
    let reason = "";
    modal.confirm({
      title: `Ngưng dùng ${NAMES[kind]} "${label}"?`,
      content: (
        <Input.TextArea
          autoFocus
          rows={2}
          maxLength={200}
          placeholder="Lý do (bắt buộc)"
          onChange={(e) => (reason = e.target.value)}
        />
      ),
      okText: "Ngưng dùng",
      okButtonProps: { danger: true },
      cancelText: "Hủy",
      onOk: async () => {
        if (!reason.trim()) {
          message.warning("Nhập lý do ngưng dùng.");
          throw new Error("reason required");
        }
        try {
          const done = await confirmedSend((confirmed) =>
            tenantRequest(tenantId, `/v1/directory/${kind}/${row.id}/deactivate`, "POST", {
              reason,
              ...(confirmed && { confirm_no_administrator: true }),
            }),
          );
          if (!done) return;
          message.success("Đã ngưng dùng.");
          reload();
        } catch (error) {
          message.error(errorMessage(error, "Không ngưng dùng được."));
        }
      },
    });
  }

  async function reactivate(row: Row) {
    try {
      await tenantRequest(tenantId, `/v1/directory/${kind}/${row.id}/reactivate`, "POST");
      message.success("Đã dùng lại.");
      reload();
    } catch (error) {
      message.error(errorMessage(error, "Không dùng lại được."));
    }
  }

  return { deactivate, reactivate };
}

/** Text fields left empty are sent as null so they clear on edit. */
function blanksToNull<T extends object>(values: T): T {
  return Object.fromEntries(
    Object.entries(values).map(([k, v]) => [k, v === "" || v === undefined ? null : v]),
  ) as T;
}

// Companies

type CompanyForm = Pick<
  CompanyListItem,
  "name" | "tax_code" | "billing_address" | "phone" | "unit" | "language"
>;

function CompaniesTab({ tenantId }: { tenantId: string }) {
  const { rows, loading, reload, toolbar } = useDirectoryList<CompanyListItem>(
    tenantId,
    "companies",
  );
  const { deactivate, reactivate } = useRowActions(tenantId, "companies", reload);
  const [editing, setEditing] = useState<CompanyListItem | "new" | null>(null);

  const columns: TableColumnsType<CompanyListItem> = [
    { title: "Tên công ty", dataIndex: "name" },
    { title: "Mã số thuế", dataIndex: "tax_code" },
    { title: "Tầng / văn phòng", dataIndex: "unit" },
    { title: "Điện thoại", dataIndex: "phone" },
    { title: "Thành viên", dataIndex: "member_count", align: "center" },
    { title: "Xe", dataIndex: "vehicle_count", align: "center" },
    { title: "Trạng thái", key: "status", render: (_, row) => <StatusTag row={row} /> },
    {
      title: "",
      key: "actions",
      width: 110,
      render: (_, row) => (
        <ActionsCell
          row={row}
          onEdit={() => setEditing(row)}
          onDeactivate={() => deactivate(row, row.name)}
          onReactivate={() => void reactivate(row)}
        />
      ),
    },
  ];

  const current = editing === "new" ? null : editing;
  return (
    <>
      <Space style={{ width: "100%", justifyContent: "space-between", marginBottom: 16 }} wrap>
        {toolbar}
        <Button type="primary" onClick={() => setEditing("new")}>
          Thêm công ty
        </Button>
      </Space>
      <Table<CompanyListItem>
        rowKey="id"
        size="small"
        loading={loading}
        dataSource={rows}
        columns={columns}
        scroll={{ x: 800 }}
        pagination={{ pageSize: 50, hideOnSinglePage: true }}
      />
      <EditModal<CompanyForm>
        title={current ? `Sửa công ty · ${current.name}` : "Thêm công ty"}
        open={editing !== null}
        initial={current}
        onClose={() => setEditing(null)}
        onSubmit={async (values) => {
          const body = blanksToNull(values);
          await (current
            ? tenantRequest(tenantId, `/v1/directory/companies/${current.id}`, "PATCH", body)
            : tenantRequest(tenantId, "/v1/directory/companies", "POST", body));
          reload();
        }}
      >
        <Form.Item
          name="name"
          label="Tên công ty (Tên CTY)"
          rules={[{ required: true, whitespace: true, message: "Nhập tên công ty" }]}
        >
          <Input maxLength={200} />
        </Form.Item>
        <Form.Item name="tax_code" label="Mã số thuế">
          <Input maxLength={20} />
        </Form.Item>
        <Form.Item name="billing_address" label="Địa chỉ xuất hóa đơn">
          <Input maxLength={200} />
        </Form.Item>
        <Space style={{ width: "100%" }} styles={{ item: { flex: 1 } }}>
          <Form.Item name="unit" label="Tầng / văn phòng">
            <Input maxLength={50} />
          </Form.Item>
          <Form.Item name="phone" label="Điện thoại">
            <Input maxLength={20} />
          </Form.Item>
        </Space>
        <Form.Item name="language" label="Ngôn ngữ thông báo">
          <Select
            allowClear
            placeholder="Tiếng Việt (mặc định)"
            options={[
              { value: "vi", label: "Tiếng Việt" },
              { value: "en", label: "English" },
            ]}
          />
        </Form.Item>
      </EditModal>
    </>
  );
}

// Members

type MemberForm = Pick<
  MemberListItem,
  "company_id" | "full_name" | "email" | "phone" | "role" | "job_title" | "is_company_contact"
>;

function useCompanyOptions(tenantId: string) {
  const [options, setOptions] = useState<{ value: string; label: string }[]>([]);
  useEffect(() => {
    void tenantRequest<CompanyListItem[]>(tenantId, "/v1/directory/companies").then((rows) =>
      setOptions(rows.map((c) => ({ value: c.id, label: c.name }))),
    );
  }, [tenantId]);
  return options;
}

function MembersTab({ tenantId }: { tenantId: string }) {
  const [companyId, setCompanyId] = useState<string | undefined>();
  const { rows, loading, reload, toolbar } = useDirectoryList<MemberListItem>(
    tenantId,
    "members",
    companyId ? `company_id=${companyId}` : "",
  );
  const { deactivate, reactivate } = useRowActions(tenantId, "members", reload);
  const confirmedSend = useConfirmedSend();
  const [editing, setEditing] = useState<MemberListItem | "new" | null>(null);
  const companies = useCompanyOptions(tenantId);

  const columns: TableColumnsType<MemberListItem> = [
    { title: "Họ tên (Chủ xe)", dataIndex: "full_name" },
    { title: "Công ty", dataIndex: "company_name" },
    { title: "Email", dataIndex: "email" },
    { title: "Điện thoại", dataIndex: "phone" },
    {
      title: "Vai trò",
      dataIndex: "role",
      render: (role: MemberListItem["role"], row) => (
        <Space size={4} wrap>
          <span>{ROLE_NAMES[role] ?? role}</span>
          {row.is_company_contact && <Tag color="blue">Liên hệ</Tag>}
        </Space>
      ),
    },
    { title: "Xe", dataIndex: "vehicle_count", align: "center" },
    { title: "Trạng thái", key: "status", render: (_, row) => <StatusTag row={row} /> },
    {
      title: "",
      key: "actions",
      width: 110,
      render: (_, row) => (
        <ActionsCell
          row={row}
          onEdit={() => setEditing(row)}
          onDeactivate={() => deactivate(row, row.full_name)}
          onReactivate={() => void reactivate(row)}
        />
      ),
    },
  ];

  const current = editing === "new" ? null : editing;
  return (
    <>
      <Space style={{ width: "100%", justifyContent: "space-between", marginBottom: 16 }} wrap>
        <Space wrap>
          <Select
            aria-label="Lọc theo công ty"
            allowClear
            placeholder="Tất cả công ty"
            style={{ width: 220 }}
            value={companyId}
            onChange={setCompanyId}
            options={companies}
          />
          {toolbar}
        </Space>
        <Button type="primary" onClick={() => setEditing("new")}>
          Thêm thành viên
        </Button>
      </Space>
      <Table<MemberListItem>
        rowKey="id"
        size="small"
        loading={loading}
        dataSource={rows}
        columns={columns}
        scroll={{ x: 900 }}
        pagination={{ pageSize: 50, hideOnSinglePage: true }}
      />
      <EditModal<MemberForm>
        title={current ? `Sửa thành viên · ${current.full_name}` : "Thêm thành viên"}
        open={editing !== null}
        initial={current ?? { role: "member", is_company_contact: false, company_id: companyId }}
        onClose={() => setEditing(null)}
        onSubmit={async (values) => {
          const body = blanksToNull(values);
          const saved = await confirmedSend((confirmed) =>
            current
              ? tenantRequest(tenantId, `/v1/directory/members/${current.id}`, "PATCH", {
                  ...body,
                  ...(confirmed && { confirm_no_administrator: true }),
                })
              : tenantRequest(tenantId, "/v1/directory/members", "POST", body),
          );
          if (!saved) return false;
          reload();
        }}
      >
        <Form.Item
          name="company_id"
          label="Công ty"
          rules={[{ required: true, message: "Chọn công ty" }]}
          extra={current ? "Đổi công ty sẽ chuyển cả xe của thành viên sang công ty mới." : undefined}
        >
          <Select showSearch={{ optionFilterProp: "label" }} options={companies} />
        </Form.Item>
        <Form.Item
          name="full_name"
          label="Họ tên"
          rules={[{ required: true, whitespace: true, message: "Nhập họ tên" }]}
        >
          <Input maxLength={120} />
        </Form.Item>
        <Form.Item
          name="email"
          label="Email"
          rules={[
            { required: true, message: "Nhập email" },
            { type: "email", message: "Email không hợp lệ" },
          ]}
        >
          <Input maxLength={254} />
        </Form.Item>
        <Space style={{ width: "100%" }} styles={{ item: { flex: 1 } }}>
          <Form.Item name="phone" label="Điện thoại">
            <Input maxLength={20} />
          </Form.Item>
          <Form.Item name="job_title" label="Chức danh">
            <Input maxLength={100} />
          </Form.Item>
        </Space>
        <Form.Item name="role" label="Vai trò">
          <Select
            options={Object.entries(ROLE_NAMES).map(([value, label]) => ({ value, label }))}
          />
        </Form.Item>
        <Form.Item name="is_company_contact" valuePropName="checked">
          <Checkbox>Người liên hệ của công ty</Checkbox>
        </Form.Item>
      </EditModal>
    </>
  );
}

// Vehicles

type VehicleForm = {
  member_id: string;
  plate: string;
  vehicle_type: VehicleListItem["vehicle_type"];
  brand_model: string | null;
  plate_confirmed: boolean;
};

function VehiclesTab({ tenantId }: { tenantId: string }) {
  const { rows, loading, reload, toolbar } = useDirectoryList<VehicleListItem>(
    tenantId,
    "vehicles",
  );
  const { deactivate, reactivate } = useRowActions(tenantId, "vehicles", reload);
  const [editing, setEditing] = useState<VehicleListItem | "new" | null>(null);
  const [members, setMembers] = useState<{ value: string; label: string }[]>([]);

  useEffect(() => {
    void tenantRequest<MemberListItem[]>(tenantId, "/v1/directory/members").then((list) =>
      setMembers(list.map((m) => ({ value: m.id, label: `${m.full_name} · ${m.company_name}` }))),
    );
  }, [tenantId]);

  const columns: TableColumnsType<VehicleListItem> = [
    {
      title: "Số xe",
      dataIndex: "plate_raw",
      render: (plate: string, row) => (
        <Space size={4}>
          <span>{plate}</span>
          {!row.plate_verified && <Tag color="orange">Biển số khác định dạng</Tag>}
        </Space>
      ),
    },
    {
      title: "Loại xe",
      dataIndex: "vehicle_type",
      render: (type: VehicleListItem["vehicle_type"]) => VEHICLE_TYPE_NAMES[type],
    },
    { title: "Loại nhãn hiệu xe", dataIndex: "brand_model" },
    { title: "Chủ xe", dataIndex: "member_name" },
    { title: "Công ty", dataIndex: "company_name" },
    { title: "Trạng thái", key: "status", render: (_, row) => <StatusTag row={row} /> },
    {
      title: "",
      key: "actions",
      width: 110,
      render: (_, row) => (
        <ActionsCell
          row={row}
          onEdit={() => setEditing(row)}
          onDeactivate={() => deactivate(row, row.plate_raw)}
          onReactivate={() => void reactivate(row)}
        />
      ),
    },
  ];

  const current = editing === "new" ? null : editing;
  return (
    <>
      <Space style={{ width: "100%", justifyContent: "space-between", marginBottom: 16 }} wrap>
        {toolbar}
        <Button type="primary" onClick={() => setEditing("new")}>
          Thêm xe
        </Button>
      </Space>
      <Table<VehicleListItem>
        rowKey="id"
        size="small"
        loading={loading}
        dataSource={rows}
        columns={columns}
        scroll={{ x: 900 }}
        pagination={{ pageSize: 50, hideOnSinglePage: true }}
      />
      <EditModal<VehicleForm>
        title={current ? `Sửa xe · ${current.plate_raw}` : "Thêm xe"}
        open={editing !== null}
        initial={
          current
            ? {
                member_id: current.member_id,
                plate: current.plate_raw,
                vehicle_type: current.vehicle_type,
                brand_model: current.brand_model,
                plate_confirmed: !current.plate_verified,
              }
            : { vehicle_type: "car", plate_confirmed: false }
        }
        onClose={() => setEditing(null)}
        onSubmit={async (values) => {
          const body = blanksToNull(values);
          if (current) {
            // Only send what changed, so an allocated vehicle can still be renamed etc.
            const changed = Object.fromEntries(
              Object.entries(body).filter(([key, value]) => {
                const before = key === "plate" ? current.plate_raw : current[key as keyof VehicleListItem];
                return key === "plate_confirmed" || value !== (before ?? null);
              }),
            );
            await tenantRequest(tenantId, `/v1/directory/vehicles/${current.id}`, "PATCH", changed);
          } else {
            await tenantRequest(tenantId, "/v1/directory/vehicles", "POST", body);
          }
          reload();
        }}
      >
        <Form.Item
          name="member_id"
          label="Chủ xe"
          rules={[{ required: true, message: "Chọn chủ xe" }]}
        >
          <Select showSearch={{ optionFilterProp: "label" }} options={members} />
        </Form.Item>
        <Space style={{ width: "100%" }} styles={{ item: { flex: 1 } }}>
          <Form.Item
            name="plate"
            label="Số xe"
            rules={[{ required: true, whitespace: true, message: "Nhập biển số" }]}
          >
            <Input placeholder="51A-123.45" maxLength={20} />
          </Form.Item>
          <Form.Item name="vehicle_type" label="Loại xe">
            <Select
              options={Object.entries(VEHICLE_TYPE_NAMES).map(([value, label]) => ({
                value,
                label,
              }))}
            />
          </Form.Item>
        </Space>
        <Form.Item name="brand_model" label="Loại nhãn hiệu xe">
          <Input placeholder="Honda Vision" maxLength={100} />
        </Form.Item>
        <Form.Item name="plate_confirmed" valuePropName="checked">
          <Checkbox>Biển số đúng nhưng khác định dạng thông thường (xe ngoại giao, quân đội…)</Checkbox>
        </Form.Item>
      </EditModal>
    </>
  );
}

export function DirectoryPage() {
  const [tenantId, setTenantId] = useDevTenant();
  return (
    <Space orientation="vertical" size="large" style={{ width: "100%" }}>
      <div>
        <Typography.Title level={2}>Công ty, thành viên và xe</Typography.Title>
        <Typography.Text type="secondary">
          Ngưng dùng thay cho xóa: dữ liệu cũ vẫn giữ cho lịch sử đậu xe và tính phí.
        </Typography.Text>
      </div>
      <Card>
        <TenantSelect value={tenantId} onChange={setTenantId} />
      </Card>
      <Card>
        <Tabs
          key={tenantId}
          items={[
            { key: "companies", label: "Công ty", children: <CompaniesTab tenantId={tenantId} /> },
            { key: "members", label: "Thành viên", children: <MembersTab tenantId={tenantId} /> },
            { key: "vehicles", label: "Xe", children: <VehiclesTab tenantId={tenantId} /> },
          ]}
        />
      </Card>
    </Space>
  );
}
