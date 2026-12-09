"use client";

import { App, Button, InputNumber, Modal, Table } from "antd";
import type { TableColumnsType } from "antd";
import { useCallback, useEffect, useState } from "react";
import { Chip, ListCard, Panel, SectionHeader } from "@/components/ops";
import { tenantRequest, useDevTenant } from "@/features/dev-tenant";
import { errorMessage } from "@/lib/api";

/**
 * Ops Hub > Rates and settings (UI/UX template): the monthly rates payment notices use
 * (`/billing/rate-cards`), the billing VAT percent (`/billing/settings`), and how long a
 * waitlist offer is held (`/parking/settings`).
 * Amounts are whole VND; the server keeps them, and notices are calculated in code.
 */

type VehicleType = "car" | "scooter";
type Unit = "full_month" | "half_month";
type RateCard = { id: string; vehicle_type: VehicleType; billing_unit: Unit; amount: string };
type Row = { key: string; vehicle_type: VehicleType; billing_unit: Unit; amount: number | null };

const VEHICLES: Record<VehicleType, string> = { scooter: "Scooter", car: "Car" };
const UNITS: Record<Unit, string> = { full_month: "per month", half_month: "per half month" };

const vnd = (amount: number) => `${amount.toLocaleString("en-US")} VND`;

export function RatesSettingsPage() {
  const { message } = App.useApp();
  const [tenantId] = useDevTenant();
  const [rates, setRates] = useState<RateCard[] | null>(null);
  const [holdDays, setHoldDays] = useState<number | null>(null);
  const [vatPercent, setVatPercent] = useState<number | null>(null);
  const [editing, setEditing] = useState<Row | null>(null);
  const [editingHold, setEditingHold] = useState(false);
  const [editingVat, setEditingVat] = useState(false);

  const fetchData = useCallback(
    () =>
      Promise.all([
        tenantRequest<RateCard[]>(tenantId, "/v1/billing/rate-cards"),
        tenantRequest<{ offer_hold_days: number }>(tenantId, "/v1/parking/settings"),
        tenantRequest<{ vat_percent: number }>(tenantId, "/v1/billing/settings"),
      ])
        .then(([rateRows, settings, billingSettings]) => {
          setRates(rateRows);
          setHoldDays(settings.offer_hold_days);
          setVatPercent(billingSettings.vat_percent);
        })
        .catch(() => message.error("Could not load the rates and settings.")),
    [tenantId, message],
  );

  useEffect(() => {
    void fetchData();
  }, [fetchData]);

  // Every vehicle type and unit a notice can need, set or not.
  const rows: Row[] = (Object.keys(VEHICLES) as VehicleType[]).flatMap((vehicle_type) =>
    (Object.keys(UNITS) as Unit[]).map((billing_unit) => {
      const found = rates?.find((r) => r.vehicle_type === vehicle_type && r.billing_unit === billing_unit);
      return {
        key: `${vehicle_type}:${billing_unit}`,
        vehicle_type,
        billing_unit,
        amount: found ? Number(found.amount) : null,
      };
    }),
  );
  const missing = rates !== null && rows.some((r) => r.amount === null);

  // Half-month default: full month / 2 when the half-month rate is not set yet.
  const halfDefault =
    editing && editing.billing_unit === "half_month" && editing.amount === null
      ? (rows.find((r) => r.vehicle_type === editing.vehicle_type && r.billing_unit === "full_month")?.amount ?? null)
      : null;
  const editInitial = editing?.amount ?? (halfDefault !== null ? Math.round(halfDefault / 2) : null);

  const columns: TableColumnsType<Row> = [
    {
      title: "Item",
      key: "item",
      render: (_, row) => `${VEHICLES[row.vehicle_type]}, ${UNITS[row.billing_unit]}`,
    },
    {
      title: "Amount (before VAT)",
      key: "amount",
      render: (_, row) => (row.amount === null ? <span className="ops-note">Not set</span> : vnd(row.amount)),
    },
    {
      title: "Status",
      key: "status",
      render: (_, row) =>
        row.amount === null ? <Chip tone="danger">Missing</Chip> : <Chip tone="active">Set</Chip>,
    },
    {
      title: "",
      key: "edit",
      width: 90,
      render: (_, row) => (
        <Button size="small" onClick={() => setEditing(row)}>
          {row.amount === null ? "Set" : "Change"}
        </Button>
      ),
    },
  ];

  return (
    <>
      <SectionHeader
        title="Rates and settings"
        lead="Monthly rates and the waitlist offer hold. New rates apply to notices made from now on; notices already sent never change."
      />
      {missing && (
        <div role="alert" className="ops-alert-warn">
          <strong>A rate is not set.</strong> Payment notices that need it are held until it is set.
        </div>
      )}
      <ListCard title="Monthly rates">
        <Table<Row>
          rowKey="key"
          loading={rates === null}
          dataSource={rows}
          columns={columns}
          pagination={false}
        />
      </ListCard>
      <Panel title="VAT rate">
        <p style={{ margin: "0 0 12px" }}>
          Parking allocation fees are charged at{" "}
          <strong>{vatPercent === null ? "…" : `${vatPercent}%`}</strong> VAT. The new rate
          applies to notices generated from now on; sent notices are never changed.
        </p>
        <Button disabled={vatPercent === null} onClick={() => setEditingVat(true)}>
          Change VAT %
        </Button>
      </Panel>
      <Panel title="Waitlist offers">
        <p style={{ margin: "0 0 12px" }}>
          A freed space is held for the first customer in line for{" "}
          <strong>{holdDays === null ? "…" : `${holdDays} ${holdDays === 1 ? "day" : "days"}`}</strong>. If they
          do not answer in time, it goes to the next in line.
        </p>
        <Button disabled={holdDays === null} onClick={() => setEditingHold(true)}>
          Change the hold
        </Button>
      </Panel>

      <AmountModal
        title={editing ? `${VEHICLES[editing.vehicle_type]}, ${UNITS[editing.billing_unit]}` : ""}
        open={editing !== null}
        initial={editInitial}
        label="Amount in VND, before VAT"
        min={1}
        onClose={() => setEditing(null)}
        onSave={async (amount) => {
          if (!editing) return;
          await tenantRequest(tenantId, "/v1/billing/rate-cards", "PUT", {
            vehicle_type: editing.vehicle_type,
            billing_unit: editing.billing_unit,
            amount,
          });
          message.success("Rate saved. It applies to notices made from now on.");
          void fetchData();
        }}
      />
      <AmountModal
        title="VAT rate (%)"
        open={editingVat}
        initial={vatPercent}
        label="VAT percent for parking allocation fees (0 to 100)"
        min={0}
        max={100}
        onClose={() => setEditingVat(false)}
        onSave={async (percent) => {
          await tenantRequest(tenantId, "/v1/billing/settings", "PUT", { vat_percent: percent });
          message.success("VAT % saved. It applies to notices generated from now on.");
          void fetchData();
        }}
      />
      <AmountModal
        title="Waitlist offer hold"
        open={editingHold}
        initial={holdDays}
        label="Days a customer has to answer (1 to 30)"
        min={1}
        max={30}
        onClose={() => setEditingHold(false)}
        onSave={async (days) => {
          await tenantRequest(tenantId, "/v1/parking/settings", "PUT", { offer_hold_days: days });
          message.success("Saved. New offers use this hold.");
          void fetchData();
        }}
      />
    </>
  );
}

/** Asks for one whole number and saves it; errors stay in the dialog. */
function AmountModal({
  title,
  open,
  initial,
  label,
  min,
  max,
  onClose,
  onSave,
}: {
  title: string;
  open: boolean;
  initial: number | null;
  label: string;
  min: number;
  max?: number;
  onClose: () => void;
  onSave: (value: number) => Promise<void>;
}) {
  const { message } = App.useApp();
  const [value, setValue] = useState<number | null>(initial);
  const [saving, setSaving] = useState(false);
  const valid = value !== null && Number.isInteger(value) && value >= min && (max === undefined || value <= max);
  return (
    <Modal
      title={title}
      open={open}
      okText="Save"
      cancelText="Cancel"
      okButtonProps={{ disabled: !valid }}
      confirmLoading={saving}
      destroyOnHidden
      afterOpenChange={(visible) => visible && setValue(initial)}
      onCancel={onClose}
      onOk={async () => {
        if (!valid) return;
        setSaving(true);
        try {
          await onSave(value);
          onClose();
        } catch (error) {
          message.error(errorMessage(error, "Could not save. Please try again."));
        } finally {
          setSaving(false);
        }
      }}
    >
      <label style={{ display: "flex", flexDirection: "column", gap: 4 }}>
        <span className="ops-note">{label}</span>
        <InputNumber<number>
          autoFocus
          value={value}
          min={min}
          max={max}
          step={1}
          precision={0}
          style={{ width: 220 }}
          formatter={(v) => (v === undefined || v === null ? "" : Math.round(Number(v)).toLocaleString("en-US"))}
          parser={(v) => Math.round(Number((v ?? "").replace(/,/g, "")) || 0)}
          onChange={setValue}
        />
      </label>
    </Modal>
  );
}
