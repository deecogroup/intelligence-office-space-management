"use client";

import { Alert, App, Button, Drawer, Dropdown, Empty, Form, Input, InputNumber, Select, Table } from "antd";
import type { TableColumnsType } from "antd";
import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { Chip, SectionHeader } from "@/components/ops";
import { ImportButton } from "@/features/imports/import-links";
import { tenantRequest, useDevTenant } from "@/features/dev-tenant";
import { ApiError, errorMessage } from "@/lib/api";
import { type Zone, VEHICLE_TYPE_NAMES, zoneSpacesHref } from "./types";

/**
 * Zones (DC-70, DC-98), Admin > Parking spaces > Zones. Staff manage parking by zone only:
 * add one with its number of places, rename it, change its places, change its vehicle type
 * while it has no spaces, or delete one whose spaces are all free. Code makes and numbers the
 * spaces (`B1-001`); renaming a zone renumbers them. A zone with past registrations is hidden,
 * not erased, so its history stays. Zones belong to BeBee, not to a customer, so the Ops Hub
 * company picker does not filter this list.
 */
/** A zone with a space held, booked or offered today cannot be deleted. A registration
 * starting much later the counts do not show; the API checks that and explains. */
function zoneInUse(zone: Zone): boolean {
  return zone.booked_count + zone.held_count + zone.offered_count > 0;
}

export function ParkingZonesPage() {
  const { message, modal } = App.useApp();
  const [tenantId] = useDevTenant();
  const [zones, setZones] = useState<Zone[] | null>(null);
  const [loading, setLoading] = useState(true);
  const [search, setSearch] = useState("");
  // The drawer: "new" to add a zone, a zone to edit it, null when closed.
  const [zoneForm, setZoneForm] = useState<Zone | "new" | null>(null);

  const fetchZones = useCallback(() => {
    return tenantRequest<Zone[]>(tenantId, "/v1/parking/zones")
      .then(setZones)
      .catch(() => message.error("Could not load the zones."))
      .finally(() => setLoading(false));
  }, [tenantId, message]);

  useEffect(() => {
    void fetchZones();
  }, [fetchZones]);

  function reload() {
    setLoading(true);
    void fetchZones();
  }

  function deleteZone(target: Zone) {
    modal.confirm({
      title: `Delete zone “${target.name}”?`,
      content: target.space_count
        ? `Its ${target.space_count} space${target.space_count === 1 ? "" : "s"} go with it. Past registrations and payment notices keep showing the zone, as “${target.name} (deleted …)”, and the name ${target.name} is free for a new zone.`
        : "It has no spaces, so nothing else changes.",
      okText: "Delete zone",
      okButtonProps: { danger: true },
      cancelText: "Cancel",
      onOk: async () => {
        try {
          await tenantRequest(tenantId, `/v1/parking/zones/${target.id}`, "DELETE");
          message.success(`Zone ${target.name} deleted.`);
          reload();
        } catch (error) {
          message.error(errorMessage(error, "Could not delete the zone. Please try again."));
        }
      },
    });
  }

  const needle = search.trim().toLowerCase();
  const rows = (zones ?? []).filter(
    (z) =>
      !needle ||
      z.name.toLowerCase().includes(needle) ||
      VEHICLE_TYPE_NAMES[z.vehicle_type].toLowerCase().includes(needle),
  );

  const columns: TableColumnsType<Zone> = [
    {
      title: "Zone",
      dataIndex: "name",
      render: (n: string, z) => (
        <Link href={zoneSpacesHref(z.id)} title={`Open the spaces of zone ${n}`}>
          <strong>{n}</strong>
        </Link>
      ),
    },
    { title: "Type", dataIndex: "vehicle_type", width: 120, render: (t: Zone["vehicle_type"]) => VEHICLE_TYPE_NAMES[t] },
    {
      title: "Places",
      dataIndex: "places",
      width: 110,
      align: "right",
      render: (places: number, z) => <Link href={zoneSpacesHref(z.id)}>{places}</Link>,
    },
    { title: "Held today", dataIndex: "held_count", width: 110, align: "right" },
    { title: "Free today", dataIndex: "free_count", width: 110, align: "right" },
    { title: "Blocked", dataIndex: "disabled_count", width: 100, align: "right" },
    {
      title: "Status",
      dataIndex: "status",
      width: 110,
      render: (status: Zone["status"]) =>
        status === "active" ? <Chip tone="active">Active</Chip> : <Chip tone="warn">Inactive</Chip>,
    },
    {
      title: "",
      key: "actions",
      width: 110,
      render: (_, z) => (
        <Dropdown
          trigger={["click"]}
          menu={{
            items: [
              { key: "edit", label: "Edit zone" },
              {
                key: "delete",
                label: zoneInUse(z) ? "Delete zone (only when all spaces are free)" : "Delete zone",
                danger: true,
                disabled: zoneInUse(z),
              },
            ],
            onClick: ({ key }) => (key === "edit" ? setZoneForm(z) : deleteZone(z)),
          }}
        >
          <Button size="small">Actions ▾</Button>
        </Dropdown>
      ),
    },
  ];

  return (
    <>
      <SectionHeader
        title="Zones"
        lead="Zones group parking spaces by vehicle type. Add a zone with its number of places; code numbers its spaces (B1-001). Click a zone to open its spaces."
        extra={<ImportButton kind="spaces" />}
        addLabel="Add zone"
        onAdd={() => setZoneForm("new")}
      />

      <div className="list-card">
        <div className="list-card-head">
          <span>{zones ? (zones.length === 1 ? "1 zone" : `${zones.length} zones`) : "Zones"}</span>
          <Input.Search
            aria-label="Search by zone name or type"
            style={{ width: 300 }}
            placeholder="Search by zone name or type"
            allowClear
            value={search}
            onChange={(e) => setSearch(e.target.value)}
          />
        </div>
        <Table<Zone>
          rowKey="id"
          columns={columns}
          dataSource={rows}
          loading={loading}
          pagination={false}
          locale={{ emptyText: <Empty description={needle ? "No zone matches." : "No zones yet."} /> }}
        />
      </div>

      <ZoneDrawer
        key={zoneForm === null || zoneForm === "new" ? "new" : zoneForm.id}
        tenantId={tenantId}
        open={zoneForm !== null}
        zone={zoneForm === "new" ? null : zoneForm}
        onClose={() => setZoneForm(null)}
        onSaved={() => {
          setZoneForm(null);
          reload();
        }}
      />
    </>
  );
}

type ZoneValues = {
  name: string;
  vehicle_type: Zone["vehicle_type"];
  capacity: number | null;
};

/** Same rule as the backend's `ZONE_PREFIX`: the name is the prefix of its space numbers. */
const ZONE_NAME_RULES = [
  { required: true, whitespace: true, message: "Enter the zone name" },
  {
    pattern: /^\s*[A-Z0-9]+(-[A-Z0-9]+)*\s*$/,
    message: "Use letters without accents, digits and single “-”, with no spaces, for example B1 or B2-XM",
  },
  { pattern: /[A-Z]/, message: "Include at least one letter, for example B1" },
];

/**
 * DC-70, DC-98: add a zone with its places, or change one. The name can always change (its
 * spaces are renumbered with it); the vehicle type only while the zone has no spaces, since
 * its spaces, registrations and queue follow it. Fewer places takes free ones away.
 */
function ZoneDrawer({
  tenantId,
  open,
  zone,
  onClose,
  onSaved,
}: {
  tenantId: string;
  open: boolean;
  /** The zone to edit, or null to add one. */
  zone: Zone | null;
  onClose: () => void;
  onSaved: (zone: Zone) => void;
}) {
  const { message } = App.useApp();
  const [form] = Form.useForm<ZoneValues>();
  const [saving, setSaving] = useState(false);
  const typeLocked = zone !== null && zone.space_count > 0;
  const name = (Form.useWatch("name", form) ?? "").trim();
  const renamed = zone !== null && zone.space_count > 0 && name !== "" && name !== zone.name;

  async function save(values: ZoneValues) {
    setSaving(true);
    const body: Record<string, unknown> = {};
    const newName = values.name.trim();
    if (!zone || newName !== zone.name) body.name = newName;
    if (!zone || values.vehicle_type !== zone.vehicle_type) body.vehicle_type = values.vehicle_type;
    if (!zone || (values.capacity != null && values.capacity !== zone.places)) body.capacity = values.capacity;
    try {
      const saved = zone
        ? await tenantRequest<Zone>(tenantId, `/v1/parking/zones/${zone.id}`, "PATCH", body)
        : await tenantRequest<Zone>(tenantId, "/v1/parking/zones", "POST", body);
      message.success(
        zone
          ? `Zone ${saved.name} saved with ${saved.places === 1 ? "1 place" : `${saved.places} places`}.`
          : `Zone ${saved.name} added with ${saved.places === 1 ? "1 place" : `${saved.places} places`}.`,
      );
      form.resetFields();
      onSaved(saved);
    } catch (error) {
      const text = errorMessage(error, "Could not save the zone. Please try again.");
      // A name already taken is a 409 and belongs to the name. A refused change of places (too
      // few free, HTTP 422) belongs to Places, even when the name changed too.
      const nameTaken = error instanceof ApiError && error.status === 409;
      const field = !nameTaken && body.capacity !== undefined ? "capacity" : "name";
      form.setFields([{ name: field, errors: [text] }]);
    } finally {
      setSaving(false);
    }
  }

  return (
    <Drawer
      title={zone ? `Edit zone ${zone.name}` : "Add zone"}
      open={open}
      onClose={onClose}
      size={460}
      destroyOnHidden
      footer={
        <div className="spaces-drawer-footer">
          <Button onClick={onClose}>Cancel</Button>
          <Button type="primary" loading={saving} onClick={() => form.submit()}>
            {zone ? "Save zone" : "Add zone"}
          </Button>
        </div>
      }
    >
      <p className="ops-note spaces-drawer-lead">
        A zone groups the places for one vehicle type. Code numbers its spaces from the zone name: zone B1 has B1-001,
        B1-002 and so on.
      </p>
      <Form
        form={form}
        layout="vertical"
        onFinish={save}
        initialValues={
          zone ? { name: zone.name, vehicle_type: zone.vehicle_type, capacity: zone.places } : { capacity: null }
        }
      >
        <Form.Item
          name="name"
          label="Zone name"
          normalize={(value: string) => value.toUpperCase()}
          rules={ZONE_NAME_RULES}
          extra="The prefix of its space numbers. Letters without accents, digits and “-”, at most 12 characters. Saved in capitals."
        >
          <Input maxLength={12} placeholder="For example B1" autoFocus />
        </Form.Item>
        {renamed && (
          <Alert
            type="warning"
            showIcon
            style={{ marginBottom: 16 }}
            title={`Renaming renumbers the zone's ${zone.space_count === 1 ? "space" : `${zone.space_count} spaces`}: ${zone.name}-001 becomes ${name}-001.`}
            description="Texts already written (drafts, offers, confirmations) keep the old numbers."
          />
        )}
        <Form.Item
          name="vehicle_type"
          label="Vehicle type"
          rules={[{ required: true, message: "Choose a vehicle type" }]}
          extra={
            typeLocked
              ? `This zone has ${zone.space_count === 1 ? "1 space" : `${zone.space_count} spaces`}, so its type stays.`
              : undefined
          }
        >
          <Select
            disabled={typeLocked}
            placeholder="Cars or scooters"
            options={(["car", "scooter"] as const).map((t) => ({ value: t, label: VEHICLE_TYPE_NAMES[t] }))}
          />
        </Form.Item>
        <Form.Item
          name="capacity"
          label="Places"
          rules={[{ required: true, message: "Enter the number of places" }]}
          extra={
            zone
              ? "More places puts blocked places back first, then adds new numbers. Fewer places takes free ones away from the top; places in use, booked or held stay."
              : "The spaces are made at once, numbered from 001."
          }
        >
          <InputNumber min={zone ? 0 : 1} max={500} precision={0} style={{ width: 160 }} />
        </Form.Item>
      </Form>
    </Drawer>
  );
}
