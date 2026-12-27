"use client";

import { formatPlate, isBicycle } from "@/lib/plate";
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
import { Fragment, type ReactNode, useCallback, useEffect, useId, useState } from "react";
import { Chip, ListCard, SectionHeader } from "@/components/ops";
import { useOpsCompany } from "@/components/ops-company";
import { tenantRequest, useDevTenant } from "@/features/dev-tenant";
import { VEHICLE_TYPE_NAMES, vehicleTypeName } from "@/features/parking/types";
import { ApiError, errorMessage } from "@/lib/api";
import { useRouter } from "next/navigation";
import { CompanyDetail, MemberDetail } from "./detail-panels";
import { ImportButton } from "@/features/imports/import-links";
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

  const reload = useCallback(() => {
    setLoading(true);
    void fetchRows();
  }, [fetchRows]);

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

/** The row whose detail is open, and a counter bumped after every change so it reloads. */
function useSelection(reload: () => void, initial: string | null = null) {
  const [selected, setSelected] = useState<string | null>(initial);
  const [version, setVersion] = useState(0);
  const refresh = useCallback(() => {
    reload();
    setVersion((v) => v + 1);
  }, [reload]);
  const rowProps = (row: Row) => ({
    onClick: (event: { target: EventTarget | null }) => {
      // Clicks on the Actions menu do not open the detail.
      if ((event.target as HTMLElement).closest("button, .ant-dropdown")) return;
      setSelected(row.id);
    },
    className: row.id === selected ? "directory-row-selected" : "directory-row",
  });
  return { selected, setSelected, version, refresh, rowProps };
}

/** The list, with the selected row's detail beside it (master and detail). */
function Split({ detail, children }: { detail: ReactNode; children: ReactNode }) {
  return (
    <div className={detail ? "directory-split directory-split-open" : "directory-split"}>
      <div className="directory-split-list">{children}</div>
      {detail}
    </div>
  );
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
 * DC-82: before a member gets an email on the blocked senders list, warn staff. True to
 * go on. The list is not changed: an active member's mail is never ignored, so staff
 * unblock in Settings > Blocked senders only to tidy up. A failed check never blocks.
 */
function useBlockedEmailCheck(tenantId: string) {
  const { modal } = App.useApp();
  return async (email: string): Promise<boolean> => {
    let blocked: { kind: "address" | "domain"; value: string } | null = null;
    try {
      blocked = await tenantRequest(
        tenantId,
        `/v1/requests/blocked-senders/match?email=${encodeURIComponent(email)}`,
      );
    } catch {
      return true;
    }
    if (!blocked) return true;
    const what = blocked.kind === "domain" ? `the domain @${blocked.value}` : "this address";
    return modal.confirm({
      title: "This email address is blocked",
      content: `Emails from ${what} are on the blocked senders list. Once ${email} belongs to an active member, their emails become requests again. Remove the entry in Settings > Blocked senders if it is no longer needed.`,
      okText: "Save anyway",
      cancelText: "Cancel",
    });
  };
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
  const formId = useId();
  const [saving, setSaving] = useState(false);
  return (
    <Modal
      title={title}
      open={open}
      okText="Save"
      cancelText="Cancel"
      confirmLoading={saving}
      // Save submits the form below through the HTML `form` attribute.
      okButtonProps={{ htmlType: "submit", form: formId }}
      onCancel={onClose}
      destroyOnHidden
    >
      {/* No shared form instance: each opening mounts a new form that starts from
          `initial`, so member B never shows member A's values (DC-60). Clearing a shared
          instance on close (`clearOnDestroy`) also wiped `initial` in the dev server,
          where React mounts twice: the Add member form from a request came up empty. */}
      <Form<T>
        id={formId}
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

/** A Vietnamese tax code: 10 digits, or 10 digits, a dash and 3 digits for a branch (#73). */
const TAX_CODE = /^\d{10}(-\d{3})?$/;

/** Backend `CompanySpacesHeld` (#73): counted as the lease-limit check counts them. */
type SpacesHeld = { car: number; scooter: number };

/** The limits lowered below what the company holds now, as sentences for the warning. */
function limitsBelowHeld(name: string, values: CompanyForm, held: SpacesHeld) {
  const lines: string[] = [];
  for (const [type, limit] of [
    ["car", values.car_space_limit],
    ["scooter", values.scooter_space_limit],
  ] as const) {
    const now = held[type];
    if (limit === null || limit === undefined || limit >= now) continue;
    lines.push(
      `${name} holds ${now} ${type} ${now === 1 ? "space" : "spaces"}; a limit of ${limit} refuses new ${type} spaces until it holds fewer.`,
    );
  }
  return lines;
}

/** "2 / 3" for cars / scooters; a dash where no limit is set. */
function spaceLimits(row: CompanyListItem) {
  const show = (limit: number | null) => (limit === null ? "–" : limit);
  if (row.car_space_limit === null && row.scooter_space_limit === null) return "No limit";
  const limits = `${show(row.car_space_limit)} / ${show(row.scooter_space_limit)}`;
  return row.space_limit_from_leases ? `${limits} (leases)` : limits;
}

function CompaniesTab({ tenantId }: { tenantId: string }) {
  const { rows, loading, reload, toolbar } = useDirectoryList<CompanyListItem>(
    tenantId,
    "companies",
  );
  const router = useRouter();
  const { selected, setSelected, version, refresh, rowProps } = useSelection(reload);
  const { deactivate, reactivate } = useRowActions(tenantId, "companies", refresh);
  const [editing, setEditing] = useState<CompanyListItem | "new" | null>(null);
  const { modal } = App.useApp();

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
        extra={<ImportButton kind="companies" />}
        onAdd={() => setEditing("new")}
      />
      <Split
        detail={
          selected && (
            <CompanyDetail
              key={selected}
              tenantId={tenantId}
              companyId={selected}
              version={version}
              onClose={() => setSelected(null)}
              onEdit={() => setEditing(rows.find((r) => r.id === selected) ?? null)}
              onOpenMember={(id) => router.push(`/admin/members?member=${id}`)}
            />
          )
        }
      >
        <ListCard title={`${rows.length} companies`} toolbar={toolbar}>
          <Table<CompanyListItem>
            rowKey="id"
            loading={loading}
            dataSource={rows}
            columns={columns}
            onRow={rowProps}
            scroll={{ x: 800 }}
            pagination={{ pageSize: 50, hideOnSinglePage: true }}
          />
        </ListCard>
      </Split>
      <EditModal<CompanyForm>
        title={current ? `Edit company · ${current.name}` : "Add company"}
        open={editing !== null}
        initial={current}
        onClose={() => setEditing(null)}
        onSubmit={async (values) => {
          const body = blanksToNull(values);
          if (current) {
            // #73: lowering a limit below what the company holds is allowed, but staff should know.
            const held = await tenantRequest<SpacesHeld>(
              tenantId,
              `/v1/parking/companies/${current.id}/spaces-held`,
            );
            const lines = limitsBelowHeld(current.name, body, held);
            if (
              lines.length &&
              !(await modal.confirm({
                title: "The new limit is below what the company holds",
                content: (
                  <>
                    {lines.map((line) => (
                      <p key={line}>{line}</p>
                    ))}
                    <p>Spaces it holds now are not changed.</p>
                  </>
                ),
                okText: "Save anyway",
                cancelText: "Back to the form",
              }))
            ) {
              return false;
            }
          }
          await (current
            ? tenantRequest(tenantId, `/v1/directory/companies/${current.id}`, "PATCH", body)
            : tenantRequest(tenantId, "/v1/directory/companies", "POST", body));
          refresh();
        }}
      >
        <Form.Item
          name="name"
          label="Company name"
          rules={[{ required: true, whitespace: true, message: "Enter the company name" }]}
        >
          <Input maxLength={200} />
        </Form.Item>
        <Form.Item
          name="tax_code"
          label="Tax code"
          rules={[
            {
              // A code saved before this check (#73) may stay as it is until it is changed.
              validator: async (_, value?: string | null) => {
                const code = value?.trim() ?? "";
                if (!code || code === (current?.tax_code ?? "") || TAX_CODE.test(code)) return;
                throw new Error("Enter 10 digits, or 10 digits, a dash and 3 digits for a branch (0312345678-001).");
              },
            },
          ]}
        >
          <Input maxLength={20} placeholder="0312345678" />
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
            <InputNumber
              min={0}
              max={10000}
              precision={0}
              placeholder="No limit"
              style={{ width: "100%" }}
              disabled={current?.space_limit_from_leases}
            />
          </Form.Item>
          <Form.Item name="scooter_space_limit" label="Scooter space limit">
            <InputNumber
              min={0}
              max={10000}
              precision={0}
              placeholder="No limit"
              style={{ width: "100%" }}
              disabled={current?.space_limit_from_leases}
            />
          </Form.Item>
        </Space>
        <Typography.Text type="secondary">
          {current?.space_limit_from_leases
            ? "From the company's room leases in Office spaces: the parking of its running leases, added up. Change the leases to change them."
            : "From the lease. A new parking space past the limit is refused. Leave empty for no limit."}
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
  // The company chosen in the Ops Hub sidebar.
  const companyId = useOpsCompany().company?.id;
  const { rows, loading, reload, toolbar } = useDirectoryList<MemberListItem>(
    tenantId,
    "members",
    companyId ? `company_id=${companyId}` : "",
  );
  const { selected, setSelected, version, refresh, rowProps } = useSelection(reload);
  const { deactivate, reactivate } = useRowActions(tenantId, "members", refresh);

  // Opened from a company's detail: /admin/members?member=<id>.
  useEffect(() => {
    const member = new URLSearchParams(window.location.search).get("member");
    if (member) setSelected(member);
  }, [setSelected]);
  const [editing, setEditing] = useState<MemberListItem | "new" | null>(null);

  const columns: TableColumnsType<MemberListItem> = [
    { title: "Name", dataIndex: "full_name", render: (name: string) => <strong style={{ fontWeight: 600 }}>{name}</strong> },
    { title: "Company", dataIndex: "company_name" },
    {
      title: "Email",
      dataIndex: "email",
      render: (email: string | null) =>
        email ?? <Typography.Text type="secondary">No email</Typography.Text>,
    },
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
        extra={<ImportButton kind="members" />}
        onAdd={() => setEditing("new")}
      />
      <Split
        detail={
          selected && (
            <MemberDetail
              key={selected}
              tenantId={tenantId}
              memberId={selected}
              version={version}
              onClose={() => setSelected(null)}
              onEdit={() => {
                const row = rows.find((r) => r.id === selected);
                if (row) setEditing(row);
                else
                  void tenantRequest<MemberListItem>(tenantId, `/v1/directory/members/${selected}`).then(setEditing);
              }}
            />
          )
        }
      >
        <ListCard
          title={`${rows.length} members`}
          toolbar={toolbar}
        >
          <Table<MemberListItem>
            rowKey="id"
            loading={loading}
            dataSource={rows}
            columns={columns}
            onRow={rowProps}
            scroll={{ x: 900 }}
            pagination={{ pageSize: 50, hideOnSinglePage: true }}
          />
        </ListCard>
      </Split>
      <MemberModal
        tenantId={tenantId}
        open={editing !== null}
        member={current}
        initial={{ company_id: companyId }}
        onClose={() => setEditing(null)}
        onSaved={refresh}
      />
    </>
  );
}

/**
 * Add or edit a member (`member` null: add). Also opened from a request whose sender is
 * unknown, with the sender's name and email filled in.
 */
export function MemberModal({
  tenantId,
  open,
  member: current,
  initial,
  onClose,
  onSaved,
}: {
  tenantId: string;
  open: boolean;
  member: MemberListItem | null;
  initial?: Partial<MemberForm>;
  onClose: () => void;
  onSaved: () => void;
}) {
  const confirmedSend = useConfirmedSend();
  const blockedOk = useBlockedEmailCheck(tenantId);
  const companies = useCompanyOptions(tenantId);
  return (
    <EditModal<MemberForm>
      title={current ? `Edit member · ${current.full_name}` : "Add member"}
      open={open}
      initial={current ?? { role: "member", is_company_contact: false, ...initial }}
      onClose={onClose}
      onSubmit={async (values) => {
        const body = blanksToNull(values);
        const email = typeof body.email === "string" ? body.email : null;
        if (email && email !== current?.email && !(await blockedOk(email))) return false;
        const saved = await confirmedSend((confirmed) =>
          current
            ? tenantRequest(tenantId, `/v1/directory/members/${current.id}`, "PATCH", {
                ...body,
                ...(confirmed && { confirm_no_administrator: true }),
              })
            : tenantRequest(tenantId, "/v1/directory/members", "POST", body),
        );
        if (!saved) return false;
        onSaved();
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
        extra="Without an email, emails from this person show as Unknown sender."
        rules={[{ type: "email", message: "Invalid email" }]}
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
  );
}

// Vehicles

type VehicleForm = {
  member_id: string;
  plate?: string;
  vehicle_type: VehicleListItem["vehicle_type"] | "bicycle";
  brand_model: string | null;
  plate_confirmed: boolean;
};

function VehiclesTab({ tenantId }: { tenantId: string }) {
  // The company chosen in the Ops Hub sidebar.
  const companyId = useOpsCompany().company?.id;
  const { rows, loading, reload, toolbar } = useDirectoryList<VehicleListItem>(
    tenantId,
    "vehicles",
    companyId ? `company_id=${companyId}` : "",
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
          <strong style={{ fontWeight: 600 }}>{formatPlate(plate)}</strong>
          {!row.plate_verified && <Chip tone="warn">Unusual plate format</Chip>}
        </Space>
      ),
    },
    {
      title: "Type",
      dataIndex: "vehicle_type",
      render: (type: VehicleListItem["vehicle_type"], row) => vehicleTypeName(type, row.plate),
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
          onDeactivate={() => deactivate(row, formatPlate(row.plate_raw))}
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
        lead="Cars, scooters and bicycles registered to members. A bicycle has no plate and uses a scooter space. Plates are checked against bookings at the gate."
        addLabel="Add vehicle"
        extra={<ImportButton kind="vehicles" />}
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
        title={current ? `Edit vehicle · ${formatPlate(current.plate_raw)}` : "Add vehicle"}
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
            await tenantRequest(
              tenantId,
              "/v1/directory/vehicles",
              "POST",
              values.vehicle_type === "bicycle"
                ? {
                    member_id: values.member_id,
                    vehicle_type: "scooter",
                    bicycle: true,
                    brand_model: body.brand_model,
                  }
                : body,
            );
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
        {/* A saved bicycle keeps its reference and type: only its owner and model change. */}
        {!(current && isBicycle(current.plate)) && (
          <Space style={{ width: "100%" }} styles={{ item: { flex: 1 } }}>
            <Form.Item name="vehicle_type" label="Type">
              <Select
                options={[
                  ...Object.entries(VEHICLE_TYPE_NAMES).map(([value, label]) => ({ value, label })),
                  ...(current ? [] : [{ value: "bicycle", label: "Bicycle (no plate)" }]),
                ]}
              />
            </Form.Item>
            <Form.Item noStyle dependencies={["vehicle_type"]}>
              {({ getFieldValue }) =>
                getFieldValue("vehicle_type") !== "bicycle" && (
                  <Form.Item
                    name="plate"
                    label="Plate"
                    rules={[{ required: true, whitespace: true, message: "Enter the plate" }]}
                  >
                    <Input placeholder="51A-123.45" maxLength={20} />
                  </Form.Item>
                )
              }
            </Form.Item>
          </Space>
        )}
        <Form.Item name="brand_model" label="Make and model">
          <Input placeholder="Honda Vision" maxLength={100} />
        </Form.Item>
        <Form.Item noStyle dependencies={["vehicle_type"]}>
          {({ getFieldValue }) =>
            getFieldValue("vehicle_type") !== "bicycle" &&
            !(current && isBicycle(current.plate)) && (
              <Form.Item name="plate_confirmed" valuePropName="checked">
                <Checkbox>The plate is correct but not in the usual format (diplomatic, military…)</Checkbox>
              </Form.Item>
            )
          }
        </Form.Item>
      </EditModal>
    </>
  );
}

export function DirectoryPage({ kind }: { kind: Kind }) {
  const [tenantId] = useDevTenant();
  return (
    <>
      <Fragment key={tenantId}>
        {kind === "companies" && <CompaniesTab tenantId={tenantId} />}
        {kind === "members" && <MembersTab tenantId={tenantId} />}
        {kind === "vehicles" && <VehiclesTab tenantId={tenantId} />}
      </Fragment>
    </>
  );
}
