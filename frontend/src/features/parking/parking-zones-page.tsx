"use client";

import { App, Button, Drawer, Dropdown, Empty, Form, Input, Select, Table } from "antd";
import type { TableColumnsType } from "antd";
import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { Chip, SectionHeader } from "@/components/ops";
import { ImportButton } from "@/features/imports/import-links";
import { tenantRequest, useDevTenant } from "@/features/dev-tenant";
import { errorMessage } from "@/lib/api";
import { type Zone, VEHICLE_TYPE_NAMES, zoneSpacesHref } from "./types";

/**
 * Zones (DC-70), Admin > Parking spaces > Zones. Only manages the zones themselves: add one,
 * rename it, change its vehicle type while it has no spaces, or delete one that has no spaces.
 * Spaces inside a zone are added and blocked on the Spaces tab. Zones belong to BeBee, not to
 * a customer, so the Ops Hub company picker does not filter this list.
 */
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
      content: "Use this for a zone added by mistake. It has no spaces, so nothing else changes.",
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
      width: 100,
      align: "right",
      render: (count: number, z) => <Link href={zoneSpacesHref(z.id)}>{count}</Link>,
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
                label: z.space_count ? "Delete zone (only when it has no spaces)" : "Delete zone",
                danger: true,
                disabled: z.space_count > 0,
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

type ZoneValues = { name: string; vehicle_type: Zone["vehicle_type"] };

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
    const body = { name: values.name.trim(), vehicle_type: values.vehicle_type };
    try {
      const saved = zone
        ? await tenantRequest<Zone>(tenantId, `/v1/parking/zones/${zone.id}`, "PATCH", body)
        : await tenantRequest<Zone>(tenantId, "/v1/parking/zones", "POST", body);
      message.success(zone ? `Zone ${saved.name} saved.` : `Zone ${saved.name} added. Add its spaces next.`);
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
        initialValues={zone ? { name: zone.name, vehicle_type: zone.vehicle_type } : undefined}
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
      </Form>
      {!zone && <p className="ops-note">A new zone has no spaces. Add them on the Spaces tab with “Add parking space”.</p>}
    </Drawer>
  );
}
