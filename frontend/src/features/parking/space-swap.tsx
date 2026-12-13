"use client";

import { Alert, App, Button, Input, Radio, Select, Spin, Typography } from "antd";
import { useCallback, useEffect, useRef, useState } from "react";
import { tenantRequest } from "@/features/dev-tenant";
import { formatPlate } from "@/lib/plate";
import type { VehicleListItem } from "@/features/directory/types";
import { ApiError, errorMessage } from "@/lib/api";
import { HowToFix } from "@/features/help/help-panel";
import { ApproveHint, CHECKING, type PlanReporter, missingText } from "./missing";
import { DraftTabs } from "./card-replacement";
import {
  type Availability,
  type ConfirmationDraft,
  type ParkedVehicle,
  VEHICLE_TYPE_NAMES,
  type VehicleType,
  type ZoneFree,
  formatDate,
  zoneFreeLabel,
} from "./types";
import type { CardAction } from "./vehicle-change";

/* Adjust a space (US-11, #52): move to another space of the same type (car to another car
 * space), or switch its type, for example car to scooter.
 *
 * Workflow on this panel:
 * 1. Staff pick the allocation, the new type and the effective date; the API previews the
 *    free spaces of that type, the company's lease limit, the card and an open queue entry.
 * 2. A space is free: staff pick the holder's vehicle of the new type (or add it), a zone
 *    (or any zone: code takes the first free space, DC-98) and the card choice, and approve. The old allocation ends the day before; the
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
  /** DC-98: the zones of the new type with their free count, for the zone picker. */
  zones: ZoneFree[];
  /** English, the app's language; the same reason in Vietnamese below it. */
  limit_reason: string | null;
  limit_reason_vi: string | null;
  current_card: string | null;
  in_stock: number;
  waiting: WaitlistEntry | null;
};

type Outcome =
  | { kind: "swapped"; text: string; drafts: ConfirmationDraft[] }
  | { kind: "queued"; text: string; drafts: ConfirmationDraft[] }
  | { kind: "withdrawn"; text: string; drafts: ConfirmationDraft[] };

/** The "a new car / scooter" choice of the vehicle dropdown: approving adds it to Directory. */
const NEW_VEHICLE = "__new__";
/** The zone picker's first choice: the first free space of the new type in any zone. */
const ANY_ZONE = "__any__";

export function SpaceSwapPanel({
  tenantId,
  requestId,
  allocations,
  askedType,
  askedDate,
  initialAllocationId = null,
  suggestedVehicle = null,
  refresh = 0,
  onApproved,
  onPlan,
}: {
  tenantId: string;
  requestId: string;
  /** The requesting company's current allocations. */
  allocations: { allocation_id: string; vehicle_type: VehicleType; plate: string; zone_name: string; space_number: string }[];
  /** What the AI read from the email, when it could. */
  askedType: VehicleType | null;
  askedDate: string | null;
  /** The allocation the request names (found by code from its plate or owner). */
  initialAllocationId?: string | null;
  /** The new vehicle the emails describe (a plate not parked now, and its model), to fill in
   * when the holder has no vehicle of the new type. */
  suggestedVehicle?: { plate: string | null; brand_model: string | null } | null;
  /** Changes when another vehicle of the request was approved: free spaces load again. */
  refresh?: number;
  /** Called after an approval, a queue entry or a withdrawal is saved. */
  onApproved?: () => void;
  /** Review change: the page has one Approve for all the vehicles. The panel then shows no
   * Approve of its own and reports what it lacks and how to save it. */
  onPlan?: PlanReporter;
}) {
  const { message, modal } = App.useApp();
  const [allocationId, setAllocationId] = useState<string | undefined>(
    // Never a guess: the vehicle the emails name, or the only one.
    initialAllocationId ?? (allocations.length === 1 ? allocations[0].allocation_id : undefined),
  );
  const current = allocations.find((a) => a.allocation_id === allocationId);
  // The type the email asks for; otherwise the vehicle's own type, so "move my car" moves it
  // to another car space (and a scooter to another scooter space).
  const [newType, setNewType] = useState<VehicleType>(askedType ?? current?.vehicle_type ?? "car");
  // The date the email gives; without one, staff enter it (or the reply has asked for it).
  const [date, setDate] = useState(askedDate ?? "");
  const [preview, setPreview] = useState<SwapPreview | null>(null);
  const [vehicles, setVehicles] = useState<VehicleListItem[] | null>(null);
  const [vehicleId, setVehicleId] = useState<string | undefined>();
  // DC-98: the zone to take the new space in; undefined for any zone of the new type.
  const [zoneId, setZoneId] = useState<string | undefined>();
  const [cardAction, setCardAction] = useState<CardAction>("replace");
  const [busy, setBusy] = useState(false);
  const [outcome, setOutcome] = useState<Outcome | null>(null);
  const [reload, setReload] = useState(0);
  // Set synchronously, so a double click sends one request.
  const submitting = useRef(false);
  // The vehicle to add when the holder has none of the new type, and the one added (kept,
  // so a retry or a confirmation does not add it twice).
  const [newPlate, setNewPlate] = useState(suggestedVehicle?.plate ?? "");
  const [newModel, setNewModel] = useState(suggestedVehicle?.brand_model ?? "");
  const added = useRef<{ type: VehicleType; id: string } | null>(null);

  // Step 1: the preview for the chosen allocation, type and date.
  useEffect(() => {
    if (!allocationId || !date) return;
    let live = true;
    const query = new URLSearchParams({ new_vehicle_type: newType, effective_date: date });
    tenantRequest<SwapPreview>(tenantId, `/v1/parking/allocations/${allocationId}/swap?${query}`)
      .then((shown) => {
        if (!live) return;
        setPreview(shown);
        // A zone picked before stays while it still has a free space; otherwise any zone.
        setZoneId((id) => (shown.zones.some((z) => z.zone_id === id && z.free_count > 0) ? id : undefined));
      })
      .catch((e) => live && message.error(errorMessage(e, "Could not check the free spaces.")));
    return () => {
      live = false;
    };
  }, [tenantId, allocationId, newType, date, reload, refresh, message]);

  // The confirmation approving would send (DC-96), for the space code would take in the zone
  // picked (any zone when none; DC-98, same rule as the swap). Stale once any of these change.
  const confirmFor = allocationId && date ? `${allocationId}|${newType}|${date}|${zoneId ?? ""}|${reload}` : null;
  const [confirmation, setConfirmation] = useState<{ for: string; drafts: ConfirmationDraft[] } | null>(null);
  useEffect(() => {
    if (!onPlan || !confirmFor || !allocationId) return;
    let live = true;
    const query = new URLSearchParams({ new_vehicle_type: newType, effective_date: date });
    if (zoneId) query.set("zone_id", zoneId);
    tenantRequest<ConfirmationDraft[]>(tenantId, `/v1/parking/allocations/${allocationId}/swap/confirmation?${query}`)
      .then((drafts) => live && setConfirmation({ for: confirmFor, drafts }))
      .catch(() => live && setConfirmation(null));
    return () => {
      live = false;
    };
  }, [onPlan, confirmFor, tenantId, allocationId, newType, date, zoneId]);
  const planDrafts = confirmation && confirmation.for === confirmFor ? confirmation.drafts : undefined;

  // The holder's vehicles of the new type (a car does not move onto a scooter space).
  const memberId = preview?.allocation.member_id;
  // A move within the same type keeps the vehicle on it now, when it is of the new type.
  const ownVehicleId = preview?.allocation.vehicle_id;
  const loadVehicles = useCallback(
    () =>
      memberId
        ? tenantRequest<VehicleListItem[]>(tenantId, `/v1/directory/vehicles?member_id=${memberId}`)
            .then((rows) => {
              const ofType = rows.filter((v) => v.vehicle_type === newType);
              setVehicles(ofType);
              setVehicleId((id) =>
                id === NEW_VEHICLE || (id && ofType.some((v) => v.id === id))
                  ? id
                  : (ofType.find((v) => v.id === ownVehicleId) ?? ofType[0])?.id,
              );
            })
            .catch(() => setVehicles([]))
        : Promise.resolve(),
    [tenantId, memberId, ownVehicleId, newType],
  );
  useEffect(() => {
    void loadVehicles();
  }, [loadVehicles]);

  const typeName = VEHICLE_TYPE_NAMES[newType].toLowerCase();
  // A new vehicle of the new type: the holder has none, or staff chose "a new …". Approving
  // adds it to Directory first, then moves the space onto it.
  const needsNew = vehicles !== null && (vehicles.length === 0 || vehicleId === NEW_VEHICLE);
  const ready = !!allocationId && !!date && !!preview;
  const planMissing = [
    !allocationId && "the vehicle to adjust",
    !date && "the effective date",
    ready && (needsNew ? !newPlate.trim() && `the new ${typeName}'s plate` : !vehicleId && "the vehicle on the new space"),
    ready && needsNew && !newModel.trim() && `the new ${typeName}'s make and model`,
  ].filter((m): m is string => !!m);
  const planBlocked =
    !allocationId || !date
      ? null
      : !preview
        ? CHECKING
        : (preview.limit_reason ??
          (preview.availability.free_count === 0
            ? `No ${typeName} space is free from ${formatDate(date)}: join the queue instead.`
            : null));
  // DC-85: the "How to fix" guide for what stops the approval, shown in the page's summary.
  const planGuide = !allocationId
    ? null
    : !date
      ? "adjust:no_date"
      : !preview
        ? null
        : preview.limit_reason
          ? "space_limit:block"
          : preview.availability.free_count === 0
            ? "adjust:no_free_space"
            : needsNew && (!newPlate.trim() || !newModel.trim())
              ? "adjust:new_vehicle"
              : null;

  // Saves the move; the panel's Approve or the page's one calls it.
  const save = async (confirm: boolean): Promise<Outcome> => {
    if (!allocationId || !preview) throw new Error("Not ready.");
    // A new vehicle of the new type: add it for the holder first (once, even when the swap
    // then asks for a confirmation and this runs again).
    let newVehicleId = vehicleId;
    if (needsNew) {
      if (added.current?.type !== newType) {
        const vehicle = await tenantRequest<{ id: string }>(tenantId, "/v1/directory/vehicles", "POST", {
          member_id: preview.allocation.member_id,
          plate: newPlate.trim(),
          vehicle_type: newType,
          brand_model: newModel.trim() || null,
          // An unusual plate format is confirmed with the same "Approve anyway".
          plate_confirmed: confirm,
        });
        added.current = { type: newType, id: vehicle.id };
      }
      newVehicleId = added.current?.id;
    }
    const result = await tenantRequest<{
      old_allocation: ParkedVehicle;
      new_allocation: ParkedVehicle;
      drafts: ConfirmationDraft[];
    }>(tenantId, `/v1/parking/allocations/${allocationId}/swap`, "POST", {
      new_vehicle_type: newType,
      new_vehicle_id: newVehicleId,
      zone_id: zoneId ?? null,
      effective_date: date,
      card_action: cardAction,
      confirm_short_notice: confirm,
      confirm_past_date: confirm,
      source_request_id: requestId,
    });
    const n = result.new_allocation;
    return {
      kind: "swapped",
      text: `${formatPlate(n.plate)} moves to space ${n.space_number} (${n.zone_name}) from ${formatDate(n.start_date)}; the old space ends on ${formatDate(result.old_allocation.end_date!)}.`,
      drafts: result.drafts,
    };
  };
  const saveRef = useRef(save);
  useEffect(() => {
    saveRef.current = save;
  });
  const planKey = planMissing.join("|");
  useEffect(() => {
    if (!onPlan || !allocationId) return;
    onPlan(allocationId, {
      missing: planKey ? planKey.split("|") : [],
      blocked: planBlocked,
      guide: planGuide,
      run: async (confirm) => {
        const done = await saveRef.current(confirm);
        return { text: done.text, drafts: done.drafts };
      },
      drafts: planDrafts,
    });
  }, [onPlan, allocationId, planKey, planBlocked, planGuide, planDrafts]);
  useEffect(() => {
    if (!onPlan || !allocationId) return;
    return () => onPlan(allocationId, null);
  }, [onPlan, allocationId]);

  if (allocations.length === 0) return null;

  // The vehicle, the new type and the date: shown first, before the preview can load.
  const head = (
    <>
        {allocations.length > 1 && (
          <label className="filter-field">
            <Typography.Text type="secondary">Vehicle to adjust</Typography.Text>
            <Select
              aria-label="Vehicle to adjust"
              placeholder="Choose the vehicle"
              value={allocationId}
              onChange={(value) => {
                setAllocationId(value);
                setOutcome(null);
              }}
              options={allocations.map((a) => ({
                value: a.allocation_id,
                label: `${VEHICLE_TYPE_NAMES[a.vehicle_type]} · ${formatPlate(a.plate)} · space ${a.space_number} (${a.zone_name})`,
              }))}
            />
          </label>
        )}
        <div className="filter-bar" style={{ alignItems: "flex-start" }}>
          <label className="filter-field">
            <Typography.Text type="secondary">New space type</Typography.Text>
            <Radio.Group
              value={newType}
              onChange={(e) => setNewType(e.target.value)}
              // As tall as the date box beside it, so both labels and both fields line up.
              style={{ minHeight: 40, display: "flex", alignItems: "center" }}
            >
              <Radio value="car">Car</Radio>
              <Radio value="scooter">Scooter</Radio>
            </Radio.Group>
          </label>
          <label className="filter-field">
            <Typography.Text type="secondary">Effective date (first day on the new space)</Typography.Text>
            <Input aria-label="Effective date" type="date" value={date} onChange={(e) => setDate(e.target.value)} />
          </label>
        </div>
    </>
  );
  if (!allocationId || !date || !preview) {
    return (
      <div className="ap-decide">
        {head}
        {allocationId && date ? (
          <Spin />
        ) : onPlan ? (
          // Review change: without a date nothing loads, so say why and how to go on.
          allocationId && (
            <Alert
              type="warning"
              showIcon
              title="The email gives no effective date"
              description={
                <>
                  Enter the first day on the new space if you know it; otherwise the reply asks the customer.{" "}
                  <HowToFix guideId="adjust:no_date" />
                </>
              }
            />
          )
        ) : (
          <div className="card-actions">
            <Button type="primary" disabled>
              Approve new space
            </Button>
            <ApproveHint
              text={missingText([!allocationId && "the vehicle to adjust", !date && "the effective date"])}
            />
          </div>
        )}
      </div>
    );
  }

  const free = preview.availability.free_count > 0;
  const blocked = preview.limit_reason;
  const approveMissing = missingText(planMissing);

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
      onApproved?.();
    } catch (error) {
      message.error(errorMessage(error, "Could not save. Please try again."));
    } finally {
      submitting.current = false;
      setBusy(false);
    }
  }

  const approve = () => run(save, "Check before approving");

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
      {head}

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
        <Alert
          type="error"
          showIcon
          title={blocked}
          description={
            <>
              {preview.limit_reason_vi && (
                <span className="sr-note" lang="vi" style={{ display: "block" }}>
                  {preview.limit_reason_vi}
                </span>
              )}
              <HowToFix guideId="space_limit:block" />
            </>
          }
        />
      ) : free ? (
        <>
          <Alert
            type="success"
            showIcon
            title={`${preview.availability.free_count} ${typeName} space(s) free from ${formatDate(date)}.`}
          />
          <div className="swap-space-pick">
            <label className="filter-field">
              <Typography.Text type="secondary">Zone (code takes its first free space)</Typography.Text>
              <Select
                aria-label="Zone"
                value={zoneId ?? ANY_ZONE}
                onChange={(id: string) => setZoneId(id === ANY_ZONE ? undefined : id)}
                options={[
                  { value: ANY_ZONE, label: "Any zone (the first free space)" },
                  ...preview.zones.map((z) => ({ value: z.zone_id, label: zoneFreeLabel(z), disabled: z.free_count === 0 })),
                ]}
              />
            </label>
          </div>
          {vehicles !== null && vehicles.length === 0 ? (
            // The holder has no vehicle of the new type: staff enter it here and approving adds
            // it to Directory, then moves the space onto it. Without its details the reply has
            // already asked the customer for them (DC-51, by code).
            <Alert
              type="warning"
              showIcon
              title={`${preview.allocation.member_name} has no ${typeName} in Directory`}
              description={
                <>
                  Enter the {typeName} below: approving adds it to Directory for {preview.allocation.member_name} and
                  moves the space onto it. If the email does not give it, the reply asks the customer for its plate and
                  brand and model. <HowToFix guideId="adjust:new_vehicle" />
                </>
              }
            />
          ) : (
            <label className="filter-field">
              <Typography.Text type="secondary">Vehicle on the new space</Typography.Text>
              <Select
                aria-label="Vehicle on the new space"
                value={vehicleId}
                onChange={setVehicleId}
                loading={vehicles === null}
                options={[
                  ...(vehicles ?? []).map((v) => ({
                    value: v.id,
                    label: `${formatPlate(v.plate_raw)}${v.brand_model ? ` · ${v.brand_model}` : ""}`,
                  })),
                  // Approving adds it to Directory, as for a holder with none.
                  { value: NEW_VEHICLE, label: `A new ${typeName} (approving adds it to Directory)` },
                ]}
              />
            </label>
          )}
          {needsNew && (
            <div className="swap-space-pick">
              <label className="filter-field">
                <Typography.Text type="secondary">New {typeName}&apos;s plate</Typography.Text>
                <Input aria-label="New vehicle plate" maxLength={20} value={newPlate} onChange={(e) => setNewPlate(e.target.value)} />
              </label>
              <label className="filter-field">
                <Typography.Text type="secondary">Make and model</Typography.Text>
                <Input
                  aria-label="New vehicle make and model"
                  maxLength={100}
                  placeholder={newType === "car" ? "For example, Toyota Vios" : "For example, Honda Lead"}
                  value={newModel}
                  onChange={(e) => setNewModel(e.target.value)}
                />
              </label>
            </div>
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
          {!onPlan && (
          <div className="card-actions">
            <Button type="primary" loading={busy} disabled={approveMissing !== null} onClick={() => void approve()}>
              {needsNew ? `Add the ${typeName} and approve new space` : "Approve new space"}
            </Button>
            <ApproveHint text={approveMissing} />
          </div>
          )}
          <span className="sr-note">
            The old space ends on {formatDate(previousDay(date))} and is free from{" "}
            {formatDate(date)}; billing charges each space for its own dates.
          </span>
        </>
      ) : (
        <>
          <Alert
            type="warning"
            showIcon
            title={`No ${typeName} space is free from ${formatDate(date)}.`}
            description={
              <>
                The customer keeps the current space and joins the queue for the new type.{" "}
                <HowToFix guideId="adjust:no_free_space" />
              </>
            }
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
