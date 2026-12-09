"use client";

import { App, Button, Checkbox, Drawer, Form, Input, InputNumber, Radio, Select } from "antd";
import { useState } from "react";
import { formatVnd } from "@/features/billing/types";
import { tenantRequest } from "@/features/dev-tenant";
import { errorMessage } from "@/lib/api";
import {
  type Outline,
  ROOM_FEATURE_NAMES,
  ROOM_KIND_NAMES,
  type Room,
  type RoomFeature,
  type RoomKind,
  type RoomSuggestion,
  seatsForArea,
} from "./types";

type RoomValues = {
  name: string;
  kind: RoomKind;
  max_seats: number;
  car_parking: number;
  scooter_parking: number;
  area_m2: number;
  monthly_fee: number;
  service_fee_per_m2: number | null;
  deposit_months: number;
  features: RoomFeature[];
  notes: string;
  active: boolean;
};

const vnd = {
  step: 100_000,
  precision: 0,
  min: 0,
  style: { width: "100%" },
  formatter: (v: number | string | undefined) => (v === undefined || v === "" ? "" : Number(v).toLocaleString("en-US")),
  parser: (v: string | undefined) => Math.round(Number((v ?? "").replace(/,/g, "")) || 0),
};

/**
 * DC-75: add a room (usually right after drawing its outline on the plan) or change one.
 * Money is whole VND before VAT. The service charge per m² is for private offices only; a
 * cowork seat fee includes it. Notes are for staff only and never reach customers or the AI.
 */
export function RoomDrawer({
  tenantId,
  floorId,
  open,
  room,
  outline,
  suggestion = null,
  m2PerSeat = null,
  onClose,
  onSaved,
}: {
  tenantId: string;
  floorId: string;
  open: boolean;
  /** The room to edit, or null to add one. */
  room: Room | null;
  /** The outline just drawn for a new room. */
  outline: Outline | null;
  /** DC-76: the AI suggestion a new room starts from (its outline, label, type and area). */
  suggestion?: RoomSuggestion | null;
  /** `OFFICES_M2_PER_SEAT`, to suggest max seats from the area; null until it is loaded. */
  m2PerSeat?: number | null;
  onClose: () => void;
  onSaved: (room: Room) => void;
}) {
  const { message } = App.useApp();
  const [form] = Form.useForm<RoomValues>();
  const [saving, setSaving] = useState(false);
  const kind = Form.useWatch("kind", form);
  const area = Form.useWatch("area_m2", form);
  const fee = Form.useWatch("monthly_fee", form);
  const servicePerM2 = Form.useWatch("service_fee_per_m2", form);
  const seats = Form.useWatch("max_seats", form);
  // Seats the area fits at the configured m² per seat, worked out the same way as the API.
  const areaSeats = seatsForArea(area == null ? null : Number(area), m2PerSeat);
  const seatHint =
    suggestion?.seats_source === "desks" && seats === suggestion.seats ? (
      `The AI counted ${suggestion.desks} desks in this room on the plan.`
    ) : areaSeats != null && m2PerSeat ? (
      <span>
        {`At ${m2PerSeat} m² per seat, ${Number(area)} m² fits ${areaSeats} ${areaSeats === 1 ? "seat" : "seats"}.`}
        {seats !== areaSeats && (
          <>
            {" "}
            <Button type="link" size="small" className="link-button" onClick={() => form.setFieldValue("max_seats", areaSeats)}>
              Use {areaSeats}
            </Button>
          </>
        )}
      </span>
    ) : undefined;

  const initial: Partial<RoomValues> = room
    ? {
        name: room.name,
        kind: room.kind,
        max_seats: room.max_seats,
        car_parking: room.car_parking,
        scooter_parking: room.scooter_parking,
        area_m2: Number(room.area_m2),
        monthly_fee: room.monthly_fee,
        service_fee_per_m2: room.service_fee_per_m2,
        deposit_months: room.deposit_months,
        features: room.features,
        notes: room.notes ?? "",
        active: room.status === "active",
      }
    : {
        kind: suggestion?.kind ?? "private_office",
        car_parking: 0,
        scooter_parking: 0,
        deposit_months: 2,
        features: [],
        active: true,
        ...(suggestion ? { name: suggestion.label } : {}),
        ...(suggestion?.area_m2 ? { area_m2: Number(suggestion.area_m2) } : {}),
        ...(suggestion?.seats ? { max_seats: suggestion.seats } : {}),
      };

  async function save(values: RoomValues) {
    setSaving(true);
    const body = {
      name: values.name.trim(),
      kind: values.kind,
      max_seats: values.max_seats,
      car_parking: values.car_parking ?? 0,
      scooter_parking: values.scooter_parking ?? 0,
      area_m2: Number(values.area_m2).toFixed(2),
      monthly_fee: values.monthly_fee,
      service_fee_per_m2: values.kind === "cowork" ? null : (values.service_fee_per_m2 ?? null),
      deposit_months: values.deposit_months ?? 2,
      features: values.features ?? [],
      notes: values.notes?.trim() || null,
    };
    try {
      const saved = room
        ? await tenantRequest<Room>(tenantId, `/v1/offices/rooms/${room.id}`, "PATCH", {
            ...body,
            status: values.active ? "active" : "inactive",
          })
        : await tenantRequest<Room>(tenantId, `/v1/offices/floors/${floorId}/rooms`, "POST", {
            ...body,
            ...(suggestion
              ? { outline: suggestion.outline, outline_source: "ai" }
              : outline
                ? { outline }
                : {}),
          });
      message.success(room ? `Room ${saved.name} saved.` : `Room ${saved.name} added.`);
      form.resetFields();
      onSaved(saved);
    } catch (error) {
      message.error(errorMessage(error, "Could not save the room. Please try again."));
    } finally {
      setSaving(false);
    }
  }

  const serviceTotal =
    kind === "private_office" && servicePerM2 != null && area ? Math.round(servicePerM2 * Number(area)) : null;

  return (
    <Drawer
      title={room ? `Edit room ${room.name}` : "Add room"}
      open={open}
      onClose={onClose}
      size={520}
      destroyOnHidden
      footer={
        <div className="spaces-drawer-footer">
          <Button onClick={onClose}>Cancel</Button>
          <Button type="primary" loading={saving} onClick={() => form.submit()}>
            {room ? "Save room" : "Add room"}
          </Button>
        </div>
      }
    >
      {!room && (
        <p className="ops-note spaces-drawer-lead">
          {suggestion
            ? `Suggested by the AI from the plan${suggestion.kind_hint === "meeting_room" ? " (a meeting room: choose its type)" : ""}. Check the name, type and area, then add the seats and fees.`
            : outline
            ? "The outline you drew is kept with the room. You can draw it again later."
            : "This room has no outline on the plan. You can draw one later."}
        </p>
      )}
      <Form form={form} layout="vertical" onFinish={save} initialValues={initial} requiredMark="optional">
        <Form.Item name="name" label="Room name" rules={[{ required: true, whitespace: true, message: "Enter the room name" }]}>
          <Input maxLength={60} placeholder="For example 3.02" autoFocus />
        </Form.Item>
        <Form.Item name="kind" label="Type" rules={[{ required: true }]}>
          <Radio.Group
            optionType="button"
            options={(Object.keys(ROOM_KIND_NAMES) as RoomKind[]).map((k) => ({ value: k, label: ROOM_KIND_NAMES[k].en }))}
          />
        </Form.Item>
        <p className="ops-note room-kind-note">
          {kind === "cowork"
            ? "Leased by seat to several companies. The fee is per seat and includes the service charge."
            : "Leased whole to one company. The fee is for the room."}
        </p>
        <div className="room-form-grid">
          <Form.Item
            name="max_seats"
            label="Max seats"
            rules={[{ required: true, message: "Enter the seats" }]}
            extra={seatHint}
          >
            <InputNumber min={1} max={1000} precision={0} style={{ width: "100%" }} />
          </Form.Item>
          <Form.Item name="area_m2" label="Area (m²)" rules={[{ required: true, message: "Enter the area" }]}>
            <InputNumber min={0.01} max={100000} precision={2} step={0.5} style={{ width: "100%" }} />
          </Form.Item>
          <Form.Item name="car_parking" label="Car spaces allowed">
            <InputNumber min={0} max={1000} precision={0} style={{ width: "100%" }} />
          </Form.Item>
          <Form.Item name="scooter_parking" label="Scooter spaces allowed">
            <InputNumber min={0} max={1000} precision={0} style={{ width: "100%" }} />
          </Form.Item>
        </div>
        <Form.Item
          name="monthly_fee"
          label={kind === "cowork" ? "Monthly fee per seat (VND, before VAT)" : "Monthly fee (VND, before VAT)"}
          rules={[{ required: true, message: "Enter the monthly fee" }]}
          extra={
            kind === "cowork" && fee != null && seats ? `All ${seats} seats: ${formatVnd(fee * seats)} a month.` : undefined
          }
        >
          <InputNumber<number> {...vnd} />
        </Form.Item>
        {kind !== "cowork" && (
          <Form.Item
            name="service_fee_per_m2"
            label="Service charge per m² a month (VND, before VAT)"
            extra={
              serviceTotal != null
                ? `${formatVnd(serviceTotal)} a month for ${Number(area)} m².`
                : "Leave empty when there is no service charge."
            }
          >
            <InputNumber<number> {...vnd} step={1_000} />
          </Form.Item>
        )}
        <Form.Item name="deposit_months" label="Deposit (months of fees)" extra="Proposed when the room is leased.">
          <InputNumber min={0} max={12} precision={0} style={{ width: 120 }} />
        </Form.Item>
        <Form.Item name="features" label="Features">
          <Select
            mode="multiple"
            allowClear
            placeholder="Window, furnished…"
            options={(Object.keys(ROOM_FEATURE_NAMES) as RoomFeature[]).map((f) => ({
              value: f,
              label: `${ROOM_FEATURE_NAMES[f].en} · ${ROOM_FEATURE_NAMES[f].vi}`,
            }))}
          />
        </Form.Item>
        <Form.Item name="notes" label="Notes for staff" extra="Never shown to customers or sent to the AI.">
          <Input.TextArea rows={3} maxLength={2000} />
        </Form.Item>
        {room && (
          <Form.Item name="active" valuePropName="checked">
            <Checkbox>Active (an inactive room stays on the plan but cannot be leased)</Checkbox>
          </Form.Item>
        )}
      </Form>
    </Drawer>
  );
}
