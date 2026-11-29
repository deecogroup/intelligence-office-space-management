"use client";

import { Alert, App, Button, Input, Radio, Select, Spin, Typography } from "antd";
import { useCallback, useEffect, useRef, useState } from "react";
import { tenantRequest } from "@/features/dev-tenant";
import type { VehicleListItem } from "@/features/directory/types";
import { ApiError, errorMessage } from "@/lib/api";
import { DraftTabs } from "./card-replacement";
import {
  type Availability,
  type ConfirmationDraft,
  type ParkedVehicle,
  VEHICLE_TYPE_NAMES,
  type VehicleType,
  formatDate,
  localTomorrow,
} from "./types";
import { AddVehicle, type CardAction } from "./vehicle-change";

/* Adjust a space (US-11, #52): switch a space's type, for example car to scooter.
 *
 * Workflow on this panel:
 * 1. Staff pick the allocation, the new type and the effective date; the API previews the
 *    free spaces of that type, the company's lease limit, the card and an open queue entry.
 * 2. A space is free: staff pick the holder's vehicle of the new type (or add it), the
 *    space and the card choice, and approve. The old allocation ends the day before; the
 *    new one starts on the date (two allocations, because the rate changes).
 * 3. None is free: staff put the holder in the queue for the new type; they keep their
 *    space. A customer who changes their mind is withdrawn from the queue.
 * Every rule is checked by the backend; this panel shows its reasons and drafts.
 * Decisions: docs/decisions/DC-52-us-11-adjust-space.md. */

type WaitlistEntry = {
  id: string;
  vehicle_type: VehicleType;
  plate: string | null;
  status: string;
  position: number | null;
};

type SwapPreview = {
  allocation: ParkedVehicle;
  new_vehicle_type: VehicleType;
  effective_date: string;
  availability: Availability;
  limit_reason: string | null;
  current_card: string | null;
  in_stock: number;
  waiting: WaitlistEntry | null;
};

type Outcome =
  | { kind: "swapped"; text: string; drafts: ConfirmationDraft[] }
  | { kind: "queued"; text: string; drafts: ConfirmationDraft[] }
  | { kind: "withdrawn"; text: string; drafts: ConfirmationDraft[] };

const OTHER: Record<VehicleType, VehicleType> = { car: "scooter", scooter: "car" };

export function SpaceSwapPanel({
  tenantId,
  requestId,
  allocations,
  askedType,
  askedDate,
}: {
  tenantId: string;
  requestId: string;
  /** The requesting company's current allocations. */
  allocations: { allocation_id: string; vehicle_type: VehicleType; plate: string; zone_name: string; space_number: string }[];
  /** What the AI read from the email, when it could. */
  askedType: VehicleType | null;
  askedDate: string | null;
}) {
  const { message, modal } = App.useApp();
  const [allocationId, setAllocationId] = useState(allocations[0]?.allocation_id);
  const current = allocations.find((a) => a.allocation_id === allocationId);
  const [newType, setNewType] = useState<VehicleType>(
    askedType && current && askedType !== current.vehicle_type ? askedType : OTHER[current?.vehicle_type ?? "car"],
  );
  const [date, setDate] = useState(askedDate ?? localTomorrow());
  const [preview, setPreview] = useState<SwapPreview | null>(null);
  const [vehicles, setVehicles] = useState<VehicleListItem[] | null>(null);
  const [vehicleId, setVehicleId] = useState<string | undefined>();
  const [spaceId, setSpaceId] = useState<string | undefined>();
  const [cardAction, setCardAction] = useState<CardAction>("replace");
  const [adding, setAdding] = useState(false);
  const [busy, setBusy] = useState(false);
  const [outcome, setOutcome] = useState<Outcome | null>(null);
  const [reload, setReload] = useState(0);
  // Set synchronously, so a double click sends one request.
  const submitting = useRef(false);

  // Step 1: the preview for the chosen allocation, type and date.
  useEffect(() => {
    if (!allocationId || !date) return;
    let live = true;
    const query = new URLSearchParams({ new_vehicle_type: newType, effective_date: date });
    tenantRequest<SwapPreview>(tenantId, `/v1/parking/allocations/${allocationId}/swap?${query}`)
      .then((shown) => {
        if (!live) return;
        setPreview(shown);
        // Propose the first free space; staff can pick another.
        setSpaceId(shown.availability.candidates[0]?.space_id);
      })
      .catch((e) => live && message.error(errorMessage(e, "Could not check the free spaces.")));
    return () => {
      live = false;
    };
  }, [tenantId, allocationId, newType, date, reload, message]);

  // The holder's vehicles of the new type (a car does not move onto a scooter space).
  const memberId = preview?.allocation.member_id;
  const loadVehicles = useCallback(
    () =>
      memberId
        ? tenantRequest<VehicleListItem[]>(tenantId, `/v1/directory/vehicles?member_id=${memberId}`)
            .then((rows) => {
              const ofType = rows.filter((v) => v.vehicle_type === newType);
              setVehicles(ofType);
              setVehicleId((id) => (id && ofType.some((v) => v.id === id) ? id : ofType[0]?.id));
            })
            .catch(() => setVehicles([]))
        : Promise.resolve(),
    [tenantId, memberId, newType],
  );
  useEffect(() => {
    void loadVehicles();
  }, [loadVehicles]);

  if (allocations.length === 0) return null;
  if (!preview) return <Spin />;

  const free = preview.availability.free_count > 0;
  const blocked = preview.limit_reason;
  const typeName = VEHICLE_TYPE_NAMES[newType].toLowerCase();

  // Runs one action once, asking again when the backend wants a confirmation.
  async function run(send: (confirm: boolean) => Promise<Outcome>, title: string) {
    if (submitting.current) return;
    submitting.current = true;
    setBusy(true);
    try {
      let done: Outcome;
      try {
        done = await send(false);
      } catch (error) {
        if (!(error instanceof ApiError && error.code === "confirmation_required")) throw error;
        const ok = await modal.confirm({ title, content: error.detail, okText: "Approve anyway", cancelText: "Go back" });
        if (!ok) return;
        done = await send(true);
      }
      setOutcome(done);
      message.success(done.text);
      setReload((n) => n + 1);
    } catch (error) {
      message.error(errorMessage(error, "Could not save. Please try again."));
    } finally {
      submitting.current = false;
      setBusy(false);
    }
  }

  const approve = () =>
    run(async (confirm) => {
      const result = await tenantRequest<{
        old_allocation: ParkedVehicle;
        new_allocation: ParkedVehicle;
        drafts: ConfirmationDraft[];
      }>(tenantId, `/v1/parking/allocations/${allocationId}/swap`, "POST", {
        new_vehicle_type: newType,
        new_vehicle_id: vehicleId,
        space_id: spaceId,
        effective_date: date,
        card_action: cardAction,
        confirm_short_notice: confirm,
        confirm_past_date: confirm,
        source_request_id: requestId,
      });
      const n = result.new_allocation;
      return {
        kind: "swapped",
        text: `Space ${n.space_number} (${n.zone_name}) from ${formatDate(n.start_date)} for ${n.plate}; the old space ends on ${formatDate(result.old_allocation.end_date!)}.`,
        drafts: result.drafts,
      };
    }, "Check the effective date");

  const queue = () =>
    run(async () => {
      const result = await tenantRequest<{ waitlist_entry: WaitlistEntry; drafts: ConfirmationDraft[] }>(
        tenantId,
        `/v1/parking/allocations/${allocationId}/swap-waitlist`,
        "POST",
        { new_vehicle_type: newType, new_vehicle_id: vehicleId ?? null, source_request_id: requestId },
      );
      return {
        kind: "queued",
        text: `In the ${typeName} queue at #${result.waitlist_entry.position}. The current space is kept.`,
        drafts: result.drafts,
      };
    }, "Join the queue");

  const withdraw = (entry: WaitlistEntry) => {
    let reason = "";
    modal.confirm({
      title: `Withdraw from the ${typeName} queue?`,
      content: (
        <Input.TextArea
          aria-label="Reason"
          placeholder="For example: the customer emailed that they keep the car"
          onChange={(e) => (reason = e.target.value)}
        />
      ),
      okText: "Withdraw",
      onOk: () =>
        run(async () => {
          await tenantRequest(tenantId, `/v1/parking/waitlist/${entry.id}/withdraw`, "POST", { reason });
          return { kind: "withdrawn", text: "Withdrawn from the queue. The current space is unchanged.", drafts: [] };
        }, "Withdraw"),
    });
  };

  return (
    <div className="ap-decide">
      {allocations.length > 1 && (
        <label className="filter-field">
          <Typography.Text type="secondary">Allocation to adjust</Typography.Text>
          <Select
            aria-label="Allocation to adjust"
            value={allocationId}
            onChange={(value) => {
              setAllocationId(value);
              setOutcome(null);
            }}
            options={allocations.map((a) => ({
              value: a.allocation_id,
              label: `${VEHICLE_TYPE_NAMES[a.vehicle_type]} · ${a.plate} · space ${a.zone_name}-${a.space_number}`,
            }))}
          />
        </label>
      )}
      <div className="filter-bar">
        <label className="filter-field">
          <Typography.Text type="secondary">New space type</Typography.Text>
          <Radio.Group value={newType} onChange={(e) => setNewType(e.target.value)}>
            <Radio value="car">Car</Radio>
            <Radio value="scooter">Scooter</Radio>
          </Radio.Group>
        </label>
        <label className="filter-field">
          <Typography.Text type="secondary">Effective date (first day on the new space)</Typography.Text>
          <Input aria-label="Effective date" type="date" value={date} onChange={(e) => setDate(e.target.value)} />
        </label>
      </div>

      {preview.waiting ? (
        <Alert
          type="info"
          showIcon
          title={`Waiting for a ${typeName} space at #${preview.waiting.position}; the current space is kept.`}
          action={
            <Button size="small" onClick={() => withdraw(preview.waiting!)} loading={busy}>
              Withdraw
            </Button>
          }
        />
      ) : null}

      {blocked ? (
        <Alert type="error" showIcon title={blocked} />
      ) : free ? (
        <>
          <Alert
            type="success"
            showIcon
            title={`${preview.availability.free_count} ${typeName} space(s) free from ${formatDate(date)}.`}
          />
          <label className="filter-field">
            <Typography.Text type="secondary">New space</Typography.Text>
            <Select
              aria-label="New space"
              value={spaceId}
              onChange={setSpaceId}
              options={preview.availability.candidates.map((c) => ({
                value: c.space_id,
                label: `${c.number} (${c.zone_name})`,
              }))}
            />
          </label>
          <label className="filter-field">
            <Typography.Text type="secondary">Vehicle on the new space ({typeName}s of the holder)</Typography.Text>
            <Select
              aria-label="Vehicle on the new space"
              value={vehicleId}
              onChange={setVehicleId}
              loading={vehicles === null}
              notFoundContent={`The holder has no ${typeName} in Directory. Add it below.`}
              options={(vehicles ?? []).map((v) => ({
                value: v.id,
                label: `${v.plate_raw}${v.brand_model ? ` · ${v.brand_model}` : ""}`,
              }))}
            />
          </label>
          {adding ? (
            <AddVehicle
              tenantId={tenantId}
              row={{ ...preview.allocation, vehicle_type: newType }}
              suggestion={null}
              onCancel={() => setAdding(false)}
              onAdded={(id) => {
                setAdding(false);
                void loadVehicles().then(() => setVehicleId(id));
              }}
            />
          ) : (
            <Button type="link" size="small" onClick={() => setAdding(true)}>
              Add a {typeName} for {preview.allocation.member_name}
            </Button>
          )}
          <fieldset className="replace-reasons">
            <legend>Parking card</legend>
            <Radio.Group value={cardAction} onChange={(e) => setCardAction(e.target.value)}>
              <Radio value="replace" disabled={preview.in_stock === 0}>
                Replace the card
                <span className="ops-note">
                  {" "}
                  · {preview.current_card ? `card ${preview.current_card} is locked, ` : ""}a new card from stock (
                  {preview.in_stock} in stock)
                </span>
              </Radio>
              <Radio value="keep">
                Keep the card
                <span className="ops-note"> · {preview.current_card ? `card ${preview.current_card} moves to the new space` : "no card to move"}</span>
              </Radio>
            </Radio.Group>
            {/* A new card by default; staff may keep it (DC-52 question 1, Ti, 28 Nov 2026). */}
          </fieldset>
          <Button type="primary" loading={busy} disabled={!vehicleId || !spaceId} onClick={() => void approve()}>
            Approve new space
          </Button>
          <span className="sr-note">
            The old space ends on {formatDate(previousDay(date))}; billing charges each space for its own dates.
          </span>
        </>
      ) : (
        <>
          <Alert
            type="warning"
            showIcon
            title={`No ${typeName} space is free from ${formatDate(date)}.`}
            description="The customer keeps the current space and joins the queue for the new type."
          />
          {!preview.waiting && (
            <Button type="primary" loading={busy} onClick={() => void queue()}>
              Join the {typeName} queue
            </Button>
          )}
        </>
      )}

      {outcome && (
        <>
          <Alert type="success" showIcon className="sr-mt" title={outcome.text} />
          {outcome.drafts.length > 0 && (
            <>
              <p className="ops-note sr-mt">Check the reply, then send it from the request (Reply).</p>
              <DraftTabs drafts={outcome.drafts} />
            </>
          )}
        </>
      )}
    </div>
  );
}

/** The day before an ISO date. */
function previousDay(value: string) {
  const [y, m, d] = value.split("-").map(Number);
  return new Date(Date.UTC(y, m - 1, d - 1)).toISOString().slice(0, 10);
}
