"use client";

import { Alert, App, Button, Drawer, Empty, Form, Input, InputNumber, Modal, Select, Table } from "antd";
import type { TableColumnsType } from "antd";
import { useCallback, useEffect, useState } from "react";
import { Chip } from "@/components/ops";
import { formatVnd } from "@/features/billing/types";
import { tenantRequest } from "@/features/dev-tenant";
import { formatDate, localToday } from "@/features/parking/types";
import { errorMessage } from "@/lib/api";
import { LEASE_STATUS_NAMES, type Lease, type LeaseQuote, type LeaseStatus, plural, type Room } from "./types";

const STATUS_TONE: Record<LeaseStatus, "active" | "info" | "inactive" | "warn"> = {
  running: "active",
  upcoming: "info",
  ended: "inactive",
  voided: "warn",
};

const vndInput = {
  precision: 0,
  min: 0,
  step: 1_000_000,
  style: { width: "100%" },
  formatter: (v: number | string | undefined) => (v === undefined || v === "" ? "" : Number(v).toLocaleString("en-US")),
  parser: (v: string | undefined) => Math.round(Number((v ?? "").replace(/,/g, "")) || 0),
};

/**
 * DC-77: a room's leases, and a new one. A private office goes to one company at a time; a
 * cowork room is leased by seats to several. Fees and the deposit come from the API (copied
 * from the room when the lease is made); the server checks seats and parking on every day of
 * the lease and refuses an overbooking with the day it happens.
 */
export function LeasesDrawer({
  tenantId,
  room,
  open,
  onClose,
  onChanged,
}: {
  tenantId: string;
  room: Room;
  open: boolean;
  onClose: () => void;
  /** After any change, so the rooms table shows today's occupancy again. */
  onChanged: () => void;
}) {
  const { message, modal } = App.useApp();
  const [leases, setLeases] = useState<Lease[] | null>(null);
  const [adding, setAdding] = useState(false);
  const [editing, setEditing] = useState<{ lease: Lease; what: "end" | "deposit" } | null>(null);

  const load = useCallback(() => {
    return tenantRequest<Lease[]>(tenantId, `/v1/offices/rooms/${room.id}/leases`)
      .then(setLeases)
      .catch(() => message.error("Could not load the leases."));
  }, [tenantId, room.id, message]);

  useEffect(() => {
    if (open) void load();
  }, [open, load]);

  function changed() {
    void load();
    onChanged();
  }

  function voidLease(lease: Lease) {
    let reason = "";
    modal.confirm({
      title: `Void the lease of ${lease.company_name}?`,
      content: (
        <div>
          <p>Use this for a lease made by mistake. It has not started, so nothing was billed. It stays in the list as voided.</p>
          <Input.TextArea
            rows={2}
            maxLength={500}
            placeholder="Why is it voided?"
            aria-label="Why is it voided?"
            onChange={(e) => (reason = e.target.value)}
          />
        </div>
      ),
      okText: "Void lease",
      okButtonProps: { danger: true },
      cancelText: "Cancel",
      onOk: async () => {
        try {
          await tenantRequest(tenantId, `/v1/offices/leases/${lease.id}/void`, "POST", { reason });
          message.success("Lease voided.");
          changed();
        } catch (error) {
          message.error(errorMessage(error, "Could not void the lease."));
          throw error;
        }
      },
    });
  }

  const columns: TableColumnsType<Lease> = [
    {
      title: "Company",
      dataIndex: "company_name",
      render: (name: string, l) => (
        <>
          <strong>{name}</strong>
          {l.notes && <div className="ops-note">{l.notes}</div>}
          {l.voided_reason && <div className="ops-note">Voided: {l.voided_reason}</div>}
        </>
      ),
    },
    {
      title: "Dates",
      key: "dates",
      width: 190,
      render: (_, l) => `${formatDate(l.start_date)} – ${l.end_date ? formatDate(l.end_date) : "no end set"}`,
    },
    {
      title: "Takes",
      key: "takes",
      width: 150,
      render: (_, l) => (
        <>
          {l.seats != null ? plural(l.seats, "seat") : "Whole room"}
          <div className="ops-note">
            {l.car_parking} car · {l.scooter_parking} scooter
          </div>
        </>
      ),
    },
    {
      title: "A month",
      key: "fee",
      width: 160,
      align: "right",
      render: (_, l) => (
        <>
          {formatVnd(l.monthly_fee)}
          {l.service_fee != null && <div className="ops-note">+ {formatVnd(l.service_fee)} service</div>}
        </>
      ),
    },
    {
      title: "Deposit",
      key: "deposit",
      width: 170,
      render: (_, l) => (
        <>
          {formatVnd(l.deposit)}
          <div className="ops-note">
            {l.deposit_returned_on
              ? `Returned ${formatDate(l.deposit_returned_on)}`
              : l.deposit_received_on
                ? `Received ${formatDate(l.deposit_received_on)}`
                : l.deposit > 0 && l.status !== "voided"
                  ? "Not received yet"
                  : ""}
          </div>
        </>
      ),
    },
    {
      title: "Status",
      dataIndex: "status",
      width: 100,
      render: (s: LeaseStatus) => <Chip tone={STATUS_TONE[s]}>{LEASE_STATUS_NAMES[s]}</Chip>,
    },
    {
      title: "",
      key: "actions",
      width: 260,
      render: (_, l) =>
        l.status === "voided" ? null : (
          <div className="plan-toolbar">
            <Button size="small" onClick={() => setEditing({ lease: l, what: "end" })}>
              Last day
            </Button>
            <Button size="small" onClick={() => setEditing({ lease: l, what: "deposit" })}>
              Deposit
            </Button>
            {l.status === "upcoming" && (
              <Button size="small" danger onClick={() => voidLease(l)}>
                Void
              </Button>
            )}
          </div>
        ),
    },
  ];

  return (
    <Drawer title={`Leases of ${room.name}`} open={open} onClose={onClose} size={1000} destroyOnHidden>
      <p className="ops-note spaces-drawer-lead">
        {room.kind === "cowork"
          ? `Cowork, ${plural(room.max_seats, "seat")} at ${formatVnd(room.monthly_fee)} a seat a month, ${room.car_parking} car and ${room.scooter_parking} scooter spaces shared by its leases.`
          : `Private office, leased whole to one company at ${formatVnd(room.monthly_fee)} a month, with ${room.car_parking} car and ${room.scooter_parking} scooter spaces.`}{" "}
        A company&apos;s parking limit in Customer companies is the sum of its running leases&apos; spaces.
      </p>
      {room.status !== "active" && (
        <Alert type="warning" showIcon className="plan-alert" title="This room is inactive, so it cannot be leased." />
      )}
      <div className="list-card plan-card">
        <div className="list-card-head">
          <span>{leases ? plural(leases.length, "lease") : "Leases"}</span>
          {!adding && room.status === "active" && (
            <Button type="primary" onClick={() => setAdding(true)}>
              New lease
            </Button>
          )}
        </div>
        {adding && (
          <NewLease
            tenantId={tenantId}
            room={room}
            onCancel={() => setAdding(false)}
            onSaved={() => {
              setAdding(false);
              changed();
            }}
          />
        )}
        <Table<Lease>
          rowKey="id"
          columns={columns}
          dataSource={leases ?? []}
          loading={leases === null}
          pagination={false}
          locale={{ emptyText: <Empty description="Not leased yet." /> }}
        />
      </div>
      {editing && (
        <LeaseEditModal
          tenantId={tenantId}
          lease={editing.lease}
          what={editing.what}
          onClose={() => setEditing(null)}
          onSaved={() => {
            setEditing(null);
            changed();
          }}
        />
      )}
    </Drawer>
  );
}

type NewLeaseValues = {
  company_id: string;
  start_date: string;
  end_date?: string;
  seats?: number;
  car_parking: number;
  scooter_parking: number;
  deposit: number;
  deposit_received_on?: string;
  notes?: string;
};

function NewLease({
  tenantId,
  room,
  onCancel,
  onSaved,
}: {
  tenantId: string;
  room: Room;
  onCancel: () => void;
  onSaved: () => void;
}) {
  const { message } = App.useApp();
  const [form] = Form.useForm<NewLeaseValues>();
  const [companies, setCompanies] = useState<{ id: string; name: string }[]>([]);
  const [fetchedQuote, setQuote] = useState<LeaseQuote | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const cowork = room.kind === "cowork";
  const seats = Form.useWatch("seats", form);
  // A cowork quote needs the seats; until then there is none to show.
  const quote = cowork && !seats ? null : fetchedQuote;

  useEffect(() => {
    tenantRequest<{ id: string; name: string; is_active: boolean }[]>(tenantId, "/v1/directory/companies")
      .then((rows) => setCompanies(rows.filter((c) => c.is_active).map(({ id, name }) => ({ id, name }))))
      .catch(() => setCompanies([]));
  }, [tenantId]);

  // The fees and deposit come from the API, so the page never works out money itself.
  useEffect(() => {
    if (cowork && !seats) return;
    const query = cowork ? `?seats=${seats}` : "";
    let live = true;
    tenantRequest<LeaseQuote>(tenantId, `/v1/offices/rooms/${room.id}/lease-quote${query}`)
      .then((q) => {
        if (!live) return;
        setQuote(q);
        form.setFieldValue("deposit", q.deposit);
      })
      .catch(() => live && setQuote(null));
    return () => {
      live = false;
    };
  }, [tenantId, room.id, cowork, seats, form]);

  async function save(values: NewLeaseValues) {
    setSaving(true);
    setError(null);
    try {
      await tenantRequest<Lease>(tenantId, `/v1/offices/rooms/${room.id}/leases`, "POST", {
        company_id: values.company_id,
        start_date: values.start_date,
        end_date: values.end_date || null,
        seats: cowork ? values.seats : null,
        car_parking: values.car_parking ?? 0,
        scooter_parking: values.scooter_parking ?? 0,
        deposit: values.deposit ?? 0,
        deposit_received_on: values.deposit_received_on || null,
        notes: values.notes?.trim() || null,
      });
      message.success("Lease saved.");
      onSaved();
    } catch (err) {
      setError(errorMessage(err, "Could not save the lease. Please try again."));
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="lease-form">
      <Form
        form={form}
        layout="vertical"
        onFinish={save}
        requiredMark="optional"
        initialValues={{
          start_date: localToday(),
          car_parking: cowork ? 0 : room.car_parking,
          scooter_parking: cowork ? 0 : room.scooter_parking,
        }}
      >
        <div className="lease-form-grid">
          <Form.Item name="company_id" label="Company" rules={[{ required: true, message: "Choose the company" }]}>
            <Select
              showSearch
              optionFilterProp="label"
              placeholder="Customer company"
              options={companies.map((c) => ({ value: c.id, label: c.name }))}
            />
          </Form.Item>
          <Form.Item name="start_date" label="First day" rules={[{ required: true, message: "Enter the first day" }]}>
            <Input type="date" />
          </Form.Item>
          <Form.Item name="end_date" label="Last day" extra="Leave empty while no end is agreed.">
            <Input type="date" />
          </Form.Item>
          {cowork && (
            <Form.Item
              name="seats"
              label="Seats"
              rules={[{ required: true, message: "Enter the seats" }]}
              extra={quote?.free_seats != null ? `${quote.free_seats} free on every day from today.` : undefined}
            >
              <InputNumber min={1} max={room.max_seats} precision={0} style={{ width: "100%" }} />
            </Form.Item>
          )}
          <Form.Item
            name="car_parking"
            label="Car spaces"
            extra={quote ? `${quote.free_car_parking} of ${room.car_parking} free.` : undefined}
          >
            <InputNumber min={0} max={room.car_parking} precision={0} style={{ width: "100%" }} />
          </Form.Item>
          <Form.Item
            name="scooter_parking"
            label="Scooter spaces"
            extra={quote ? `${quote.free_scooter_parking} of ${room.scooter_parking} free.` : undefined}
          >
            <InputNumber min={0} max={room.scooter_parking} precision={0} style={{ width: "100%" }} />
          </Form.Item>
          <Form.Item
            name="deposit"
            label="Deposit (VND)"
            rules={[{ required: true, message: "Enter the deposit, or 0" }]}
            extra={quote ? `Proposed: ${quote.deposit_months} months of fees.` : undefined}
          >
            <InputNumber<number> {...vndInput} />
          </Form.Item>
          <Form.Item name="deposit_received_on" label="Deposit received on">
            <Input type="date" />
          </Form.Item>
        </div>
        <Form.Item name="notes" label="Notes for staff">
          <Input.TextArea rows={2} maxLength={2000} />
        </Form.Item>
        {quote && (
          <p className="lease-quote" role="status">
            A month before VAT: <strong>{formatVnd(quote.monthly_fee)}</strong>
            {quote.seat_fee != null && quote.seats != null && ` (${quote.seats} × ${formatVnd(quote.seat_fee)})`}
            {quote.service_fee != null && (
              <>
                {" "}
                + <strong>{formatVnd(quote.service_fee)}</strong> service charge
              </>
            )}
            . Fees are copied now; a later change to the room does not change this lease.
          </p>
        )}
        {error && <Alert type="error" role="alert" showIcon className="plan-alert" title={error} />}
        <div className="spaces-drawer-footer">
          <Button onClick={onCancel}>Cancel</Button>
          {/* The deposit is filled in from the quote; saving before it arrives would fail on an
              empty deposit, and the error would vanish when the quote lands. */}
          <Button
            type="primary"
            htmlType="submit"
            loading={saving}
            disabled={!quote}
            title={quote ? undefined : cowork && !seats ? "Enter the seats first" : "Working out the fees…"}
          >
            Save lease
          </Button>
        </div>
      </Form>
    </div>
  );
}

function LeaseEditModal({
  tenantId,
  lease,
  what,
  onClose,
  onSaved,
}: {
  tenantId: string;
  lease: Lease;
  what: "end" | "deposit";
  onClose: () => void;
  onSaved: () => void;
}) {
  const { message } = App.useApp();
  const [form] = Form.useForm();
  const [saving, setSaving] = useState(false);

  async function save(values: Record<string, string | number | undefined>) {
    setSaving(true);
    const body =
      what === "end"
        ? { end_date: values.end_date || null }
        : {
            deposit: values.deposit ?? 0,
            deposit_received_on: values.deposit_received_on || null,
            deposit_returned_on: values.deposit_returned_on || null,
          };
    try {
      await tenantRequest<Lease>(tenantId, `/v1/offices/leases/${lease.id}`, "PATCH", body);
      message.success(what === "end" ? "Last day saved." : "Deposit saved.");
      onSaved();
    } catch (error) {
      form.setFields([
        {
          name: what === "end" ? "end_date" : "deposit_returned_on",
          errors: [errorMessage(error, "Could not save. Please try again.")],
        },
      ]);
    } finally {
      setSaving(false);
    }
  }

  return (
    <Modal
      open
      title={what === "end" ? `Last day of ${lease.company_name}'s lease` : `Deposit of ${lease.company_name}`}
      okText="Save"
      confirmLoading={saving}
      onOk={() => form.submit()}
      onCancel={onClose}
      destroyOnHidden
    >
      <Form
        form={form}
        layout="vertical"
        onFinish={save}
        initialValues={{
          end_date: lease.end_date ?? undefined,
          deposit: lease.deposit,
          deposit_received_on: lease.deposit_received_on ?? undefined,
          deposit_returned_on: lease.deposit_returned_on ?? undefined,
        }}
      >
        {what === "end" ? (
          <Form.Item
            name="end_date"
            label="Last day (inclusive)"
            extra={`Started ${formatDate(lease.start_date)}. Empty means no end is set. A later last day is checked against the room's capacity again.`}
          >
            <Input type="date" min={lease.start_date} />
          </Form.Item>
        ) : (
          <>
            <Form.Item name="deposit" label="Deposit (VND)" rules={[{ required: true, message: "Enter the deposit, or 0" }]}>
              <InputNumber<number> {...vndInput} />
            </Form.Item>
            <Form.Item name="deposit_received_on" label="Received on">
              <Input type="date" />
            </Form.Item>
            <Form.Item name="deposit_returned_on" label="Returned on">
              <Input type="date" />
            </Form.Item>
          </>
        )}
      </Form>
    </Modal>
  );
}
