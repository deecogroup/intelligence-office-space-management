"use client";

import { App, Button, Drawer, Dropdown, Empty, Form, Input, InputNumber, Select, Switch, Table } from "antd";
import type { TableColumnsType } from "antd";
import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { Chip, SectionHeader } from "@/components/ops";
import { ImportButton } from "@/features/imports/import-links";
import { tenantRequest, useDevTenant } from "@/features/dev-tenant";
import { errorMessage } from "@/lib/api";
import { type Zone, VEHICLE_TYPE_NAMES, zoneCapacity, zoneSpacesHref } from "./types";

/**
 * Zones (DC-70), Admin > Parking spaces > Zones. Only manages the zones themselves: add one,
 * rename it, change its vehicle type while it has no spaces, or delete one whose spaces are all
 * free. A zone with past registrations is hidden, not erased, so its history stays.
 * Spaces inside a zone are added and blocked on the Spaces tab. Zones belong to BeBee, not to
 * a customer, so the Ops Hub company picker does not filter this list.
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
      title: "Spaces",
      dataIndex: "space_count",
      width: 130,
      align: "right",
      // A capacity-only zone shows its number of places, not its spaces.
      render: (count: number, z) => (
        <Link href={zoneSpacesHref(z.id)}>{z.capacity_only ? `${zoneCapacity(z)} places` : count}</Link>
      ),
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
        lead="Zones group parking spaces by vehicle type. Add, rename or delete a zone here. Click a zone to open its spaces."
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
  capacity_only?: boolean;
  capacity?: number | null;
};

/**
 * DC-70: add a zone, or fix one added by mistake. The name can always change; the vehicle
 * type only while the zone has no spaces, since its spaces, registrations and queue follow it.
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

  async function save(values: ZoneValues) {
    setSaving(true);
    const capacityOnly = !!values.capacity_only;
    const body: Record<string, unknown> = { name: values.name.trim(), vehicle_type: values.vehicle_type };
    if (zone) {
      if (capacityOnly !== zone.capacity_only) body.capacity_only = capacityOnly;
      if (capacityOnly && values.capacity != null && values.capacity !== zoneCapacity(zone)) {
        body.capacity = values.capacity;
      }
    } else if (capacityOnly) {
      body.capacity_only = true;
      body.capacity = values.capacity;
    }
    try {
      const saved = zone
        ? await tenantRequest<Zone>(tenantId, `/v1/parking/zones/${zone.id}`, "PATCH", body)
        : await tenantRequest<Zone>(tenantId, "/v1/parking/zones", "POST", body);
      message.success(
        zone
          ? `Zone ${saved.name} saved.`
          : saved.capacity_only
            ? `Zone ${saved.name} added with ${zoneCapacity(saved)} places.`
            : `Zone ${saved.name} added. Add its spaces next.`,
      );
      form.resetFields();
      onSaved(saved);
    } catch (error) {
      form.setFields([{ name: "name", errors: [errorMessage(error, "Could not save the zone. Please try again.")] }]);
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
        A zone groups spaces for one vehicle type. Its name is unique. The type can change only while the zone has no
        spaces.
      </p>
      <Form
        form={form}
        layout="vertical"
        onFinish={save}
        initialValues={
          zone
            ? {
                name: zone.name,
                vehicle_type: zone.vehicle_type,
                capacity_only: zone.capacity_only,
                capacity: zoneCapacity(zone),
              }
            : { capacity_only: false }
        }
      >
        <Form.Item
          name="name"
          label="Zone name"
          rules={[{ required: true, whitespace: true, message: "Enter the zone name" }]}
        >
          <Input maxLength={50} placeholder="For example C3" autoFocus />
        </Form.Item>
        <Form.Item
          name="vehicle_type"
          label="Type"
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
          name="capacity_only"
          label="Managed by capacity"
          valuePropName="checked"
          extra="For a zone where it does not matter which space someone has, such as scooters: give the number of places and a free place is picked for each registration."
        >
          <Switch />
        </Form.Item>
        <Form.Item noStyle shouldUpdate={(a, b) => a.capacity_only !== b.capacity_only}>
          {({ getFieldValue }) =>
            getFieldValue("capacity_only") ? (
              <Form.Item
                name="capacity"
                label="Number of places"
                rules={[{ required: true, message: "Enter the number of places" }]}
                extra={
                  zone
                    ? "Fewer places takes free ones away; places in use, booked or held stay."
                    : "The places are made at once."
                }
              >
                <InputNumber min={zone ? 0 : 1} max={500} precision={0} style={{ width: 160 }} />
              </Form.Item>
            ) : null
          }
        </Form.Item>
      </Form>
      {!zone && (
        <p className="ops-note">
          A zone not managed by capacity has no spaces yet. Add them on the Spaces tab with “Add parking spaces”.
        </p>
      )}
    </Drawer>
  );
}
