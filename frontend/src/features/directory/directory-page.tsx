"use client";

import {
  App,
  Button,
  Checkbox,
  Dropdown,
  Form,
  Input,
  InputNumber,
  Modal,
  Select,
  Space,
  Switch,
  Table,
  Typography,
} from "antd";
import type { TableColumnsType } from "antd";
import { type ReactNode, useCallback, useEffect, useState } from "react";
import { Chip, ListCard, SectionHeader } from "@/components/ops";
import { TenantSelect, tenantRequest, useDevTenant } from "@/features/dev-tenant";
import { VEHICLE_TYPE_NAMES } from "@/features/parking/types";
import { ApiError, errorMessage } from "@/lib/api";
import type { CompanyListItem, MemberListItem, VehicleListItem } from "./types";

type Kind = "companies" | "members" | "vehicles";
type Row = CompanyListItem | MemberListItem | VehicleListItem;

const NAMES: Record<Kind, string> = { companies: "company", members: "member", vehicles: "vehicle" };

const ROLE_NAMES = { administrator: "Company administrator", member: "Member" } as const;

function StatusTag({ row }: { row: Row }) {
  return row.is_active ? (
    <Chip tone="active">Active</Chip>
  ) : (
    <Chip tone="inactive" title={row.deactivated_reason ?? undefined}>
      Deactivated
    </Chip>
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
      .catch(() => message.error(`Could not load the ${NAMES[kind]} list.`))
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
        placeholder="Search"
        style={{ width: 280 }}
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
        <span style={{ color: "#5A6B7A", fontSize: 13 }}>Show deactivated</span>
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
              { key: "edit", label: "Edit" },
              { key: "deactivate", label: "Deactivate", danger: true },
            ]
          : [{ key: "reactivate", label: "Reactivate" }],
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
      <Button size="small">Actions ▾</Button>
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
        title: "This company will have no administrator",
        content: error.detail,
        okText: "Continue anyway",
        okButtonProps: { danger: true },
        cancelText: "Cancel",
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
      okText="Save"
      cancelText="Cancel"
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
            message.success("Saved.");
            onClose();
          } catch (error) {
            message.error(errorMessage(error, "Could not save. Please try again."));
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
      title: `Deactivate ${NAMES[kind]} "${label}"?`,
      content: (
        <Input.TextArea
          autoFocus
          rows={2}
          maxLength={200}
          placeholder="Reason (required)"
          onChange={(e) => (reason = e.target.value)}
        />
      ),
      okText: "Deactivate",
      okButtonProps: { danger: true },
      cancelText: "Cancel",
      onOk: async () => {
        if (!reason.trim()) {
          message.warning("Enter a reason for deactivating.");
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
          message.success("Deactivated.");
          reload();
        } catch (error) {
          message.error(errorMessage(error, "Could not deactivate."));
        }
      },
    });
  }

  async function reactivate(row: Row) {
    try {
      await tenantRequest(tenantId, `/v1/directory/${kind}/${row.id}/reactivate`, "POST");
      message.success("Reactivated.");
      reload();
    } catch (error) {
      message.error(errorMessage(error, "Could not reactivate."));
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
  | "name"
  | "tax_code"
  | "billing_address"
  | "phone"
  | "unit"
  | "language"
  | "car_space_limit"
  | "scooter_space_limit"
>;

/** "2 / 3" for cars / scooters; a dash where no limit is set. */
function spaceLimits(row: CompanyListItem) {
  const show = (limit: number | null) => (limit === null ? "–" : limit);
  if (row.car_space_limit === null && row.scooter_space_limit === null) return "No limit";
  return `${show(row.car_space_limit)} / ${show(row.scooter_space_limit)}`;
}

function CompaniesTab({ tenantId }: { tenantId: string }) {
  const { rows, loading, reload, toolbar } = useDirectoryList<CompanyListItem>(
    tenantId,
    "companies",
  );
  const { deactivate, reactivate } = useRowActions(tenantId, "companies", reload);
  const [editing, setEditing] = useState<CompanyListItem | "new" | null>(null);

  const columns: TableColumnsType<CompanyListItem> = [
    { title: "Company", dataIndex: "name", render: (name: string) => <strong style={{ fontWeight: 600 }}>{name}</strong> },
    { title: "Tax code", dataIndex: "tax_code" },
    { title: "Floor / office", dataIndex: "unit" },
    { title: "Phone", dataIndex: "phone" },
    { title: "Members", dataIndex: "member_count", align: "center" },
    { title: "Vehicles", dataIndex: "vehicle_count", align: "center" },
    {
      title: "Space limit (cars / scooters)",
      key: "space_limits",
      align: "center",
      render: (_, row) => spaceLimits(row),
    },
    { title: "Status", key: "status", render: (_, row) => <StatusTag row={row} /> },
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
      <SectionHeader
        title="Customer companies"
        lead="The tenants in the building. Deactivating keeps their history for parking and billing."
        addLabel="Add company"
        onAdd={() => setEditing("new")}
      />
      <ListCard title={`${rows.length} companies`} toolbar={toolbar}>
        <Table<CompanyListItem>
          rowKey="id"
          loading={loading}
          dataSource={rows}
          columns={columns}
          scroll={{ x: 800 }}
          pagination={{ pageSize: 50, hideOnSinglePage: true }}
        />
      </ListCard>
      <EditModal<CompanyForm>
        title={current ? `Edit company · ${current.name}` : "Add company"}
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
          label="Company name"
          rules={[{ required: true, whitespace: true, message: "Enter the company name" }]}
        >
          <Input maxLength={200} />
        </Form.Item>
        <Form.Item name="tax_code" label="Tax code">
          <Input maxLength={20} />
        </Form.Item>
        <Form.Item name="billing_address" label="Billing address">
          <Input maxLength={200} />
        </Form.Item>
        <Space style={{ width: "100%" }} styles={{ item: { flex: 1 } }}>
          <Form.Item name="unit" label="Floor / office">
            <Input maxLength={50} />
          </Form.Item>
          <Form.Item name="phone" label="Phone">
            <Input maxLength={20} />
          </Form.Item>
        </Space>
        <Form.Item name="language" label="Notice language">
          <Select
            allowClear
            placeholder="Vietnamese (default)"
            options={[
              { value: "vi", label: "Vietnamese" },
              { value: "en", label: "English" },
            ]}
          />
        </Form.Item>
        <Space style={{ width: "100%" }} styles={{ item: { flex: 1 } }}>
          <Form.Item name="car_space_limit" label="Car space limit">
            <InputNumber min={0} max={10000} precision={0} placeholder="No limit" style={{ width: "100%" }} />
          </Form.Item>
          <Form.Item name="scooter_space_limit" label="Scooter space limit">
            <InputNumber min={0} max={10000} precision={0} placeholder="No limit" style={{ width: "100%" }} />
          </Form.Item>
        </Space>
        <Typography.Text type="secondary">
          From the lease. A new parking space past the limit is refused. Leave empty for no limit.
        </Typography.Text>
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
    { title: "Name", dataIndex: "full_name", render: (name: string) => <strong style={{ fontWeight: 600 }}>{name}</strong> },
    { title: "Company", dataIndex: "company_name" },
    { title: "Email", dataIndex: "email" },
    { title: "Phone", dataIndex: "phone" },
    {
      title: "Role",
      dataIndex: "role",
      render: (role: MemberListItem["role"], row) => (
        <Space size={4} wrap>
          <span>{ROLE_NAMES[role] ?? role}</span>
          {row.is_company_contact && <Chip tone="info">Contact</Chip>}
        </Space>
      ),
    },
    { title: "Vehicles", dataIndex: "vehicle_count", align: "center" },
    { title: "Status", key: "status", render: (_, row) => <StatusTag row={row} /> },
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
      <SectionHeader
        title="Members"
        lead="People working at customer companies. Their email address is how the AI recognises who wrote in."
        addLabel="Add member"
        onAdd={() => setEditing("new")}
      />
      <ListCard
        title={`${rows.length} members`}
        toolbar={
          <Space wrap>
            <Select
              aria-label="Filter by company"
              allowClear
              placeholder="All companies"
              style={{ width: 220 }}
              value={companyId}
              onChange={setCompanyId}
              options={companies}
            />
            {toolbar}
          </Space>
        }
      >
        <Table<MemberListItem>
          rowKey="id"
          loading={loading}
          dataSource={rows}
          columns={columns}
          scroll={{ x: 900 }}
          pagination={{ pageSize: 50, hideOnSinglePage: true }}
        />
      </ListCard>
      <EditModal<MemberForm>
        title={current ? `Edit member · ${current.full_name}` : "Add member"}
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
          label="Company"
          rules={[{ required: true, message: "Choose a company" }]}
          extra={current ? "Changing the company also moves the vehicles of this member to the new company." : undefined}
        >
          <Select showSearch={{ optionFilterProp: "label" }} options={companies} />
        </Form.Item>
        <Form.Item
          name="full_name"
          label="Full name"
          rules={[{ required: true, whitespace: true, message: "Enter the full name" }]}
        >
          <Input maxLength={120} />
        </Form.Item>
        <Form.Item
          name="email"
          label="Email"
          rules={[
            { required: true, message: "Enter an email" },
            { type: "email", message: "Invalid email" },
          ]}
        >
          <Input maxLength={254} />
        </Form.Item>
        <Space style={{ width: "100%" }} styles={{ item: { flex: 1 } }}>
          <Form.Item name="phone" label="Phone">
            <Input maxLength={20} />
          </Form.Item>
          <Form.Item name="job_title" label="Job title">
            <Input maxLength={100} />
          </Form.Item>
        </Space>
        <Form.Item name="role" label="Role">
          <Select
            options={Object.entries(ROLE_NAMES).map(([value, label]) => ({ value, label }))}
          />
        </Form.Item>
        <Form.Item name="is_company_contact" valuePropName="checked">
          <Checkbox>Company contact person</Checkbox>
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
      title: "Plate",
      dataIndex: "plate_raw",
      render: (plate: string, row) => (
        <Space size={4}>
          <strong style={{ fontWeight: 600 }}>{plate}</strong>
          {!row.plate_verified && <Chip tone="warn">Unusual plate format</Chip>}
        </Space>
      ),
    },
    {
      title: "Type",
      dataIndex: "vehicle_type",
      render: (type: VehicleListItem["vehicle_type"]) => VEHICLE_TYPE_NAMES[type],
    },
    { title: "Make and model", dataIndex: "brand_model" },
    { title: "Owner", dataIndex: "member_name" },
    { title: "Company", dataIndex: "company_name" },
    { title: "Status", key: "status", render: (_, row) => <StatusTag row={row} /> },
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
      <SectionHeader
        title="Vehicles"
        lead="Cars and scooters registered to members. Plates are checked against bookings at the gate."
        addLabel="Add vehicle"
        onAdd={() => setEditing("new")}
      />
      <ListCard title={`${rows.length} vehicles`} toolbar={toolbar}>
        <Table<VehicleListItem>
          rowKey="id"
          loading={loading}
          dataSource={rows}
          columns={columns}
          scroll={{ x: 900 }}
          pagination={{ pageSize: 50, hideOnSinglePage: true }}
        />
      </ListCard>
      <EditModal<VehicleForm>
        title={current ? `Edit vehicle · ${current.plate_raw}` : "Add vehicle"}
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
          label="Owner"
          rules={[{ required: true, message: "Choose the owner" }]}
        >
          <Select showSearch={{ optionFilterProp: "label" }} options={members} />
        </Form.Item>
        <Space style={{ width: "100%" }} styles={{ item: { flex: 1 } }}>
          <Form.Item
            name="plate"
            label="Plate"
            rules={[{ required: true, whitespace: true, message: "Enter the plate" }]}
          >
            <Input placeholder="51A-123.45" maxLength={20} />
          </Form.Item>
          <Form.Item name="vehicle_type" label="Type">
            <Select
              options={Object.entries(VEHICLE_TYPE_NAMES).map(([value, label]) => ({
                value,
                label,
              }))}
            />
          </Form.Item>
        </Space>
        <Form.Item name="brand_model" label="Make and model">
          <Input placeholder="Honda Vision" maxLength={100} />
        </Form.Item>
        <Form.Item name="plate_confirmed" valuePropName="checked">
          <Checkbox>The plate is correct but not in the usual format (diplomatic, military…)</Checkbox>
        </Form.Item>
      </EditModal>
    </>
  );
}

const SECTIONS = [
  { key: "companies", label: "Companies" },
  { key: "members", label: "Members" },
  { key: "vehicles", label: "Vehicles" },
] as const;

export function DirectoryPage() {
  const [tenantId, setTenantId] = useDevTenant();
  const [section, setSection] = useState<Kind>("companies");
  return (
    <div className="admin-layout">
      <aside aria-label="Directory sections" className="admin-side">
        <span className="admin-side-label">Customers</span>
        {SECTIONS.map(({ key, label }) => (
          <button key={key} type="button" aria-pressed={section === key} onClick={() => setSection(key)}>
            {label}
          </button>
        ))}
        <div className="admin-side-tenant">
          <TenantSelect value={tenantId} onChange={setTenantId} />
        </div>
      </aside>
      <div className="admin-main" key={`${tenantId}-${section}`}>
        {section === "companies" && <CompaniesTab tenantId={tenantId} />}
        {section === "members" && <MembersTab tenantId={tenantId} />}
        {section === "vehicles" && <VehiclesTab tenantId={tenantId} />}
      </div>
    </div>
  );
}
