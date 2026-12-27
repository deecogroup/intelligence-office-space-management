"use client";

import { formatPlate } from "@/lib/plate";
import { App, AutoComplete, Button, Form, Input, Space } from "antd";
import Link from "next/link";
import { type ReactNode, useCallback, useEffect, useState } from "react";
import { Chip } from "@/components/ops";
import { tenantRequest } from "@/features/dev-tenant";
import { formatVnd } from "@/features/billing/types";
import { floorHref, LEASE_STATUS_NAMES, type Lease } from "@/features/offices/types";
import { formatDate, vehicleTypeName } from "@/features/parking/types";
import { errorMessage } from "@/lib/api";
import type {
  CompanyEmail,
  CompanyProfile,
  MemberIdentity,
  MemberListItem,
  MemberProfile,
  VehicleListItem,
} from "./types";

/**
 * Detail panels beside the Companies and Members lists (#60, US-19). Lists are master and
 * detail (ui-guide.md): select a row, its detail opens beside the list. Staff also manage
 * a company's notice addresses and a member's other accounts here.
 */

const ROLE_NAMES = { administrator: "Company administrator", member: "Member" } as const;
const LANGUAGES = { vi: "Vietnamese", en: "English" } as const;
const CHANNELS = ["email", "zalo", "phone", "teams", "slack"];

function useProfile<T>(tenantId: string, path: string, version: number) {
  const { message } = App.useApp();
  const [profile, setProfile] = useState<T | null>(null);
  const load = useCallback(() => {
    tenantRequest<T>(tenantId, path)
      .then(setProfile)
      .catch((error) => message.error(errorMessage(error, "Could not load the details.")));
  }, [tenantId, path, message]);
  useEffect(load, [load, version]);
  return { profile, reload: load };
}

function useList<T>(tenantId: string, path: string, version: number) {
  const [rows, setRows] = useState<T[] | null>(null);
  useEffect(() => {
    tenantRequest<T[]>(tenantId, path)
      .then(setRows)
      .catch(() => setRows([]));
  }, [tenantId, path, version]);
  return rows;
}

/** Asks for a reason, then removes the row. */
function useRemove(onDone: () => void) {
  const { message, modal } = App.useApp();
  return (title: string, send: (reason: string) => Promise<unknown>) => {
    let reason = "";
    modal.confirm({
      title,
      content: (
        <Input.TextArea
          autoFocus
          rows={2}
          maxLength={200}
          placeholder="Reason (required)"
          onChange={(e) => (reason = e.target.value)}
        />
      ),
      okText: "Remove",
      okButtonProps: { danger: true },
      cancelText: "Cancel",
      onOk: async () => {
        if (!reason.trim()) {
          message.warning("Enter a reason for removing.");
          throw new Error("reason required");
        }
        try {
          await send(reason);
          message.success("Removed.");
          onDone();
        } catch (error) {
          message.error(errorMessage(error, "Could not remove."));
        }
      },
    });
  };
}

function DetailShell({
  title,
  chips,
  onClose,
  onEdit,
  children,
}: {
  title: ReactNode;
  chips: ReactNode;
  onClose: () => void;
  onEdit?: () => void;
  children: ReactNode;
}) {
  return (
    <aside className="list-card directory-detail" aria-label="Details">
      <div className="list-card-head">
        <span className="directory-detail-title">
          <span>{title}</span>
          {chips}
        </span>
        <Space size={6}>
          {onEdit && (
            <Button size="small" onClick={onEdit}>
              Edit
            </Button>
          )}
          <Button size="small" type="text" aria-label="Close details" onClick={onClose}>
            ✕
          </Button>
        </Space>
      </div>
      <div className="directory-detail-body">{children}</div>
    </aside>
  );
}

function Facts({ items }: { items: [string, ReactNode][] }) {
  return (
    <dl className="directory-facts">
      {items.map(([label, value]) => (
        <div key={label}>
          <dt>{label}</dt>
          <dd>{value === null || value === undefined || value === "" ? <span className="ops-note">—</span> : value}</dd>
        </div>
      ))}
    </dl>
  );
}

function Section({ title, extra, children }: { title: string; extra?: ReactNode; children: ReactNode }) {
  return (
    <section className="directory-detail-section">
      <h3>
        <span>{title}</span>
        {extra}
      </h3>
      {children}
    </section>
  );
}

function StatusChip({ active, reason }: { active: boolean; reason?: string | null }) {
  return active ? (
    <Chip tone="active">Active</Chip>
  ) : (
    <Chip tone="inactive" title={reason ?? undefined}>
      Deactivated
    </Chip>
  );
}

function RemovedNote({ row }: { row: { status: string; deactivated_reason: string | null } }) {
  if (row.status === "active") return null;
  return (
    <small className="ops-note directory-removed">
      Removed{row.deactivated_reason ? `: ${row.deactivated_reason}` : ""}
    </small>
  );
}

// Company

export function CompanyDetail({
  tenantId,
  companyId,
  version,
  onClose,
  onEdit,
  onOpenMember,
}: {
  tenantId: string;
  companyId: string;
  /** Bumped by the list after a change, so the panel loads again. */
  version: number;
  onClose: () => void;
  onEdit: () => void;
  onOpenMember: (memberId: string) => void;
}) {
  const { profile: company, reload } = useProfile<CompanyProfile>(
    tenantId,
    `/v1/directory/companies/${companyId}`,
    version,
  );
  const members = useList<MemberListItem>(
    tenantId,
    `/v1/directory/members?company_id=${companyId}`,
    version,
  );
  if (!company) return <DetailShell title="Loading…" chips={null} onClose={onClose}>{null}</DetailShell>;
  const limit = (n: number | null) => (n === null ? "No limit" : n);
  // Only the company's administrators: the full member list lives on the Members tab.
  const admins = members?.filter((m) => m.role === "administrator") ?? null;
  return (
    <DetailShell
      title={company.name}
      chips={<StatusChip active={company.is_active} reason={company.deactivated_reason} />}
      onClose={onClose}
      onEdit={company.is_active ? onEdit : undefined}
    >
      <Facts
        items={[
          ["Tax code", company.tax_code],
          ["Billing address", company.billing_address],
          ["Floor / office", company.unit],
          ["Phone", company.phone],
          ["Notice language", company.language ? LANGUAGES[company.language] : "Vietnamese (default)"],
          [
            "Space limit",
            `Cars ${limit(company.car_space_limit)} · Scooters ${limit(company.scooter_space_limit)}${
              company.space_limit_from_leases ? " (from room leases)" : ""
            }`,
          ],
        ]}
      />
      <NoticeEmails tenantId={tenantId} company={company} onChanged={reload} />
      <RoomLeases tenantId={tenantId} companyId={company.id} version={version} />
      <Section title={admins === null ? "Company administrators" : `Company administrators · ${admins.length}`}>
        {admins === null ? (
          <span className="ops-note">Loading…</span>
        ) : admins.length === 0 ? (
          <span className="ops-note">No active administrator.</span>
        ) : (
          <ul className="directory-rows">
            {admins.map((m) => (
              <li key={m.id}>
                <Button type="link" size="small" className="directory-link" onClick={() => onOpenMember(m.id)}>
                  {m.full_name}
                </Button>
                <span className="ops-note">
                  {m.email ?? "No email"} · {m.phone ?? "No phone"}
                </span>
              </li>
            ))}
          </ul>
        )}
      </Section>
    </DetailShell>
  );
}

/** DC-77: the company's room leases in Office spaces, newest first. */
function RoomLeases({ tenantId, companyId, version }: { tenantId: string; companyId: string; version: number }) {
  const leases = useList<Lease>(tenantId, `/v1/offices/leases?company_id=${companyId}`, version);
  const shown = (leases ?? []).filter((l) => l.status !== "voided");
  return (
    <Section title={`Room leases · ${shown.length}`}>
      {leases === null ? (
        <span className="ops-note">Loading…</span>
      ) : shown.length === 0 ? (
        <span className="ops-note">No room leases.</span>
      ) : (
        <ul className="directory-rows">
          {shown.map((l) => (
            <li key={l.id}>
              <Link href={floorHref(l.floor_id)} className="directory-link">
                {l.floor_name} · {l.room_name}
              </Link>
              <span className="ops-note">
                {LEASE_STATUS_NAMES[l.status]} · {l.seats != null ? `${l.seats} seats` : "whole room"} · {formatDate(l.start_date)} –{" "}
                {l.end_date ? formatDate(l.end_date) : "no end"} · {formatVnd(l.monthly_fee)} a month
              </span>
            </li>
          ))}
        </ul>
      )}
    </Section>
  );
}

function NoticeEmails({
  tenantId,
  company,
  onChanged,
}: {
  tenantId: string;
  company: CompanyProfile;
  onChanged: () => void;
}) {
  const { message } = App.useApp();
  const [adding, setAdding] = useState(false);
  const [form] = Form.useForm<{ email: string; label?: string }>();
  const remove = useRemove(onChanged);
  const base = `/v1/directory/companies/${company.id}/emails`;
  return (
    <Section
      title="Notice emails"
      extra={
        company.is_active && !adding ? (
          <Button size="small" onClick={() => setAdding(true)}>
            Add email
          </Button>
        ) : null
      }
    >
      <p className="ops-note directory-hint">Where payment notices are sent. They never match a sender.</p>
      {company.emails.length === 0 && !adding && <span className="ops-note">No notice email yet.</span>}
      <ul className="directory-rows">
        {company.emails.map((e: CompanyEmail) => (
          <li key={e.id} className={e.status === "removed" ? "directory-row-removed" : undefined}>
            <span>
              <strong>{e.email}</strong>
              {e.label && <span className="ops-note"> · {e.label}</span>}
              <RemovedNote row={e} />
            </span>
            {e.status === "active" && (
              <Button
                size="small"
                type="text"
                danger
                onClick={() =>
                  remove(`Remove ${e.email}?`, (reason) =>
                    tenantRequest(tenantId, `${base}/${e.id}/remove`, "POST", { reason }),
                  )
                }
              >
                Remove
              </Button>
            )}
          </li>
        ))}
      </ul>
      {adding && (
        <Form
          form={form}
          layout="vertical"
          className="directory-inline-form"
          onFinish={async (values) => {
            try {
              await tenantRequest(tenantId, base, "POST", { email: values.email, label: values.label || null });
              message.success("Email added.");
              form.resetFields();
              setAdding(false);
              onChanged();
            } catch (error) {
              message.error(errorMessage(error, "Could not add the email."));
            }
          }}
        >
          <Form.Item
            name="email"
            label="Email"
            rules={[{ required: true, type: "email", message: "Enter a valid email" }]}
          >
            <Input maxLength={254} autoFocus />
          </Form.Item>
          <Form.Item name="label" label="Who it reaches">
            <Input maxLength={100} placeholder="Accounting" />
          </Form.Item>
          <Space>
            <Button type="primary" htmlType="submit">
              Add
            </Button>
            <Button onClick={() => setAdding(false)}>Cancel</Button>
          </Space>
        </Form>
      )}
    </Section>
  );
}

// Member

export function MemberDetail({
  tenantId,
  memberId,
  version,
  onClose,
  onEdit,
}: {
  tenantId: string;
  memberId: string;
  version: number;
  onClose: () => void;
  onEdit: () => void;
}) {
  const { profile: member, reload } = useProfile<MemberProfile>(
    tenantId,
    `/v1/directory/members/${memberId}`,
    version,
  );
  const vehicles = useList<VehicleListItem>(
    tenantId,
    `/v1/directory/vehicles?member_id=${memberId}&include_inactive=true`,
    version,
  );
  if (!member) return <DetailShell title="Loading…" chips={null} onClose={onClose}>{null}</DetailShell>;
  return (
    <DetailShell
      title={member.full_name}
      chips={
        <>
          <StatusChip active={member.is_active} reason={member.deactivated_reason} />
          {member.is_company_contact && <Chip tone="info">Contact</Chip>}
        </>
      }
      onClose={onClose}
      onEdit={member.is_active ? onEdit : undefined}
    >
      <Facts
        items={[
          ["Company", member.company_name],
          ["Email", member.email ?? <span className="ops-note">No email: emails from this person show as Unknown sender</span>],
          ["Phone", member.phone],
          ["Role", ROLE_NAMES[member.role]],
          ["Job title", member.job_title],
          ["Language", member.language ? LANGUAGES[member.language] : null],
        ]}
      />
      <Section title={`Vehicles · ${member.vehicle_count}`}>
        {vehicles === null ? (
          <span className="ops-note">Loading…</span>
        ) : vehicles.length === 0 ? (
          <span className="ops-note">No vehicles.</span>
        ) : (
          <ul className="directory-rows">
            {vehicles.map((v) => (
              <li key={v.id} className={v.is_active ? undefined : "directory-row-removed"}>
                <span>
                  <strong>{formatPlate(v.plate_raw)}</strong>
                  <span className="ops-note">
                    {" "}
                    · {vehicleTypeName(v.vehicle_type, v.plate)}
                    {v.brand_model ? ` · ${v.brand_model}` : ""}
                  </span>
                  {!v.is_active && (
                    <small className="ops-note directory-removed">
                      Deactivated{v.deactivated_reason ? `: ${v.deactivated_reason}` : ""}
                    </small>
                  )}
                </span>
              </li>
            ))}
          </ul>
        )}
      </Section>
      <Identities tenantId={tenantId} member={member} onChanged={reload} />
    </DetailShell>
  );
}

function Identities({
  tenantId,
  member,
  onChanged,
}: {
  tenantId: string;
  member: MemberProfile;
  onChanged: () => void;
}) {
  const { message } = App.useApp();
  const [adding, setAdding] = useState(false);
  const [form] = Form.useForm<{ channel: string; external_id: string; display_name?: string }>();
  const remove = useRemove(onChanged);
  const base = `/v1/directory/members/${member.id}/identities`;
  return (
    <Section
      title="Other accounts"
      extra={
        member.is_active && !adding ? (
          <Button size="small" onClick={() => setAdding(true)}>
            Link account
          </Button>
        ) : null
      }
    >
      <p className="ops-note directory-hint">
        Other addresses this person writes from, such as a second email or Zalo. Messages from them are matched to this
        member.
      </p>
      {member.identities.length === 0 && !adding && <span className="ops-note">None linked.</span>}
      <ul className="directory-rows">
        {member.identities.map((i: MemberIdentity) => (
          <li key={i.id} className={i.status === "removed" ? "directory-row-removed" : undefined}>
            <span>
              <Chip tone="inactive">{i.channel}</Chip> <strong>{i.external_id}</strong>
              {i.display_name && <span className="ops-note"> · {i.display_name}</span>}
              <RemovedNote row={i} />
            </span>
            {i.status === "active" && (
              <Button
                size="small"
                type="text"
                danger
                onClick={() =>
                  remove(`Unlink ${i.external_id}?`, (reason) =>
                    tenantRequest(tenantId, `${base}/${i.id}/remove`, "POST", { reason }),
                  )
                }
              >
                Unlink
              </Button>
            )}
          </li>
        ))}
      </ul>
      {adding && (
        <Form
          form={form}
          layout="vertical"
          className="directory-inline-form"
          initialValues={{ channel: "email" }}
          onFinish={async (values) => {
            try {
              await tenantRequest(tenantId, base, "POST", {
                channel: values.channel,
                external_id: values.external_id,
                display_name: values.display_name || null,
              });
              message.success("Account linked.");
              form.resetFields();
              setAdding(false);
              onChanged();
            } catch (error) {
              message.error(errorMessage(error, "Could not link the account."));
            }
          }}
        >
          <Space style={{ width: "100%" }} styles={{ item: { flex: 1 } }} align="start">
            <Form.Item
              name="channel"
              label="Channel"
              rules={[{ required: true, pattern: /^\s*[a-zA-Z][a-zA-Z0-9_]{1,29}\s*$/, message: "Letters, digits or _" }]}
            >
              <AutoComplete options={CHANNELS.map((value) => ({ value }))} />
            </Form.Item>
            <Form.Item
              name="external_id"
              label="Address or id"
              rules={[{ required: true, whitespace: true, message: "Enter the address or id" }]}
            >
              <Input maxLength={200} autoFocus />
            </Form.Item>
          </Space>
          <Form.Item name="display_name" label="Name shown on that channel">
            <Input maxLength={200} />
          </Form.Item>
          <Space>
            <Button type="primary" htmlType="submit">
              Link
            </Button>
            <Button onClick={() => setAdding(false)}>Cancel</Button>
          </Space>
        </Form>
      )}
    </Section>
  );
}
