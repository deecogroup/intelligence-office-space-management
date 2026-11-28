"use client";

import { App, Button, Empty, Form, Input, Modal, Table, Tabs } from "antd";
import type { TableColumnsType } from "antd";
import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { Chip, SectionHeader } from "@/components/ops";
import { tenantRequest, useDevTenant } from "@/features/dev-tenant";
import { errorMessage } from "@/lib/api";
import { formatPlate } from "@/lib/plate";
import { type Availability, type VehicleType, type WaitlistEntry, WAITLIST_STATUS_STYLES } from "./types";

/**
 * Waitlist (US-21 #62): the "Waitlist and offers" board of ui-ux-template.html and
 * ui-guide.md "Waitlist". One queue per vehicle type, first in line first, shared by
 * new-space (US-08) and swap (US-11) customers. Beside it: the spaces free now, and the
 * selected entry, which staff can take off the queue with a reason. Offering a freed space
 * (US-09) adds its buttons and the hold-length note to this page.
 */

const TABS: { key: VehicleType; label: string }[] = [
  { key: "car", label: "Cars" },
  { key: "scooter", label: "Scooters" },
];

const ONE: Record<VehicleType, string> = { car: "1 car", scooter: "1 scooter" };
const SPACES: Record<VehicleType, [string, string]> = {
  car: ["car space", "car spaces"],
  scooter: ["scooter space", "scooter spaces"],
};

type Queues = Record<VehicleType, WaitlistEntry[]>;

function wants(entry: WaitlistEntry) {
  const swap = entry.kind === "swap" ? ` · swap from ${entry.swap_from_space_number ?? "another space"}` : "";
  return `${ONE[entry.vehicle_type]}${swap}`;
}

/** "4 Nov" as in the mock; the year only when it is not this year (Asia/Ho_Chi_Minh). */
function since(queuedAt: string) {
  const zone = "Asia/Ho_Chi_Minh";
  const date = new Date(queuedAt);
  const year = (d: Date) => d.toLocaleDateString("en-GB", { timeZone: zone, year: "numeric" });
  return date.toLocaleDateString("en-GB", {
    timeZone: zone,
    day: "numeric",
    month: "short",
    ...(year(date) === year(new Date()) ? {} : { year: "numeric" }),
  });
}

function StatusChip({ entry }: { entry: WaitlistEntry }) {
  const style = WAITLIST_STATUS_STYLES[entry.status];
  return style ? <Chip tone={style.tone}>{style.label}</Chip> : <Chip tone="inactive">{entry.status}</Chip>;
}

const COLUMNS: TableColumnsType<WaitlistEntry> = [
  { title: "Place", dataIndex: "position", width: 80 },
  { title: "Company", dataIndex: "company_name" },
  { title: "Wants", key: "wants", width: 200, render: (_, entry) => wants(entry) },
  { title: "Since", dataIndex: "queued_at", width: 140, render: (queuedAt: string) => since(queuedAt) },
  { title: "Status", key: "status", width: 130, render: (_, entry) => <StatusChip entry={entry} /> },
];

export function WaitlistPage() {
  const { message } = App.useApp();
  const [tenantId] = useDevTenant();
  const [tab, setTab] = useState<VehicleType>("car");
  const [queues, setQueues] = useState<Queues | null>(null);
  const [free, setFree] = useState<Partial<Record<VehicleType, Availability>>>({});
  const [loading, setLoading] = useState(true);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [removing, setRemoving] = useState<WaitlistEntry | null>(null);

  const fetchData = useCallback(() => {
    const get = (type: VehicleType) =>
      Promise.all([
        tenantRequest<WaitlistEntry[]>(tenantId, `/v1/parking/waitlist?vehicle_type=${type}`),
        tenantRequest<Availability>(tenantId, `/v1/parking/availability?vehicle_type=${type}&limit=1`),
      ]);
    return Promise.all([get("car"), get("scooter")])
      .then(([[cars, carFree], [scooters, scooterFree]]) => {
        setQueues({ car: cars, scooter: scooters });
        setFree({ car: carFree, scooter: scooterFree });
      })
      .catch(() => message.error("Could not load the waitlist."))
      .finally(() => setLoading(false));
  }, [tenantId, message]);

  useEffect(() => {
    void fetchData();
  }, [fetchData]);

  const rows = queues?.[tab] ?? [];
  const selected = rows.find((entry) => entry.id === selectedId) ?? null;

  return (
    <>
      <SectionHeader title="Waitlist" />

      <Tabs
        className="waitlist-tabs"
        activeKey={tab}
        onChange={(key) => {
          setTab(key as VehicleType);
          setSelectedId(null);
        }}
        items={TABS.map(({ key, label }) => ({
          key,
          label: (
            <>
              {label}
              {queues && <span className="waitlist-tab-count">{queues[key].length}</span>}
            </>
          ),
        }))}
      />

      <div className="cards-layout">
        <div className="list-card waitlist-list">
          <Table<WaitlistEntry>
            className="cards-table"
            rowKey="id"
            loading={loading}
            dataSource={rows}
            columns={COLUMNS}
            pagination={{ pageSize: 50, hideOnSinglePage: true }}
            scroll={{ x: 560 }}
            locale={{ emptyText: "No one is waiting." }}
            rowClassName={(entry) => (entry.id === selectedId ? "card-row-selected" : "card-row")}
            onRow={(entry) => ({
              onClick: () => setSelectedId(entry.id),
              onKeyDown: (e) => {
                if (e.key === "Enter" || e.key === " ") setSelectedId(entry.id);
              },
              tabIndex: 0,
              "aria-selected": entry.id === selectedId,
            })}
          />
        </div>

        <div className="waitlist-side">
          <FreeSpaces type={tab} availability={free[tab]} />
          <aside className="panel" aria-label="Waitlist entry">
            {selected ? (
              <EntryPanel tenantId={tenantId} entry={selected} onRemove={() => setRemoving(selected)} />
            ) : (
              <Empty description="Choose a row to see the customer's place in the queue." />
            )}
          </aside>
        </div>
      </div>

      <RemoveModal
        key={removing?.id ?? "closed"}
        tenantId={tenantId}
        entry={removing}
        onClose={() => setRemoving(null)}
        onRemoved={() => {
          setRemoving(null);
          setSelectedId(null);
          setLoading(true);
          void fetchData();
        }}
      />
    </>
  );
}

function FreeSpaces({ type, availability }: { type: VehicleType; availability?: Availability }) {
  const count = availability?.free_count;
  return (
    <section className="panel" aria-label="Free spaces now">
      <h2>Free spaces now</h2>
      <strong className="waitlist-free-count">
        {count === undefined ? "…" : `${count} ${SPACES[type][count === 1 ? 0 : 1]}`}
      </strong>
      <p className="ops-note">A space with a registration starting later is not counted as free.</p>
    </section>
  );
}

function EntryPanel({
  tenantId,
  entry,
  onRemove,
}: {
  tenantId: string;
  entry: WaitlistEntry;
  onRemove: () => void;
}) {
  const requestNumber = useRequestNumber(tenantId, entry.request_id);
  return (
    <>
      <h2>{entry.company_name}</h2>
      <p className="ops-note waitlist-entry-line">
        Place {entry.position} · wants {wants(entry)}
        {entry.request_id && (
          <>
            {" · "}
            <Link href={`/requests?request=${entry.request_id}`}>
              {requestNumber ? `request #${requestNumber}` : "open the request"}
            </Link>
          </>
        )}
      </p>
      <p className="ops-note waitlist-entry-line">
        {entry.member_name} · {entry.plate ? `plate ${formatPlate(entry.plate)}` : "plate not given yet"}
      </p>
      <Button block onClick={onRemove}>
        Remove from waitlist
      </Button>
    </>
  );
}

/** The request's number for the link; the queue row only carries its id. */
function useRequestNumber(tenantId: string, requestId: string | null) {
  const [found, setFound] = useState<{ id: string; number: number } | null>(null);
  useEffect(() => {
    if (!requestId) return;
    let current = true;
    tenantRequest<{ request_number: number }>(tenantId, `/v1/requests/${requestId}`)
      .then((r) => current && setFound({ id: requestId, number: r.request_number }))
      .catch(() => undefined);
    return () => {
      current = false;
    };
  }, [tenantId, requestId]);
  return found && found.id === requestId ? found.number : null;
}

function RemoveModal({
  tenantId,
  entry,
  onClose,
  onRemoved,
}: {
  tenantId: string;
  entry: WaitlistEntry | null;
  onClose: () => void;
  onRemoved: () => void;
}) {
  const { message } = App.useApp();
  const [form] = Form.useForm<{ reason: string }>();
  const [saving, setSaving] = useState(false);
  if (!entry) return null;

  async function save({ reason }: { reason: string }) {
    if (!entry) return;
    setSaving(true);
    try {
      await tenantRequest(tenantId, `/v1/parking/waitlist/${entry.id}/remove`, "POST", { reason: reason.trim() });
      message.success(`${entry.company_name} was removed from the waitlist.`);
      onRemoved();
    } catch (error) {
      message.error(errorMessage(error, "Could not remove. Please try again."));
    } finally {
      setSaving(false);
    }
  }

  return (
    <Modal
      title={`Remove from waitlist · place ${entry.position}`}
      open
      okText="Remove from waitlist"
      cancelText="Cancel"
      confirmLoading={saving}
      onOk={() => form.submit()}
      onCancel={onClose}
      destroyOnHidden
    >
      <p>
        {entry.company_name} · {entry.member_name}. Everyone behind moves up one place. The customer is not
        emailed; reply on their request if they should know.
      </p>
      <Form form={form} layout="vertical" onFinish={save}>
        <Form.Item
          name="reason"
          label="Reason"
          rules={[{ required: true, whitespace: true, message: "Enter a reason, for example: found parking elsewhere" }]}
        >
          <Input.TextArea rows={3} maxLength={300} placeholder="For example: found parking elsewhere" autoFocus />
        </Form.Item>
      </Form>
    </Modal>
  );
}
