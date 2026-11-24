"use client";

import { Alert, App, Checkbox, Form, Input, Modal, Select, Typography } from "antd";
import { useEffect, useState } from "react";
import { tenantRequest } from "@/features/dev-tenant";
import type { VehicleListItem } from "@/features/directory/types";
import { ApiError, errorMessage } from "@/lib/api";
import {
  type Availability,
  type CardStock,
  END_REASONS,
  type ParkedVehicle,
  VEHICLE_TYPE_NAMES,
  formatDate,
  localToday,
  localTomorrow,
} from "./types";

type Done = () => void;

function useSubmit(onDone: Done, success: string) {
  const { message } = App.useApp();
  const [saving, setSaving] = useState(false);
  async function run(action: () => Promise<unknown>) {
    setSaving(true);
    try {
      await action();
      message.success(success);
      onDone();
    } catch (error) {
      message.error(errorMessage(error, "Could not save. Please try again."));
    } finally {
      setSaving(false);
    }
  }
  return { saving, run };
}

type CreateValues = {
  vehicle_id: string;
  start_date: string;
  end_date?: string;
  space_id: string;
  issue_card: boolean;
  card_code?: string;
};

/** BeBee: starting before the 15th bills a full month, from the 15th half a month;
 * ending before the 15th bills half a month, from the 15th a full month. */
function firstMonth(date: string) {
  return Number(date.slice(8, 10)) < 15 ? "a full month" : "half a month";
}

function lastMonth(date: string) {
  return Number(date.slice(8, 10)) < 15 ? "half a month" : "a full month";
}

/** Staff approve a space for a vehicle (US-07). */
export function CreateAllocationModal({
  tenantId,
  open,
  onClose,
  onSaved,
}: {
  tenantId: string;
  open: boolean;
  onClose: Done;
  onSaved: Done;
}) {
  const { message, modal } = App.useApp();
  const [form] = Form.useForm<CreateValues>();
  const [vehicles, setVehicles] = useState<VehicleListItem[]>([]);
  const [spaces, setSpaces] = useState<Availability | null>(null);
  const [stock, setStock] = useState<CardStock | null>(null);
  const [saving, setSaving] = useState(false);
  const [refresh, setRefresh] = useState(0);
  // Vehicles that already hold a space on or after the start date (approved already).
  const [busy, setBusy] = useState<Set<string> | null>(null);
  const vehicleId = Form.useWatch("vehicle_id", form);
  const startDate = Form.useWatch("start_date", form);
  const endDate = Form.useWatch("end_date", form);
  const issueCard = Form.useWatch("issue_card", form);
  const vehicle = vehicles.find((v) => v.id === vehicleId);
  const earliest = localTomorrow();
  const waiting = busy ? vehicles.filter((v) => !busy.has(v.id)) : [];

  useEffect(() => {
    if (!open) return;
    void tenantRequest<VehicleListItem[]>(tenantId, "/v1/directory/vehicles").then(setVehicles);
    void tenantRequest<CardStock>(tenantId, "/v1/parking/cards/stock").then((r) => {
      setStock(r);
      if (!form.getFieldValue("card_code")) form.setFieldValue("card_code", r.next_code ?? "");
    });
  }, [open, tenantId, form, refresh]);

  useEffect(() => {
    if (!open || !startDate) return;
    const query = new URLSearchParams({ on_date: startDate, limit: "500" });
    void tenantRequest<ParkedVehicle[]>(tenantId, `/v1/parking/vehicles?${query}`).then((rows) => {
      const held = new Set(rows.map((r) => r.vehicle_id));
      setBusy(held);
      // A vehicle picked for another date may already hold a space from this one.
      if (held.has(form.getFieldValue("vehicle_id"))) form.setFieldValue("vehicle_id", undefined);
    });
  }, [open, tenantId, startDate, form, refresh]);

  useEffect(() => {
    if (!open || !vehicle || !startDate) return;
    const query = new URLSearchParams({
      vehicle_type: vehicle.vehicle_type,
      start_date: startDate,
      limit: "500",
    });
    void tenantRequest<Availability>(tenantId, `/v1/parking/availability?${query}`).then(
      (found) => {
        setSpaces(found);
        // Propose the first free space; staff can pick another.
        if (!form.getFieldValue("space_id") && found.candidates.length > 0) {
          form.setFieldValue("space_id", found.candidates[0].space_id);
        }
      },
    );
  }, [open, tenantId, vehicle, startDate, form, refresh]);

  const spaceOptions =
    vehicle && startDate && spaces
      ? spaces.candidates.map((s) => ({ value: s.space_id, label: `${s.number} (${s.zone_name})` }))
      : [];

  async function approve(values: CreateValues) {
    const send = (confirmShortNotice: boolean) =>
      tenantRequest<ParkedVehicle>(tenantId, "/v1/parking/allocations", "POST", {
        vehicle_id: values.vehicle_id,
        space_id: values.space_id,
        start_date: values.start_date,
        end_date: values.end_date || null,
        issue_card: values.issue_card,
        card_code: values.issue_card && values.card_code?.trim() ? values.card_code : null,
        confirm_short_notice: confirmShortNotice,
      });
    setSaving(true);
    try {
      try {
        await send(false);
      } catch (error) {
        if (!(error instanceof ApiError && error.code === "confirmation_required")) throw error;
        const confirmed = await modal.confirm({
          title: "Start date is too soon",
          content: error.detail,
          okText: "Approve anyway",
          cancelText: "Change date",
        });
        if (!confirmed) return;
        await send(true);
      }
      message.success("Parking registration approved.");
      form.resetFields();
      onSaved();
    } catch (error) {
      message.error(errorMessage(error, "Could not save. Please try again."));
      // The space or card may have been taken meanwhile: reload the choices.
      if (error instanceof ApiError && error.status === 409) {
        form.setFieldValue("space_id", undefined);
        setRefresh((n) => n + 1);
      }
    } finally {
      setSaving(false);
    }
  }

  const fee = startDate
    ? `First month: ${firstMonth(startDate)}` + (endDate ? `; last month: ${lastMonth(endDate)}.` : ".")
    : null;

  return (
    <Modal
      title="Approve parking registration"
      open={open}
      okText="Approve"
      cancelText="Cancel"
      confirmLoading={saving}
      onOk={() => form.submit()}
      onCancel={onClose}
      destroyOnHidden
    >
      <Form
        form={form}
        layout="vertical"
        initialValues={{ start_date: earliest, issue_card: true }}
        onValuesChange={(changed) => {
          if ("vehicle_id" in changed || "start_date" in changed) {
            form.setFieldValue("space_id", undefined);
          }
        }}
        onFinish={(values) => void approve(values)}
      >
        <Form.Item
          name="vehicle_id"
          label="Vehicle"
          rules={[{ required: true, message: "Choose a vehicle" }]}
          extra={
            busy && !vehicle
              ? `Only vehicles without a space from the start date (${waiting.length}).`
              : undefined
          }
        >
          <Select
            showSearch={{ optionFilterProp: "label" }}
            placeholder="Search by plate, owner or company"
            loading={busy === null}
            notFoundContent="No vehicles waiting for a space."
            options={waiting.map((v) => ({
              value: v.id,
              label: `${v.plate_raw} · ${v.member_name} · ${v.company_name}`,
            }))}
          />
        </Form.Item>
        {vehicle && (
          <Typography.Paragraph type="secondary" style={{ marginTop: -12 }}>
            {VEHICLE_TYPE_NAMES[vehicle.vehicle_type]}
            {vehicle.brand_model ? ` · ${vehicle.brand_model}` : ""}
          </Typography.Paragraph>
        )}
        <div style={{ display: "flex", gap: 12 }}>
          <Form.Item
            name="start_date"
            label="Start date"
            rules={[{ required: true, message: "Choose a date" }]}
            style={{ flex: 1 }}
            extra={
              startDate && startDate < earliest ? (
                <Typography.Text type="warning">
                  Cards must be requested 1 day ahead; earliest {formatDate(earliest)}.
                </Typography.Text>
              ) : undefined
            }
          >
            <Input type="date" />
          </Form.Item>
          <Form.Item name="end_date" label="End date (optional)" style={{ flex: 1 }}>
            <Input type="date" min={startDate} />
          </Form.Item>
        </div>
        {fee && (
          <Typography.Paragraph type="secondary" style={{ marginTop: -12 }}>
            Billing: {fee}
          </Typography.Paragraph>
        )}
        <Form.Item
          name="space_id"
          label="Free space"
          rules={[{ required: true, message: "Choose a space" }]}
          extra={
            vehicle && spaces
              ? spaces.free_count === 0
                ? "No free space for this vehicle type from the selected date."
                : `First free space suggested; you can pick another (${spaces.free_count} free).`
              : undefined
          }
        >
          <Select
            placeholder={vehicle ? "Choose a space" : "Choose a vehicle first"}
            disabled={!vehicle}
            options={spaceOptions}
          />
        </Form.Item>
        <Form.Item name="issue_card" valuePropName="checked" style={{ marginBottom: 8 }}>
          <Checkbox>Issue a card</Checkbox>
        </Form.Item>
        {issueCard && (
          <Form.Item
            name="card_code"
            label="Card code"
            extra={
              stock &&
              (stock.next_code
                ? `Suggested card ${stock.next_code} from stock (${stock.in_stock} in stock). Type another code if the building issued a new card.`
                : "No cards in stock: type the code of the card the building just issued.")
            }
            rules={[{ required: true, whitespace: true, message: "Enter the card code" }]}
          >
            <Input placeholder="Card code issued by the building" maxLength={50} />
          </Form.Item>
        )}
      </Form>
    </Modal>
  );
}

export function EditAllocationModal({
  tenantId,
  row,
  onClose,
  onSaved,
}: {
  tenantId: string;
  row: ParkedVehicle | null;
  onClose: Done;
  onSaved: Done;
}) {
  const [form] = Form.useForm<{ start_date: string; end_date?: string }>();
  const { saving, run } = useSubmit(onSaved, "Dates updated.");
  const start = Form.useWatch("start_date", form);
  return (
    <Modal
      title={row ? `Edit dates · ${row.plate} · space ${row.space_number}` : ""}
      open={row !== null}
      okText="Save"
      cancelText="Cancel"
      confirmLoading={saving}
      onOk={() => form.submit()}
      onCancel={onClose}
      destroyOnHidden
    >
      {row && (
        <Form
          form={form}
          layout="vertical"
          initialValues={{ start_date: row.start_date, end_date: row.end_date ?? "" }}
          onFinish={(values) =>
            run(() =>
              tenantRequest(tenantId, `/v1/parking/allocations/${row.allocation_id}`, "PATCH", {
                start_date: values.start_date,
                end_date: values.end_date || null,
              }),
            )
          }
        >
          <Typography.Paragraph type="secondary">
            Use this to fix dates entered by mistake. When the customer stops renting, use &quot;End&quot; to lock the card.
          </Typography.Paragraph>
          <Form.Item
            name="start_date"
            label="Start date"
            rules={[{ required: true, message: "Choose a date" }]}
          >
            <Input type="date" />
          </Form.Item>
          <Form.Item name="end_date" label="End date (leave empty for no end)">
            <Input type="date" min={start} />
          </Form.Item>
        </Form>
      )}
    </Modal>
  );
}

export function EndAllocationModal({
  tenantId,
  row,
  onClose,
  onSaved,
}: {
  tenantId: string;
  row: ParkedVehicle | null;
  onClose: Done;
  onSaved: Done;
}) {
  const [form] = Form.useForm<{ end_date: string; end_reason: keyof typeof END_REASONS }>();
  const { saving, run } = useSubmit(onSaved, "Registration ended.");
  return (
    <Modal
      title={row ? `End · ${row.plate} · space ${row.space_number}` : ""}
      open={row !== null}
      okText="End"
      okButtonProps={{ danger: true }}
      cancelText="Cancel"
      confirmLoading={saving}
      onOk={() => form.submit()}
      onCancel={onClose}
      destroyOnHidden
    >
      {row && (
        <Form
          form={form}
          layout="vertical"
          initialValues={{ end_date: localToday(), end_reason: "ended_by_staff" }}
          onFinish={(values) =>
            run(() =>
              tenantRequest(tenantId, `/v1/parking/allocations/${row.allocation_id}/end`, "POST", values),
            )
          }
        >
          <Alert
            type="info"
            showIcon
            style={{ marginBottom: 16 }}
            title={
              row.card_code
                ? `Card ${row.card_code} will be locked after the end date.`
                : "This registration has no card."
            }
          />
          <Form.Item
            name="end_date"
            label="Last day of use"
            rules={[{ required: true, message: "Choose a date" }]}
            extra={`Started on ${formatDate(row.start_date)}.`}
          >
            <Input type="date" min={row.start_date} />
          </Form.Item>
          <Form.Item name="end_reason" label="Reason">
            <Select
              options={Object.entries(END_REASONS).map(([value, label]) => ({ value, label }))}
            />
          </Form.Item>
        </Form>
      )}
    </Modal>
  );
}

export function VoidAllocationModal({
  tenantId,
  row,
  onClose,
  onSaved,
}: {
  tenantId: string;
  row: ParkedVehicle | null;
  onClose: Done;
  onSaved: Done;
}) {
  const [form] = Form.useForm<{ reason: string }>();
  const { saving, run } = useSubmit(onSaved, "Registration voided.");
  return (
    <Modal
      title={row ? `Void registration · ${row.plate} · space ${row.space_number}` : ""}
      open={row !== null}
      okText="Void registration"
      okButtonProps={{ danger: true }}
      cancelText="Close"
      confirmLoading={saving}
      onOk={() => form.submit()}
      onCancel={onClose}
      destroyOnHidden
    >
      {row && (
        <Form
          form={form}
          layout="vertical"
          onFinish={(values) =>
            run(() =>
              tenantRequest(tenantId, `/v1/parking/allocations/${row.allocation_id}/void`, "POST", values),
            )
          }
        >
          <Alert
            type="warning"
            showIcon
            style={{ marginBottom: 16 }}
            title="Only use this when approved by mistake. The registration will no longer count anywhere and the card (if any) returns to stock. This cannot be undone."
          />
          <Form.Item
            name="reason"
            label="Reason for voiding"
            rules={[{ required: true, whitespace: true, message: "Enter a reason" }]}
          >
            <Input.TextArea rows={2} maxLength={300} />
          </Form.Item>
        </Form>
      )}
    </Modal>
  );
}
