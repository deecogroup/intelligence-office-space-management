"use client";

import { Alert, App, AutoComplete, Checkbox, Divider, Form, Input, Modal, Select, Typography } from "antd";
import { useEffect, useMemo, useState } from "react";
import { tenantRequest } from "@/features/dev-tenant";
import type { CompanyListItem, MemberListItem, VehicleListItem } from "@/features/directory/types";
import { ApiError, errorMessage } from "@/lib/api";
import { formatPlate } from "@/lib/plate";
import {
  type ParkedVehicle,
  type ParkingSpace,
  VEHICLE_TYPE_NAMES,
  type VehicleType,
  type Zone,
  localToday,
} from "./types";

/**
 * Add a parking registration by hand, or correct any field of one (Admin > Registration).
 *
 * Company, owner and vehicle are picked from Directory: the owner and company of a
 * registration always follow its vehicle, so they cannot disagree. Plate and make/model fix
 * the vehicle in Directory; a vehicle not in Directory yet can be added here. Space, dates
 * and card code are the registration's own. Every rule (space free and of the right type,
 * vehicle not parked elsewhere, lease limit, card in stock) is checked by the backend, which
 * explains a refusal; nothing is decided here.
 */

const NEW_VEHICLE = "__new__";
// The Space field's other choices besides a numbered space (DC-70): the first free space of
// the vehicle's type, or any free place of a capacity-only zone ("zone:<id>").
const ANY_SPACE = "__any__";
const ZONE_PREFIX = "zone:";

/** What the Space field sends: a space, a zone (capacity-only) or nothing (any free space). */
function spaceChoice(value: string | undefined): { space_id?: string; zone_id?: string } {
  if (!value || value === ANY_SPACE) return {};
  if (value.startsWith(ZONE_PREFIX)) return { zone_id: value.slice(ZONE_PREFIX.length) };
  return { space_id: value };
}

type Values = {
  company_id?: string;
  member_id?: string;
  vehicle_id?: string;
  new_type?: VehicleType;
  plate?: string;
  brand_model?: string;
  space_id?: string;
  start_date?: string;
  end_date?: string;
  card_code?: string;
  no_card?: boolean;
};

/** Directory refuses an unusual plate until staff confirm it is right as typed. */
function needsPlateConfirmation(error: unknown) {
  return error instanceof ApiError && /confirm to save it/i.test(error.detail ?? "");
}

function spaceLabel(space: ParkingSpace, own: string | null) {
  const state =
    space.id === own
      ? "this registration"
      : space.status === "disabled"
        ? "blocked"
        : space.holder
          ? `held by ${space.holder.company_name}`
          : space.booked_from
            ? "booked from a later day"
            : "free";
  return `${space.number} · zone ${space.zone_name} · ${state}`;
}

export function RegistrationModal({
  tenantId,
  open,
  row,
  onClose,
  onSaved,
}: {
  tenantId: string;
  open: boolean;
  /** The registration to edit, or null to add one. */
  row: ParkedVehicle | null;
  onClose: () => void;
  onSaved: () => void;
}) {
  const { message, modal } = App.useApp();
  const [form] = Form.useForm<Values>();
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [companies, setCompanies] = useState<CompanyListItem[]>([]);
  const [members, setMembers] = useState<MemberListItem[]>([]);
  const [vehicles, setVehicles] = useState<VehicleListItem[]>([]);
  const [spaces, setSpaces] = useState<ParkingSpace[]>([]);
  const [zones, setZones] = useState<Zone[]>([]);
  // Cards in stock, lowest code first (the order approval takes them in).
  const [stockCards, setStockCards] = useState<string[] | null>(null);
  // What staff typed in the card field; the list shows every card until they type.
  const [cardQuery, setCardQuery] = useState("");
  // A vehicle added here before a later step failed: picked again instead of added twice.
  const [createdVehicleId, setCreatedVehicleId] = useState<string | null>(null);

  const companyId = Form.useWatch("company_id", form);
  const memberId = Form.useWatch("member_id", form);
  const vehicleId = Form.useWatch("vehicle_id", form);
  const newType = Form.useWatch("new_type", form);
  const startDate = Form.useWatch("start_date", form);
  const noCard = Form.useWatch("no_card", form);

  const editing = row !== null;
  const vehicle = vehicles.find((v) => v.id === vehicleId) ?? null;
  // Editing keeps the space's vehicle type; adding takes the chosen vehicle's.
  const vehicleType: VehicleType | null = editing
    ? row.vehicle_type
    : vehicleId === NEW_VEHICLE
      ? (newType ?? null)
      : (vehicle?.vehicle_type ?? null);

  useEffect(() => {
    if (!open) return;
    tenantRequest<CompanyListItem[]>(tenantId, "/v1/directory/companies")
      .then(setCompanies)
      .catch(() => setCompanies([]));
    tenantRequest<ParkingSpace[]>(tenantId, "/v1/parking/spaces")
      .then(setSpaces)
      .catch(() => setSpaces([]));
    tenantRequest<Zone[]>(tenantId, "/v1/parking/zones")
      .then(setZones)
      .catch(() => setZones([]));
    tenantRequest<{ code: string }[]>(tenantId, "/v1/parking/cards?status=in_stock&limit=1000")
      .then((cards) => {
        const codes = cards
          .map((c) => c.code)
          .sort((a, b) => a.length - b.length || a.localeCompare(b));
        setStockCards(codes);
        // Adding: show the card approval would take, so staff see which one it is.
        if (!row && !form.getFieldValue("card_code") && codes[0]) form.setFieldValue("card_code", codes[0]);
      })
      .catch(() => setStockCards([]));
  }, [open, tenantId, row, form]);

  useEffect(() => {
    if (!open || !companyId) return;
    tenantRequest<MemberListItem[]>(tenantId, `/v1/directory/members?${new URLSearchParams({ company_id: companyId })}`)
      .then(setMembers)
      .catch(() => setMembers([]));
  }, [open, tenantId, companyId]);

  useEffect(() => {
    if (!open || !memberId) return;
    tenantRequest<VehicleListItem[]>(tenantId, `/v1/directory/vehicles?${new URLSearchParams({ member_id: memberId })}`)
      .then(setVehicles)
      .catch(() => setVehicles([]));
  }, [open, tenantId, memberId]);

  // The chosen vehicle's plate and make/model, ready to correct.
  useEffect(() => {
    if (vehicle) form.setFieldsValue({ plate: vehicle.plate_raw || vehicle.plate, brand_model: vehicle.brand_model ?? "" });
    else if (vehicleId === NEW_VEHICLE) form.setFieldsValue({ plate: "", brand_model: "" });
  }, [vehicle, vehicleId, form]);

  const initialValues: Values = useMemo(
    () =>
      row
        ? {
            company_id: row.company_id,
            member_id: row.member_id,
            vehicle_id: row.vehicle_id,
            space_id: row.space_id,
            start_date: row.start_date,
            end_date: row.end_date ?? "",
            card_code: row.card_code ?? "",
            plate: row.plate,
            brand_model: row.brand_model ?? "",
          }
        : { start_date: localToday(), end_date: "", card_code: "", no_card: false, space_id: ANY_SPACE },
    [row],
  );

  const activeMembers = members.filter((m) => m.is_active || m.id === row?.member_id);
  const memberVehicles = vehicles.filter(
    (v) => (v.is_active || v.id === row?.vehicle_id) && (!editing || v.vehicle_type === row.vehicle_type),
  );
  const capacityZones = zones.filter((z) => z.capacity_only && vehicleType && z.vehicle_type === vehicleType);
  const capacityIds = new Set(capacityZones.map((z) => z.id));
  // Numbered spaces only: a capacity-only zone is one choice, not its places.
  const typeSpaces = spaces.filter(
    (s) => vehicleType && s.vehicle_type === vehicleType && !capacityIds.has(s.zone_id),
  );
  // Editing a registration in a capacity-only zone: the field shows the zone, not its number.
  const ownZoneId = row ? spaces.find((s) => s.id === row.space_id)?.zone_id : undefined;
  const ownCapacityZone = ownZoneId && zones.some((z) => z.id === ownZoneId && z.capacity_only) ? ownZoneId : null;
  useEffect(() => {
    if (ownCapacityZone && form.getFieldValue("space_id") === row?.space_id) {
      form.setFieldValue("space_id", `${ZONE_PREFIX}${ownCapacityZone}`);
    }
  }, [ownCapacityZone, row, form]);

  function close() {
    setError(null);
    setCreatedVehicleId(null);
    form.resetFields();
    onClose();
  }

  /** Send once; on an unusual plate, ask staff and send again with it confirmed. */
  async function withPlateCheck<T>(send: (confirmed: boolean) => Promise<T>): Promise<T | null> {
    try {
      return await send(false);
    } catch (err) {
      if (!needsPlateConfirmation(err)) throw err;
      const ok = await modal.confirm({
        title: "Unusual plate",
        content: (err as ApiError).detail,
        okText: "Save as typed",
        cancelText: "Fix the plate",
      });
      return ok ? send(true) : null;
    }
  }

  /** The vehicle to register: added to Directory if new, its plate and model fixed if changed. */
  async function saveVehicle(values: Values): Promise<string | null> {
    const plate = values.plate?.trim() ?? "";
    const brand = values.brand_model?.trim() || null;
    if (values.vehicle_id === NEW_VEHICLE) {
      if (createdVehicleId) return createdVehicleId;
      const created = await withPlateCheck((confirmed) =>
        tenantRequest<{ id: string }>(tenantId, "/v1/directory/vehicles", "POST", {
          member_id: values.member_id,
          plate,
          vehicle_type: values.new_type,
          brand_model: brand,
          plate_confirmed: confirmed,
        }),
      );
      if (!created) return null;
      setCreatedVehicleId(created.id);
      return created.id;
    }
    const current = vehicles.find((v) => v.id === values.vehicle_id);
    const changed: Record<string, unknown> = {};
    if (current && plate && plate !== (current.plate_raw || current.plate) && plate !== current.plate) changed.plate = plate;
    if (current && brand !== (current.brand_model ?? null)) changed.brand_model = brand;
    if (Object.keys(changed).length) {
      const saved = await withPlateCheck((confirmed) =>
        tenantRequest(tenantId, `/v1/directory/vehicles/${values.vehicle_id}`, "PATCH", {
          ...changed,
          plate_confirmed: confirmed,
        }),
      );
      if (saved === null) return null;
    }
    return values.vehicle_id ?? null;
  }

  async function addRegistration(values: Values, vehicleIdToUse: string) {
    const code = values.card_code?.trim();
    const body = {
      vehicle_id: vehicleIdToUse,
      ...spaceChoice(values.space_id),
      start_date: values.start_date,
      end_date: values.end_date || null,
      issue_card: !values.no_card,
      ...(code && !values.no_card ? { card_code: code } : {}),
    };
    const send = (confirm: boolean) =>
      tenantRequest(tenantId, "/v1/parking/allocations", "POST", { ...body, confirm_short_notice: confirm });
    try {
      await send(false);
      return true;
    } catch (err) {
      if (!(err instanceof ApiError && err.code === "confirmation_required")) throw err;
      const ok = await modal.confirm({
        title: "Start before the card is ready",
        content: err.detail,
        okText: "Register anyway",
        cancelText: "Change the date",
      });
      if (!ok) return false;
      await send(true);
      return true;
    }
  }

  async function updateRegistration(values: Values, vehicleIdToUse: string, current: ParkedVehicle) {
    const changes: Record<string, unknown> = {};
    if (vehicleIdToUse !== current.vehicle_id) changes.vehicle_id = vehicleIdToUse;
    const choice = spaceChoice(values.space_id);
    if (choice.space_id && choice.space_id !== current.space_id) changes.space_id = choice.space_id;
    if (choice.zone_id && choice.zone_id !== ownZoneId) changes.zone_id = choice.zone_id;
    if (values.start_date !== current.start_date) changes.start_date = values.start_date;
    if ((values.end_date || null) !== current.end_date) changes.end_date = values.end_date || null;
    if ((values.card_code?.trim().toUpperCase() || null) !== (current.card_code ?? null)) {
      changes.card_code = values.card_code?.trim() ?? "";
    }
    if (Object.keys(changes).length) {
      await tenantRequest(tenantId, `/v1/parking/allocations/${current.allocation_id}`, "PATCH", changes);
    }
    return true;
  }

  async function save(values: Values) {
    setSaving(true);
    setError(null);
    try {
      const vehicleIdToUse = await saveVehicle(values);
      if (!vehicleIdToUse) return;
      const done = row ? await updateRegistration(values, vehicleIdToUse, row) : await addRegistration(values, vehicleIdToUse);
      if (!done) return;
      message.success(row ? "Registration saved." : "Registration added.");
      close();
      onSaved();
    } catch (err) {
      setError(errorMessage(err, "Could not save the registration. Please try again."));
    } finally {
      setSaving(false);
    }
  }

  return (
    <Modal
      title={row ? `Edit registration · ${formatPlate(row.plate)} · space ${row.space_number}` : "Add parking registration"}
      open={open}
      okText={row ? "Save" : "Add registration"}
      cancelText="Cancel"
      confirmLoading={saving}
      onOk={() => form.submit()}
      onCancel={close}
      width={640}
      destroyOnHidden
    >
      <Typography.Paragraph type="secondary">
        {row
          ? "Fix anything entered by mistake. Owner and company follow the vehicle. A wrong card code goes back to stock; for a lost or damaged card use Replace card on Parking cards."
          : "Register a vehicle on a space without a service request. The card is registered 1 day before the start date."}
      </Typography.Paragraph>
      {error && <Alert type="error" showIcon message={error} style={{ marginBottom: 16 }} />}
      <Form form={form} layout="vertical" initialValues={initialValues} onFinish={save} requiredMark={false}>
        <Divider titlePlacement="start" plain>
          Company and vehicle
        </Divider>
        <div className="registration-form-row">
          <Form.Item name="company_id" label="Company" rules={[{ required: true, message: "Choose the company" }]}>
            <Select
              showSearch={{ optionFilterProp: "label" }}
              placeholder="Choose a company"
              options={companies
                .filter((c) => c.is_active || c.id === row?.company_id)
                .map((c) => ({ value: c.id, label: c.name }))}
              onChange={() => {
                setMembers([]);
                setVehicles([]);
                form.setFieldsValue({ member_id: undefined, vehicle_id: undefined });
              }}
            />
          </Form.Item>
          <Form.Item name="member_id" label="Owner" rules={[{ required: true, message: "Choose the owner" }]}>
            <Select
              showSearch={{ optionFilterProp: "label" }}
              placeholder={companyId ? "Choose a member" : "Choose the company first"}
              disabled={!companyId}
              options={activeMembers.map((m) => ({ value: m.id, label: m.full_name }))}
              notFoundContent="No member in this company. Add one on Members."
              onChange={() => {
                setVehicles([]);
                form.setFieldsValue({ vehicle_id: undefined });
              }}
            />
          </Form.Item>
        </div>
        <Form.Item name="vehicle_id" label="Vehicle" rules={[{ required: true, message: "Choose the vehicle" }]}>
          <Select
            placeholder={memberId ? "Choose a vehicle" : "Choose the owner first"}
            disabled={!memberId}
            options={[
              ...memberVehicles.map((v) => ({
                value: v.id,
                label: `${formatPlate(v.plate)} · ${VEHICLE_TYPE_NAMES[v.vehicle_type]}${v.brand_model ? ` · ${v.brand_model}` : ""}`,
              })),
              { value: NEW_VEHICLE, label: "+ A vehicle not in Directory yet" },
            ]}
            onChange={() => {
              if (!editing) form.setFieldsValue({ space_id: ANY_SPACE });
            }}
          />
        </Form.Item>
        {vehicleId === NEW_VEHICLE && !editing && (
          <Form.Item name="new_type" label="Vehicle type" rules={[{ required: true, message: "Choose car or scooter" }]}>
            <Select
              placeholder="Car or scooter"
              options={(["car", "scooter"] as const).map((t) => ({ value: t, label: VEHICLE_TYPE_NAMES[t] }))}
              onChange={() => form.setFieldsValue({ space_id: ANY_SPACE })}
            />
          </Form.Item>
        )}
        {vehicleId && (
          <div className="registration-form-row">
            <Form.Item
              name="plate"
              label="Plate"
              rules={[{ required: true, whitespace: true, message: "Enter the plate" }]}
              extra={vehicleId === NEW_VEHICLE ? "Added to this owner in Directory." : "Fixes the plate in Directory."}
            >
              <Input placeholder="51A-123.45" />
            </Form.Item>
            <Form.Item name="brand_model" label="Make and model">
              <Input placeholder="Toyota Vios" />
            </Form.Item>
          </div>
        )}

        <Divider titlePlacement="start" plain>
          Space, dates and card
        </Divider>
        <Form.Item name="space_id" label="Space" rules={[{ required: true, message: "Choose a space" }]}>
          <Select
            showSearch={{ optionFilterProp: "label" }}
            placeholder={vehicleType ? `Choose a ${VEHICLE_TYPE_NAMES[vehicleType].toLowerCase()} space` : "Choose the vehicle first"}
            disabled={!vehicleType}
            options={[
              ...(editing ? [] : [{ value: ANY_SPACE, label: "Any free space (the first free one)" }]),
              ...capacityZones.map((z) => ({
                value: `${ZONE_PREFIX}${z.id}`,
                label: `${z.name} · any free place (${z.free_count} free)${z.id === ownCapacityZone ? " · this registration" : ""}`,
              })),
              ...typeSpaces.map((s) => ({
                value: s.id,
                label: spaceLabel(s, row?.space_id ?? null),
                disabled: s.status === "disabled" && s.id !== row?.space_id,
              })),
            ]}
          />
        </Form.Item>
        <div className="registration-form-row">
          <Form.Item name="start_date" label="Start date" rules={[{ required: true, message: "Choose a date" }]}>
            <Input type="date" />
          </Form.Item>
          <Form.Item name="end_date" label="End date (empty: no end)">
            <Input type="date" min={startDate} />
          </Form.Item>
        </div>
        <Form.Item
          name="card_code"
          label="Card code"
          extra={
            editing
              ? "Pick a card in stock or type a new code. Empty takes the card back to stock."
              : noCard
                ? "No card is issued now."
                : `${stockCards ? `${stockCards.length} ${stockCards.length === 1 ? "card" : "cards"} in stock. ` : ""}Pick one, or type the building's code to add a new card.`
          }
        >
          <AutoComplete
            allowClear
            disabled={!editing && noCard}
            placeholder={editing ? "No card" : "Next card in stock"}
            maxLength={40}
            options={[
              ...(row?.card_code ? [{ value: row.card_code, label: `${row.card_code} · this registration's card` }] : []),
              ...(stockCards ?? []).map((code) => ({ value: code, label: `${code} · in stock` })),
            ]}
            onSearch={setCardQuery}
            onFocus={() => setCardQuery("")}
            onSelect={() => setCardQuery("")}
            filterOption={(_, option) =>
              String(option?.value ?? "").toLowerCase().includes(cardQuery.trim().toLowerCase())
            }
            notFoundContent={stockCards?.length === 0 ? "No card in stock. Type the building's code to add it." : undefined}
          />
        </Form.Item>
        {!editing && (
          <Form.Item name="no_card" valuePropName="checked">
            <Checkbox>Issue no card yet</Checkbox>
          </Form.Item>
        )}
      </Form>
    </Modal>
  );
}
