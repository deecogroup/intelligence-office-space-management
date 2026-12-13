"use client";

import { Alert, App, Button, Empty, Form, Input, Modal, Radio, Select, Spin, Table, Tabs } from "antd";
import type { TableColumnsType } from "antd";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import { Chip, SectionHeader } from "@/components/ops";
import type { VehicleListItem } from "@/features/directory/types";
import { tenantRequest, useDevTenant } from "@/features/dev-tenant";
import { errorMessage } from "@/lib/api";
import { formatPlate } from "@/lib/plate";
import {
  type Availability,
  type SpaceHold,
  type VehicleType,
  type WaitlistEntry,
  WAITLIST_STATUS_STYLES,
  formatDay,
  localToday,
} from "./types";

/**
 * Waitlist (US-21 #62): the "Waitlist and offers" board of ui-ux-template.html and
 * ui-guide.md "Waitlist". One queue per vehicle type, first in line first, shared by
 * new-space (US-08) and swap (US-11) customers. Beside it: the spaces free now, and the
 * selected entry, which staff can take off the queue with a reason. US-09: a freed space is
 * held for the first in line; the panel shows the offer with "They accepted: approve
 * allocation" and "Offer to next in line now", or "Offer space" when a space is free and
 * nobody holds an offer. The hold length is edited on the Rates and rules page (later).
 * #72: the worker's hourly pass offers free spaces to the queue by itself; until it does, a
 * warning shows that spaces are free while customers wait. Offering by hand asks first and
 * shows the email the customer gets.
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

function plural(count: number, [one, many]: [string, string]) {
  return `${count} ${count === 1 ? one : many}`;
}

/** Backend `OfferEmailPreview` (#72): the "space held for you" email an offer sends now. */
type OfferEmail = { to: string; language: "vi" | "en"; body: string; hold_until: string };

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

/** How long the customer has waited, counted in days in Asia/Ho_Chi_Minh (#72). */
function waited(queuedAt: string) {
  const day = (value: string) => Date.parse(`${value}T00:00:00Z`);
  const queued = new Date(queuedAt).toLocaleDateString("en-CA", { timeZone: "Asia/Ho_Chi_Minh" });
  const days = Math.round((day(localToday()) - day(queued)) / 86_400_000);
  return days <= 0 ? "today" : plural(days, ["day", "days"]);
}

function StatusChip({ entry }: { entry: WaitlistEntry }) {
  const style = WAITLIST_STATUS_STYLES[entry.status];
  return style ? <Chip tone={style.tone}>{style.label}</Chip> : <Chip tone="inactive">{entry.status}</Chip>;
}

const COLUMNS: TableColumnsType<WaitlistEntry> = [
  { title: "Place", dataIndex: "position", width: 80 },
  { title: "Company", dataIndex: "company_name" },
  { title: "Wants", key: "wants", width: 200, render: (_, entry) => wants(entry) },
  {
    title: "Since",
    dataIndex: "queued_at",
    width: 170,
    render: (queuedAt: string) => (
      <>
        {since(queuedAt)} <span className="ops-note">· {waited(queuedAt)}</span>
      </>
    ),
  },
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
  const [declining, setDeclining] = useState<WaitlistEntry | null>(null);
  const [swapping, setSwapping] = useState<WaitlistEntry | null>(null);
  const [offering, setOffering] = useState<WaitlistEntry | null>(null);
  const [holdDays, setHoldDays] = useState<number | null>(null);
  const router = useRouter();

  const fetchData = useCallback(() => {
    const get = (type: VehicleType) =>
      Promise.all([
        tenantRequest<WaitlistEntry[]>(tenantId, `/v1/parking/waitlist?vehicle_type=${type}`),
        tenantRequest<Availability>(tenantId, `/v1/parking/availability?vehicle_type=${type}&limit=1`),
      ]);
    return Promise.all([
      get("car"),
      get("scooter"),
      tenantRequest<{ offer_hold_days: number }>(tenantId, "/v1/parking/settings"),
    ])
      .then(([[cars, carFree], [scooters, scooterFree], settings]) => {
        setQueues({ car: cars, scooter: scooters });
        setFree({ car: carFree, scooter: scooterFree });
        setHoldDays(settings.offer_hold_days);
      })
      .catch(() => message.error("Could not load the waitlist."))
      .finally(() => setLoading(false));
  }, [tenantId, message]);

  useEffect(() => {
    void fetchData();
  }, [fetchData]);

  const rows = queues?.[tab] ?? [];
  const selected = rows.find((entry) => entry.id === selectedId) ?? null;
  const firstWaitingEntry = rows.find((entry) => entry.status === "waiting") ?? null;
  const firstWaiting = firstWaitingEntry?.id ?? null;
  const waitingCount = rows.filter((entry) => entry.status === "waiting").length;
  const freeCount = free[tab]?.free_count ?? 0;

  function reload() {
    setLoading(true);
    void fetchData();
  }

  async function offerSpace(type: VehicleType) {
    try {
      const hold = await tenantRequest<SpaceHold>(tenantId, "/v1/parking/waitlist/offer", "POST", {
        vehicle_type: type,
      });
      message.success(`Space ${hold.space_number} is held until ${formatDay(hold.expires_at)}.`);
      setOffering(null);
      reload();
    } catch (error) {
      message.error(errorMessage(error, "Could not offer the space. Please try again."));
    }
  }

  async function accepted(entry: WaitlistEntry) {
    if (!entry.hold) return;
    if (entry.kind === "swap") {
      setSwapping(entry);
      return;
    }
    try {
      if (entry.hold.status === "offered") {
        await tenantRequest(tenantId, `/v1/parking/holds/${entry.hold.id}/confirm`, "POST");
      }
      router.push(`/requests/approve?request=${entry.request_id}`);
    } catch (error) {
      message.error(errorMessage(error, "Could not save the answer. Please try again."));
    }
  }

  return (
    <>
      <SectionHeader
        title="Waitlist"
        extra={holdDays && <span className="ops-note">Offers are held for {holdDays} days.</span>}
      />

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

      {!loading && freeCount > 0 && firstWaitingEntry && (
        <Alert
          type="warning"
          showIcon
          className="waitlist-alert"
          title={`${plural(freeCount, SPACES[tab])} free while ${plural(waitingCount, ["customer waits", "customers wait"])} without an offer.`}
          description={`Free spaces are offered to the queue automatically within the hour. You can offer one now to ${firstWaitingEntry.company_name}, first in line.`}
          action={
            <Button onClick={() => setOffering(firstWaitingEntry)}>Offer space to {firstWaitingEntry.company_name}</Button>
          }
        />
      )}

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
              <EntryPanel
                tenantId={tenantId}
                entry={selected}
                canOffer={selected.id === firstWaiting && (free[tab]?.free_count ?? 0) > 0}
                holdDays={holdDays}
                onOffer={() => setOffering(selected)}
                onAccepted={() => void accepted(selected)}
                onDecline={() => setDeclining(selected)}
                onRemove={() => setRemoving(selected)}
              />
            ) : (
              <Empty description="Choose a row to see the customer's place in the queue." />
            )}
          </aside>
        </div>
      </div>

      <OfferModal
        key={offering?.id ?? "offer-closed"}
        tenantId={tenantId}
        entry={offering}
        space={free[tab]?.candidates[0] ?? null}
        holdDays={holdDays}
        onClose={() => setOffering(null)}
        onOffer={() => offerSpace(tab)}
      />
      <DeclineModal
        key={declining?.id ?? "decline-closed"}
        tenantId={tenantId}
        entry={declining}
        onClose={() => setDeclining(null)}
        onDone={() => {
          setDeclining(null);
          reload();
        }}
      />
      <SwapModal
        key={swapping?.id ?? "swap-closed"}
        tenantId={tenantId}
        entry={swapping}
        onClose={() => setSwapping(null)}
        onDone={() => {
          setSwapping(null);
          setSelectedId(null);
          reload();
        }}
      />
      <RemoveModal
        key={removing?.id ?? "closed"}
        tenantId={tenantId}
        entry={removing}
        onClose={() => setRemoving(null)}
        onRemoved={() => {
          setRemoving(null);
          setSelectedId(null);
          reload();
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
      <p className="ops-note">
        A space held for the waitlist, or with a registration starting later, is not counted as free.
      </p>
    </section>
  );
}

function EntryPanel({
  tenantId,
  entry,
  canOffer,
  holdDays,
  onOffer,
  onAccepted,
  onDecline,
  onRemove,
}: {
  tenantId: string;
  entry: WaitlistEntry;
  canOffer: boolean;
  holdDays: number | null;
  onOffer: () => void;
  onAccepted: () => void;
  onDecline: () => void;
  onRemove: () => void;
}) {
  const hold = entry.hold;
  // A new-space offer is approved on the customer's request; a swap in this panel. Every real
  // entry comes from a request; only sample rows lack one, and the button is then off.
  const noRequest = hold !== null && entry.kind === "new" && !entry.request_id;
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
      {hold && (
        <p className="waitlist-offer" role="status">
          {hold.status === "confirmed"
            ? `They accepted. Space ${hold.space_number} waits for approval.`
            : `Offer sent. Space ${hold.space_number} is held until ${formatDay(hold.expires_at)}.`}
        </p>
      )}
      <div className="waitlist-actions">
        {hold && (
          <>
            <Button type="primary" block disabled={noRequest} onClick={onAccepted}>
              {hold.status === "confirmed"
                ? entry.kind === "swap"
                  ? "Approve the swap"
                  : "Approve allocation"
                : entry.kind === "swap"
                  ? "They accepted: approve swap"
                  : "They accepted: approve allocation"}
            </Button>
            <Button block onClick={onDecline}>
              Offer to next in line now
            </Button>
          </>
        )}
        {!hold && canOffer && (
          <Button type="primary" block onClick={onOffer}>
            {holdDays ? `Offer space (held ${holdDays} days)` : "Offer space"}
          </Button>
        )}
        <Button block type={hold || canOffer ? "text" : "default"} onClick={onRemove}>
          Remove from waitlist
        </Button>
      </div>
    </>
  );
}

/**
 * #72: offering sends the customer an email at once, so staff confirm first: who, which
 * space, until when, and the email itself (built by the backend, never here).
 */
function OfferModal({
  tenantId,
  entry,
  space,
  holdDays,
  onClose,
  onOffer,
}: {
  tenantId: string;
  entry: WaitlistEntry | null;
  space: Availability["candidates"][number] | null;
  holdDays: number | null;
  onClose: () => void;
  onOffer: () => Promise<void>;
}) {
  const [email, setEmail] = useState<OfferEmail | null>(null);
  const [emailFailed, setEmailFailed] = useState(false);
  const [saving, setSaving] = useState(false);
  const requestId = entry?.request_id ?? null;
  const vehicleType = entry?.vehicle_type ?? null;

  useEffect(() => {
    if (!requestId || !vehicleType) return;
    let current = true;
    tenantRequest<OfferEmail>(tenantId, `/v1/requests/${requestId}/offer-email?vehicle_type=${vehicleType}`)
      .then((found) => current && setEmail(found))
      .catch(() => current && setEmailFailed(true));
    return () => {
      current = false;
    };
  }, [tenantId, requestId, vehicleType]);

  if (!entry) return null;
  const spaceName = space ? `space ${space.number}` : `a ${entry.vehicle_type} space`;

  async function offer() {
    setSaving(true);
    try {
      await onOffer();
    } finally {
      setSaving(false);
    }
  }

  return (
    <Modal
      title={`Offer ${spaceName} to ${entry.company_name}?`}
      open
      okText={requestId ? "Offer and send email" : "Offer space"}
      cancelText="Cancel"
      confirmLoading={saving}
      okButtonProps={{ disabled: Boolean(requestId) && !email && !emailFailed }}
      onOk={() => void offer()}
      onCancel={onClose}
      destroyOnHidden
    >
      <p>
        {entry.member_name} · place {entry.position}. The space is held for them
        {email ? ` until ${formatDay(email.hold_until)}` : holdDays ? ` for ${holdDays} days` : ""}; if they do not confirm
        in time, it goes to the next in
        line.
      </p>
      {!requestId ? (
        <p className="ops-note">No email is sent: this customer has no request to reply to. Tell them yourself.</p>
      ) : email ? (
        <>
          <p className="ops-note">
            Sent at once to {email.to} in their request&apos;s thread ({email.language === "vi" ? "Vietnamese" : "English"}),
            without review. Staff get the &ldquo;offer ready&rdquo; email.
          </p>
          <div className="waitlist-email">{email.body}</div>
        </>
      ) : emailFailed ? (
        <p className="ops-note">
          Could not show the email. The customer still gets the usual &ldquo;space held for you&rdquo; email.
        </p>
      ) : (
        <Spin size="small" />
      )}
    </Modal>
  );
}

function DeclineModal({
  tenantId,
  entry,
  onClose,
  onDone,
}: {
  tenantId: string;
  entry: WaitlistEntry | null;
  onClose: () => void;
  onDone: () => void;
}) {
  const { message } = App.useApp();
  const [form] = Form.useForm<{ reason: string }>();
  const [saving, setSaving] = useState(false);
  if (!entry?.hold) return null;
  const hold = entry.hold;

  async function save({ reason }: { reason: string }) {
    setSaving(true);
    try {
      await tenantRequest(tenantId, `/v1/parking/holds/${hold.id}/decline`, "POST", { reason: reason.trim() });
      message.success(`Space ${hold.space_number} goes to the next in line.`);
      onDone();
    } catch (error) {
      message.error(errorMessage(error, "Could not pass the space on. Please try again."));
    } finally {
      setSaving(false);
    }
  }

  return (
    <Modal
      title={`Offer space ${hold.space_number} to the next in line?`}
      open
      okText="Offer to next in line"
      cancelText="Cancel"
      confirmLoading={saving}
      onOk={() => form.submit()}
      onCancel={onClose}
      destroyOnHidden
    >
      <p>
        {entry.company_name} · {entry.member_name} leaves the waitlist. The space is held for the next customer, or
        becomes free when nobody waits.
      </p>
      <Form form={form} layout="vertical" onFinish={save}>
        <Form.Item
          name="reason"
          label="Reason"
          rules={[{ required: true, whitespace: true, message: "Enter a reason, for example: the customer said no" }]}
        >
          <Input.TextArea rows={3} maxLength={300} placeholder="For example: the customer said no" autoFocus />
        </Form.Item>
      </Form>
    </Modal>
  );
}

type SwapValues = { new_vehicle_id: string; effective_date: string; card_action: "keep" | "replace" };

function SwapModal({
  tenantId,
  entry,
  onClose,
  onDone,
}: {
  tenantId: string;
  entry: WaitlistEntry | null;
  onClose: () => void;
  onDone: () => void;
}) {
  const { message } = App.useApp();
  const [form] = Form.useForm<SwapValues>();
  const [saving, setSaving] = useState(false);
  // DC-98: the backend takes the space held for this entry itself; staff pick which of the
  // holder's vehicles of the new type parks there (a car does not move onto a scooter space).
  const [vehicles, setVehicles] = useState<VehicleListItem[] | null>(null);
  const memberId = entry?.member_id;
  const newType = entry?.hold?.vehicle_type;
  useEffect(() => {
    if (!memberId || !newType) return;
    let live = true;
    tenantRequest<VehicleListItem[]>(tenantId, `/v1/directory/vehicles?member_id=${memberId}`)
      .then((rows) => {
        if (!live) return;
        const ofType = rows.filter((v) => v.vehicle_type === newType && v.is_active);
        setVehicles(ofType);
        if (ofType.length > 0) form.setFieldValue("new_vehicle_id", ofType[0].id);
      })
      .catch(() => live && setVehicles([]));
    return () => {
      live = false;
    };
  }, [tenantId, memberId, newType, form]);
  if (!entry?.hold || !entry.swap_from_allocation_id) return null;
  const hold = entry.hold;
  const from = entry.swap_from_allocation_id;
  const today = localToday();
  const earliest = hold.held_from > today ? hold.held_from : today;

  const noVehicle = vehicles !== null && vehicles.length === 0;
  const typeName = hold.vehicle_type === "car" ? "car" : "scooter";

  async function save(values: SwapValues) {
    setSaving(true);
    try {
      await tenantRequest(tenantId, `/v1/parking/allocations/${from}/swap`, "POST", {
        new_vehicle_type: hold.vehicle_type,
        new_vehicle_id: values.new_vehicle_id,
        effective_date: values.effective_date,
        card_action: values.card_action,
      });
      message.success(`Swap approved: space ${hold.space_number}.`);
      onDone();
    } catch (error) {
      message.error(errorMessage(error, "Could not approve the swap. Please try again."));
    } finally {
      setSaving(false);
    }
  }

  return (
    <Modal
      title={`Approve the swap to space ${hold.space_number}`}
      open
      okText="Approve swap"
      cancelText="Cancel"
      confirmLoading={saving}
      okButtonProps={{ disabled: vehicles === null || noVehicle }}
      onOk={() => form.submit()}
      onCancel={onClose}
      destroyOnHidden
    >
      <p>
        {entry.company_name} · {entry.member_name} moves from space {entry.swap_from_space_number ?? "?"} to{" "}
        {hold.space_number}. The old space ends the day before and goes to its own waitlist.
      </p>
      {noVehicle && (
        <Alert
          type="warning"
          showIcon
          title={`Approve swap is off: ${entry.member_name} has no ${typeName} in Directory. Add it there, or approve from Space swap on their registration, which can add it.`}
        />
      )}
      <Form form={form} layout="vertical" onFinish={save} initialValues={{ effective_date: earliest, card_action: "keep" }}>
        {!noVehicle && (
          <Form.Item
            name="new_vehicle_id"
            label="Vehicle on the new space"
            rules={[{ required: true, message: "Choose the vehicle" }]}
          >
            <Select
              aria-label="Vehicle on the new space"
              placeholder="Choose the vehicle"
              loading={vehicles === null}
              options={(vehicles ?? []).map((v) => ({
                value: v.id,
                label: `${formatPlate(v.plate_raw)}${v.brand_model ? ` · ${v.brand_model}` : ""}`,
              }))}
            />
          </Form.Item>
        )}
        <Form.Item name="effective_date" label="First day on the new space" rules={[{ required: true, message: "Choose a date" }]}>
          <Input type="date" min={earliest} />
        </Form.Item>
        <Form.Item name="card_action" label="Parking card">
          <Radio.Group
            options={[
              { value: "keep", label: "Keep the card" },
              { value: "replace", label: "Replace it with a card from stock" },
            ]}
          />
        </Form.Item>
      </Form>
    </Modal>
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
        {entry.company_name} · {entry.member_name}. Everyone behind moves up one place{entry.hold ? `, and space ${entry.hold.space_number} goes to the next in line` : ""}. The customer is not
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
