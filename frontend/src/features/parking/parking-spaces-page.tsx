"use client";

import { App, Button, Drawer, Dropdown, Form, Input, Modal, Select, Table } from "antd";
import type { TableColumnsType } from "antd";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import { Chip, SectionHeader } from "@/components/ops";
import { ImportButton } from "@/features/imports/import-links";
import { tenantRequest, useDevTenant } from "@/features/dev-tenant";
import { errorMessage } from "@/lib/api";
import { formatPlate } from "@/lib/plate";
import { CardStatusChip } from "./parking-cards-page";
import {
  type ParkingSpace,
  type Zone,
  VEHICLE_TYPE_NAMES,
  cardHref,
  formatDate,
  formatDay,
  spaceRegistrationHref,
} from "./types";

/**
 * Parking spaces (US-21 #62), Admin > Parking. Layout of the "Parking spaces" board of the
 * Operations App in ui-ux-template.html, with v1 data: the spaces with today's holder and
 * card, narrowed by a searchable zone picker (DC-70; zones themselves are managed on the
 * Zones tab). Scooter spaces are numbered like car spaces
 * (BeBee confirmed), so there is no capacity-only zone, shared pool or visitor tile. Add
 * opens a side drawer and Block asks for a reason, as on the batch 3 "add parking space"
 * board. Card actions stay on the Parking cards page; the card links there.
 */

function zoneLine(zone: Zone) {
  const parts = [`${zone.held_count} held`, `${zone.free_count} free`];
  if (zone.booked_count) parts.push(`${zone.booked_count} booked from a later day`);
  if (zone.offered_count) parts.push(`${zone.offered_count} held for the waitlist`);
  parts.push(`${zone.disabled_count} blocked`);
  const spaces = zone.space_count === 1 ? "1 space" : `${zone.space_count} spaces`;
  return `${spaces}: ${parts.join(", ")}`;
}

function HolderCell({ space }: { space: ParkingSpace }) {
  if (space.holder) {
    return (
      <Link href={spaceRegistrationHref(space.id, space.holder?.company_id)} title="Open this registration on Registration">
        {space.holder.company_name} · {formatPlate(space.holder.plate)}
        <div className="ops-note">{space.holder.member_name}</div>
      </Link>
    );
  }
  if (space.status === "disabled") return <span className="ops-note">{space.disabled_reason}</span>;
  if (space.booked_from) {
    return (
      <Link href={spaceRegistrationHref(space.id, space.booked?.company_id)} title="Open this registration on Registration">
        Booked from {formatDate(space.booked_from)}
        {space.booked && (
          <div className="ops-note">
            {space.booked.company_name} · {formatPlate(space.booked.plate)}
          </div>
        )}
      </Link>
    );
  }
  if (space.hold) {
    return space.hold.status === "confirmed" ? (
      <>Held for the waitlist · accepted, waiting for approval</>
    ) : (
      <>Held for the waitlist until {formatDay(space.hold.expires_at)}</>
    );
  }
  return <span className="ops-note">Free</span>;
}

function CardCell({ space }: { space: ParkingSpace }) {
  // Before a booked registration starts, its card is already issued on approval.
  const registration = space.holder ?? space.booked;
  const code = registration?.card_code;
  const status = registration?.card_status;
  if (!code || !status) return <span className="ops-note">No card</span>;
  return (
    <span className="spaces-card">
      <Link href={cardHref(code)} title="Open on Parking cards">
        {code}
      </Link>
      <CardStatusChip status={status} />
    </span>
  );
}

export function ParkingSpacesPage() {
  const { message } = App.useApp();
  const [tenantId] = useDevTenant();
  const [zones, setZones] = useState<Zone[] | null>(null);
  // `?zone=<id>` (links from the Zones tab) opens the spaces of that zone.
  const linkedZone = useSearchParams().get("zone");
  const [zoneId, setZoneId] = useState<string | null>(linkedZone);
  // Following another zone link (or the plain Spaces tab) while the page is open.
  const [shownLink, setShownLink] = useState(linkedZone);
  if (shownLink !== linkedZone) {
    setShownLink(linkedZone);
    setZoneId(linkedZone);
  }
  const [spaces, setSpaces] = useState<ParkingSpace[]>([]);
  const [search, setSearch] = useState("");
  const [loading, setLoading] = useState(true);
  const [adding, setAdding] = useState(false);
  const [blocking, setBlocking] = useState<ParkingSpace | null>(null);
  const fetchData = useCallback(() => {
    // Always every space: the Ops Hub company picker does not filter this list, or a space
    // just added (free, so held by no company) would vanish from it.
    return Promise.all([
      tenantRequest<Zone[]>(tenantId, "/v1/parking/zones"),
      tenantRequest<ParkingSpace[]>(tenantId, "/v1/parking/spaces"),
    ])
      .then(([zoneRows, spaceRows]) => {
        setZones(zoneRows);
        setSpaces(spaceRows);
        setZoneId((current) =>
          current && zoneRows.some((z) => z.id === current) ? current : null,
        );
      })
      .catch(() => message.error("Could not load the parking spaces."))
      .finally(() => setLoading(false));
  }, [tenantId, message]);

  useEffect(() => {
    void fetchData();
  }, [fetchData]);

  function reload() {
    setLoading(true);
    void fetchData();
  }

  async function unblock(space: ParkingSpace) {
    try {
      await tenantRequest(tenantId, `/v1/parking/spaces/${space.id}/enable`, "POST");
      message.success(`Space ${space.number} is in use again.`);
      reload();
    } catch (error) {
      message.error(errorMessage(error, "Could not unblock the space. Please try again."));
    }
  }

  const zone = zones?.find((z) => z.id === zoneId) ?? null;
  const needle = search.trim().toLowerCase();
  const plateNeedle = needle.replace(/[\s.\-]/g, "");
  const rows = spaces.filter((s) => {
    if (zoneId && s.zone_id !== zoneId) return false;
    if (!needle) return true;
    const h = s.holder;
    return (
      s.number.toLowerCase().includes(needle) ||
      (h !== null &&
        (h.company_name.toLowerCase().includes(needle) ||
          h.member_name.toLowerCase().includes(needle) ||
          (plateNeedle !== "" && h.plate.toLowerCase().replace(/[\s.\-]/g, "").includes(plateNeedle))))
    );
  });

  const columns: TableColumnsType<ParkingSpace> = [
    {
      title: "Space",
      dataIndex: "number",
      width: 100,
      // A held or booked space opens its registration; a free one has nothing to show there.
      render: (n: string, s) =>
        s.holder || s.booked_from ? (
          <Link href={spaceRegistrationHref(s.id, s.holder?.company_id)} title="Open the registration of this space">
            <strong>{n}</strong>
          </Link>
        ) : (
          <strong>{n}</strong>
        ),
    },
    { title: "Zone", dataIndex: "zone_name", width: 90 },
    { title: "Type", dataIndex: "vehicle_type", width: 90, render: (t: ParkingSpace["vehicle_type"]) => VEHICLE_TYPE_NAMES[t] },
    { title: "Holder", key: "holder", render: (_, s) => <HolderCell space={s} /> },
    { title: "Card", key: "card", width: 150, render: (_, s) => <CardCell space={s} /> },
    {
      title: "Status",
      dataIndex: "status",
      width: 100,
      render: (status: ParkingSpace["status"]) =>
        status === "active" ? <Chip tone="active">Active</Chip> : <Chip tone="warn">Blocked</Chip>,
    },
    {
      title: "",
      key: "actions",
      width: 110,
      render: (_, s) => (
        <Dropdown
          trigger={["click"]}
          menu={{
            items:
              s.status === "active"
                ? [{ key: "block", label: "Block space", danger: true }]
                : [{ key: "unblock", label: "Unblock space" }],
            onClick: ({ key }) => (key === "block" ? setBlocking(s) : void unblock(s)),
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
        title="Parking spaces"
        lead="Car and scooter spaces BeBee allocates by month. Each space has a number within its zone."
        extra={<ImportButton kind="spaces" />}
        addLabel="Add parking space"
        onAdd={() => setAdding(true)}
      />

      <div className="list-card">
        <div className="list-card-head">
          <span>{zone ? `${VEHICLE_TYPE_NAMES[zone.vehicle_type]} spaces, zone ${zone.name}` : "Spaces in all zones"}</span>
          <Select
            aria-label="Search zone"
            style={{ width: 240, marginLeft: "auto" }}
            showSearch={{ optionFilterProp: "label" }}
            allowClear
            placeholder="All zones"
            value={zoneId ?? undefined}
            onChange={(value?: string) => {
              setZoneId(value ?? null);
              setSearch("");
            }}
            options={(zones ?? []).map((z) => ({
              value: z.id,
              label: `${z.name} · ${VEHICLE_TYPE_NAMES[z.vehicle_type]}${z.status === "inactive" ? " (closed)" : ""}`,
            }))}
            notFoundContent="No zone matches."
          />
          <Input.Search
            aria-label="Search by space or holder"
            style={{ width: 300 }}
            allowClear
            placeholder="Search by space or holder"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
          />
        </div>
        <Table<ParkingSpace>
          rowKey="id"
          loading={loading}
          dataSource={rows}
          columns={columns}
          pagination={{ pageSize: 50, hideOnSinglePage: true }}
          scroll={{ x: 760 }}
          locale={{ emptyText: needle ? "No space matches." : zone ? "No spaces in this zone." : "No spaces yet." }}
        />
        <p className="ops-note spaces-foot">
          {zone ? `Zone ${zone.name}, ${zoneLine(zone)}. ` : ""}Showing {rows.length} of{" "}
          {zone ? zone.space_count : spaces.length} spaces. Holder and card are for today.
        </p>
      </div>

      <AddSpaceDrawer
        tenantId={tenantId}
        open={adding}
        zones={zones ?? []}
        zoneId={zoneId}
        onClose={() => setAdding(false)}
        onAdded={(space) => {
          setAdding(false);
          setZoneId(space.zone_id);
          reload();
        }}
      />
      <BlockModal
        key={blocking?.id ?? "closed"}
        tenantId={tenantId}
        space={blocking}
        onClose={() => setBlocking(null)}
        onBlocked={() => {
          setBlocking(null);
          reload();
        }}
      />
    </>
  );
}

function AddSpaceDrawer({
  tenantId,
  open,
  zones,
  zoneId,
  onClose,
  onAdded,
}: {
  tenantId: string;
  open: boolean;
  zones: Zone[];
  zoneId: string | null;
  onClose: () => void;
  onAdded: (space: ParkingSpace) => void;
}) {
  const { message } = App.useApp();
  const [form] = Form.useForm<{ zone_id: string; number: string }>();
  const [saving, setSaving] = useState(false);
  const chosenId = Form.useWatch("zone_id", form);
  const chosen = zones.find((z) => z.id === chosenId);

  async function save(values: { zone_id: string; number: string }) {
    setSaving(true);
    try {
      const space = await tenantRequest<ParkingSpace>(tenantId, "/v1/parking/spaces", "POST", {
        zone_id: values.zone_id,
        number: values.number.trim(),
      });
      message.success(`Space ${space.number} added to zone ${space.zone_name}.`);
      form.resetFields();
      onAdded(space);
    } catch (error) {
      form.setFields([{ name: "number", errors: [errorMessage(error, "Could not add the space. Please try again.")] }]);
    } finally {
      setSaving(false);
    }
  }

  return (
    <Drawer
      title="Add parking space"
      open={open}
      onClose={onClose}
      size={460}
      destroyOnHidden
      footer={
        <div className="spaces-drawer-footer">
          <Button onClick={onClose}>Cancel</Button>
          <Button type="primary" loading={saving} onClick={() => form.submit()}>
            Add space
          </Button>
        </div>
      }
    >
      <p className="ops-note spaces-drawer-lead">Each space has a number, unique within its zone. The zone sets the vehicle type.</p>
      <Form form={form} layout="vertical" onFinish={save} initialValues={{ zone_id: zoneId ?? undefined }}>
        <Form.Item name="zone_id" label="Zone" rules={[{ required: true, message: "Choose a zone" }]}>
          <Select
            options={zones.map((z) => ({ value: z.id, label: `${z.name} · ${VEHICLE_TYPE_NAMES[z.vehicle_type]}` }))}
          />
        </Form.Item>
        <Form.Item label="Type">
          <Input value={chosen ? VEHICLE_TYPE_NAMES[chosen.vehicle_type] : ""} disabled placeholder="From the zone" />
        </Form.Item>
        <Form.Item
          name="number"
          label="Space number"
          extra="Letters without accents, digits, “-” or “.”, with at least one digit. Saved in capitals."
          normalize={(value: string) => value.toUpperCase()}
          rules={[
            { required: true, whitespace: true, message: "Enter the space number" },
            // Same rule as the backend's SPACE_NUMBER.
            {
              pattern: /^\s*[A-Z0-9.-]*[0-9][A-Z0-9.-]*\s*$/,
              message: "This is not a space number, for example C1-06",
            },
          ]}
        >
          <Input maxLength={20} placeholder={chosen ? `For example ${chosen.name}-10` : "For example C1-10"} />
        </Form.Item>
      </Form>
      <p className="ops-note">A new space is active and offered from today.</p>
    </Drawer>
  );
}

function BlockModal({
  tenantId,
  space,
  onClose,
  onBlocked,
}: {
  tenantId: string;
  space: ParkingSpace | null;
  onClose: () => void;
  onBlocked: () => void;
}) {
  const { message } = App.useApp();
  const [form] = Form.useForm<{ reason: string }>();
  const [saving, setSaving] = useState(false);
  if (!space) return null;

  async function save({ reason }: { reason: string }) {
    if (!space) return;
    setSaving(true);
    try {
      await tenantRequest(tenantId, `/v1/parking/spaces/${space.id}/disable`, "POST", { reason: reason.trim() });
      message.success(`Space ${space.number} is blocked.`);
      onBlocked();
    } catch (error) {
      form.setFields([{ name: "reason", errors: [errorMessage(error, "Could not block the space. Please try again.")] }]);
    } finally {
      setSaving(false);
    }
  }

  return (
    <Modal
      title={`Block “${space.number}”?`}
      open
      okText="Block space"
      okButtonProps={{ danger: true }}
      cancelText="Cancel"
      confirmLoading={saving}
      onOk={() => form.submit()}
      onCancel={onClose}
      destroyOnHidden
    >
      <p>A blocked space is not offered to anyone. History is kept for parking and billing. You can unblock it later.</p>
      <Form form={form} layout="vertical" onFinish={save}>
        <Form.Item
          name="reason"
          label="Reason"
          rules={[{ required: true, whitespace: true, message: "Enter a reason, for example: pillar repair" }]}
        >
          <Input maxLength={300} placeholder="For example: pillar repair" autoFocus />
        </Form.Item>
      </Form>
    </Modal>
  );
}
