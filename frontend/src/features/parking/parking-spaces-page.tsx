"use client";

import { App, Button, Drawer, Dropdown, Form, Input, Modal, Radio, Select, Table } from "antd";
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
  type SpaceBulkActionResult,
  type Zone,
  VEHICLE_TYPE_NAMES,
  cardHref,
  formatDate,
  formatDay,
  spaceRegistrationHref,
  zoneCapacity,
} from "./types";

/**
 * Parking spaces (US-21 #62), Admin > Parking. Layout of the "Parking spaces" board of the
 * Operations App in ui-ux-template.html, with v1 data: the spaces with today's holder and
 * card, narrowed by a searchable zone picker (DC-70; zones themselves are managed on the
 * Zones tab). Add opens a side drawer (one space or a range, DC-70) and Block asks for a
 * reason, as on the batch 3 "add parking space" board. Ticked spaces are blocked,
 * unblocked or deleted together (DC-70). A capacity-only zone (DC-70) lists only its places
 * in use, booked, held or blocked; its free places are a count, not rows. Card actions stay
 * on the Parking cards page; the card links there.
 */

function zoneLine(zone: Zone) {
  const parts = [`${zone.held_count} held`, `${zone.free_count} free`];
  if (zone.booked_count) parts.push(`${zone.booked_count} booked`);
  if (zone.offered_count) parts.push(`${zone.offered_count} for waitlist`);
  if (zone.disabled_count) parts.push(`${zone.disabled_count} blocked`);
  return `Zone ${zone.name}: ${parts.join(", ")}`;
}

function HolderCell({ space }: { space: ParkingSpace }) {
  if (space.holder) {
    return (
      <Link href={spaceRegistrationHref(space, space.holder?.company_id)} title="Open this registration on Registration">
        {space.holder.company_name} · {formatPlate(space.holder.plate)}
        <div className="ops-note">{space.holder.member_name}</div>
      </Link>
    );
  }
  if (space.status === "disabled") return <span className="ops-note">{space.disabled_reason}</span>;
  if (space.booked_from) {
    return (
      <Link href={spaceRegistrationHref(space, space.booked?.company_id)} title="Open this registration on Registration">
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
  const { message, modal } = App.useApp();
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
  // The spaces to block: one from its Actions menu, or the ticked ones.
  const [blocking, setBlocking] = useState<ParkingSpace[] | null>(null);
  const [selected, setSelected] = useState<string[]>([]);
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

  /** Report a bulk action: what changed, and each space left as it was with the reason. */
  function report(result: SpaceBulkActionResult, did: string) {
    if (result.done.length) {
      message.success(`${result.done.length === 1 ? "1 space" : `${result.done.length} spaces`} ${did}.`);
    }
    if (result.refused.length) {
      modal.warning({
        title: `${result.refused.length === 1 ? "1 space was" : `${result.refused.length} spaces were`} left as they were`,
        width: 560,
        content: (
          <ul className="spaces-refused">
            {result.refused.map((r) => (
              <li key={r.number}>
                <strong>{r.number}</strong>: {r.reason}
              </li>
            ))}
          </ul>
        ),
      });
    }
    setSelected([]);
    reload();
  }

  async function bulk(path: "bulk-enable" | "bulk-delete", ids: string[], did: string) {
    try {
      const result = await tenantRequest<SpaceBulkActionResult>(tenantId, `/v1/parking/spaces/${path}`, "POST", {
        space_ids: ids,
      });
      report(result, did);
    } catch (error) {
      message.error(errorMessage(error, "Could not change the spaces. Please try again."));
    }
  }

  function confirmDelete(ids: string[]) {
    modal.confirm({
      title: `Delete ${ids.length === 1 ? "this space" : `${ids.length} spaces`}?`,
      content:
        "Only for spaces added by mistake. A space that ever had a registration or a waitlist offer is kept; block it instead.",
      okText: "Delete",
      okButtonProps: { danger: true },
      cancelText: "Cancel",
      onOk: () => bulk("bulk-delete", ids, "deleted"),
    });
  }

  const zone = zones?.find((z) => z.id === zoneId) ?? null;
  const needle = search.trim().toLowerCase();
  const plateNeedle = needle.replace(/[\s.\-]/g, "");
  // Capacity zones list only their places in use; their free places are summed up instead.
  const capacityNotes = (zones ?? [])
    .filter((z) => z.capacity_only)
    .map((z) => ({ id: z.id, name: z.name, free: z.free_count, total: zoneCapacity(z) }));
  const capacityZones = new Set((zones ?? []).filter((z) => z.capacity_only).map((z) => z.id));
  const rows = spaces.filter((s) => {
    if (zoneId && s.zone_id !== zoneId) return false;
    // A capacity-only zone's free places are counted, not listed.
    if (capacityZones.has(s.zone_id) && s.status === "active" && !s.holder && !s.booked_from && !s.hold) {
      return false;
    }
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
          <Link href={spaceRegistrationHref(s, s.holder?.company_id)} title="Open the registration of this space">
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
                ? [
                    { key: "block", label: "Block space", danger: true },
                    { key: "delete", label: "Delete space (added by mistake)", danger: true },
                  ]
                : [
                    { key: "unblock", label: "Unblock space" },
                    { key: "delete", label: "Delete space (added by mistake)", danger: true },
                  ],
            onClick: ({ key }) =>
              key === "block"
                ? setBlocking([s])
                : key === "delete"
                  ? confirmDelete([s.id])
                  : void bulk("bulk-enable", [s.id], "back in use"),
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
        addLabel="Add parking spaces"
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
        <div className="spaces-summary" aria-label="Summary">
          <span>
            Showing <strong>{rows.length}</strong> of {zone ? zone.space_count : spaces.length} spaces
          </span>
          {zone && (
            <span>
              {zoneLine(zone)}
              {zone.capacity_only && <span className="spaces-summary-label"> (free places are not listed below)</span>}
            </span>
          )}
          {!zone && capacityNotes.length > 0 && (
            <span className="spaces-summary-capacity">
              <span className="spaces-summary-label">Free places in capacity zones (not listed below):</span>
              {capacityNotes.map((z) => (
                <span key={z.id} className="spaces-summary-pill">
                  {z.name}: <strong>{z.free}</strong> of {z.total} free
                </span>
              ))}
            </span>
          )}
        </div>
        {selected.length > 0 && (
          <div className="spaces-bulk-bar" role="region" aria-label="Selected spaces">
            <strong>{selected.length === 1 ? "1 space selected" : `${selected.length} spaces selected`}</strong>
            <Button size="small" danger onClick={() => setBlocking(spaces.filter((s) => selected.includes(s.id)))}>
              Block
            </Button>
            <Button size="small" onClick={() => void bulk("bulk-enable", selected, "back in use")}>
              Unblock
            </Button>
            <Button size="small" danger onClick={() => confirmDelete(selected)}>
              Delete
            </Button>
            <Button size="small" type="link" onClick={() => setSelected([])}>
              Clear selection
            </Button>
          </div>
        )}
        <Table<ParkingSpace>
          rowKey="id"
          rowSelection={{
            selectedRowKeys: selected,
            onChange: (keys) => setSelected(keys as string[]),
            preserveSelectedRowKeys: false,
          }}
          loading={loading}
          dataSource={rows}
          columns={columns}
          pagination={{ pageSize: 50, hideOnSinglePage: true }}
          scroll={{ x: 760 }}
          locale={{ emptyText: needle ? "No space matches." : zone ? "No spaces in this zone." : "No spaces yet." }}
        />
      </div>

      <AddSpaceDrawer
        tenantId={tenantId}
        open={adding}
        zones={(zones ?? []).filter((z) => !z.capacity_only)}
        zoneId={zoneId && !capacityZones.has(zoneId) ? zoneId : null}
        onClose={() => setAdding(false)}
        onAdded={(addedZoneId) => {
          setAdding(false);
          setZoneId(addedZoneId);
          reload();
        }}
      />
      <BlockModal
        key={blocking?.map((s) => s.id).join() ?? "closed"}
        tenantId={tenantId}
        spaces={blocking}
        onClose={() => setBlocking(null)}
        onBlocked={(result) => {
          setBlocking(null);
          report(result, "blocked");
        }}
      />
    </>
  );
}

type AddValues = { zone_id: string; mode: "one" | "range"; number?: string; first?: string; last?: string };

// Same rule as the backend's SPACE_NUMBER.
const SPACE_NUMBER_RULES = [
  { required: true, whitespace: true, message: "Enter the space number" },
  { pattern: /^\s*[A-Z0-9.-]*[0-9][A-Z0-9.-]*\s*$/, message: "This is not a space number, for example C1-06" },
];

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
  /** Numbered zones only: a capacity-only zone gets its places from its capacity. */
  zones: Zone[];
  zoneId: string | null;
  onClose: () => void;
  onAdded: (zoneId: string) => void;
}) {
  const { message } = App.useApp();
  const [form] = Form.useForm<AddValues>();
  const [saving, setSaving] = useState(false);
  const chosenId = Form.useWatch("zone_id", form);
  const mode = Form.useWatch("mode", form) ?? "one";
  const chosen = zones.find((z) => z.id === chosenId);

  async function save(values: AddValues) {
    setSaving(true);
    try {
      if (values.mode === "range") {
        const result = await tenantRequest<{ added: string[]; duplicates: string[] }>(
          tenantId,
          "/v1/parking/spaces/range",
          "POST",
          { zone_id: values.zone_id, first: values.first?.trim(), last: values.last?.trim() },
        );
        const skipped = result.duplicates.length
          ? ` ${result.duplicates.length} already in the zone: ${result.duplicates.slice(0, 5).join(", ")}${result.duplicates.length > 5 ? "…" : ""}.`
          : "";
        message.success(`${result.added.length} spaces added.${skipped}`);
      } else {
        const space = await tenantRequest<ParkingSpace>(tenantId, "/v1/parking/spaces", "POST", {
          zone_id: values.zone_id,
          number: values.number?.trim(),
        });
        message.success(`Space ${space.number} added to zone ${space.zone_name}.`);
      }
      form.resetFields();
      onAdded(values.zone_id);
    } catch (error) {
      const field = values.mode === "range" ? "first" : "number";
      form.setFields([{ name: field, errors: [errorMessage(error, "Could not add the spaces. Please try again.")] }]);
    } finally {
      setSaving(false);
    }
  }

  return (
    <Drawer
      title="Add parking spaces"
      open={open}
      onClose={onClose}
      size={460}
      destroyOnHidden
      footer={
        <div className="spaces-drawer-footer">
          <Button onClick={onClose}>Cancel</Button>
          <Button type="primary" loading={saving} onClick={() => form.submit()}>
            {mode === "range" ? "Add spaces" : "Add space"}
          </Button>
        </div>
      }
    >
      <p className="ops-note spaces-drawer-lead">
        Each space has a number, unique within its zone. The zone sets the vehicle type. For a zone managed by capacity,
        set its number of places on the Zones tab instead.
      </p>
      <Form form={form} layout="vertical" onFinish={save} initialValues={{ zone_id: zoneId ?? undefined, mode: "one" }}>
        <Form.Item name="zone_id" label="Zone" rules={[{ required: true, message: "Choose a zone" }]}>
          <Select
            options={zones.map((z) => ({ value: z.id, label: `${z.name} · ${VEHICLE_TYPE_NAMES[z.vehicle_type]}` }))}
          />
        </Form.Item>
        <Form.Item label="Type">
          <Input value={chosen ? VEHICLE_TYPE_NAMES[chosen.vehicle_type] : ""} disabled placeholder="From the zone" />
        </Form.Item>
        <Form.Item name="mode" label="Add">
          <Radio.Group
            optionType="button"
            options={[
              { value: "one", label: "One space" },
              { value: "range", label: "A range" },
            ]}
          />
        </Form.Item>
        {mode === "range" ? (
          <div className="registration-form-row">
            <Form.Item
              name="first"
              label="From"
              normalize={(value: string) => value.toUpperCase()}
              rules={SPACE_NUMBER_RULES}
            >
              <Input maxLength={20} placeholder={chosen ? `${chosen.name}-01` : "S2-01"} />
            </Form.Item>
            <Form.Item
              name="last"
              label="To"
              normalize={(value: string) => value.toUpperCase()}
              rules={SPACE_NUMBER_RULES}
            >
              <Input maxLength={20} placeholder={chosen ? `${chosen.name}-50` : "S2-50"} />
            </Form.Item>
          </div>
        ) : (
          <Form.Item
            name="number"
            label="Space number"
            extra="Letters without accents, digits, “-” or “.”, with at least one digit. Saved in capitals."
            normalize={(value: string) => value.toUpperCase()}
            rules={SPACE_NUMBER_RULES}
          >
            <Input maxLength={20} placeholder={chosen ? `For example ${chosen.name}-10` : "For example C1-10"} />
          </Form.Item>
        )}
      </Form>
      <p className="ops-note">
        {mode === "range"
          ? "Every number from the first to the last is added (at most 500), keeping the first number's zeros. Numbers the zone already has are skipped."
          : "A new space is active and offered from today."}
      </p>
    </Drawer>
  );
}

function BlockModal({
  tenantId,
  spaces,
  onClose,
  onBlocked,
}: {
  tenantId: string;
  /** The spaces to block; the modal is open while set. */
  spaces: ParkingSpace[] | null;
  onClose: () => void;
  onBlocked: (result: SpaceBulkActionResult) => void;
}) {
  const { message } = App.useApp();
  const [form] = Form.useForm<{ reason: string }>();
  const [saving, setSaving] = useState(false);
  if (!spaces?.length) return null;

  async function save({ reason }: { reason: string }) {
    if (!spaces) return;
    setSaving(true);
    try {
      const result = await tenantRequest<SpaceBulkActionResult>(tenantId, "/v1/parking/spaces/bulk-disable", "POST", {
        space_ids: spaces.map((s) => s.id),
        reason: reason.trim(),
      });
      onBlocked(result);
    } catch (error) {
      message.error(errorMessage(error, "Could not block the spaces. Please try again."));
    } finally {
      setSaving(false);
    }
  }

  const title = spaces.length === 1 ? `Block “${spaces[0].number}”?` : `Block ${spaces.length} spaces?`;
  return (
    <Modal
      title={title}
      open
      okText={spaces.length === 1 ? "Block space" : "Block spaces"}
      okButtonProps={{ danger: true }}
      cancelText="Cancel"
      confirmLoading={saving}
      onOk={() => form.submit()}
      onCancel={onClose}
      destroyOnHidden
    >
      <p>
        A blocked space is not offered to anyone. History is kept for parking and billing. You can unblock it later.
        {spaces.length > 1 ? " A space in use, booked or held for the waitlist stays as it is; you will see which." : ""}
      </p>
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
