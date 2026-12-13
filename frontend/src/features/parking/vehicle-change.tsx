"use client";

import { formatPlate, normalizePlate } from "@/lib/plate";
import { Alert, App, Button, Card, Input, Modal, Radio, Select, Space, Spin, Table, Tag, Typography } from "antd";
import { useCallback, useEffect, useRef, useState } from "react";
import { tenantRequest } from "@/features/dev-tenant";
import type { VehicleListItem } from "@/features/directory/types";
import type { Extracted, MessageRead } from "@/features/requests/types";
import { matchVehicle } from "@/features/requests/vehicle-match";
import { ApiError, errorMessage } from "@/lib/api";
import { DraftTabs } from "./card-replacement";
import {
  type ConfirmationDraft,
  type ParkedVehicle,
  type ParkingCard,
  type StockCard,
  VEHICLE_TYPE_NAMES,
  type VehicleType,
  formatDate,
  localToday,
} from "./types";

/* Change vehicle (US-10, #51). Staff swap the vehicle on a space from an effective date: the
 * registration goes on (same space, same card or a new one, same monthly fee) and the old
 * plate stays in its vehicle history. Opened from Parking registration ("Actions", the admin
 * portal) or from a Change vehicle request ("Review and approve"). Every check is done by the
 * backend; the screen shows its reasons. */

export type CardAction = "keep" | "replace";

export type VehicleSummary = {
  vehicle_id: string;
  vehicle_type: VehicleType;
  plate: string;
  plate_verified: boolean;
  brand_model: string | null;
  member_id: string;
  member_name: string;
  active: boolean;
};

export type VehiclePeriod = {
  id: string;
  vehicle_id: string;
  plate: string;
  brand_model: string | null;
  valid_from: string;
  valid_to: string | null;
  changed_by: string;
  changed_at: string;
  /** #84: booked for a later date; the daily pass applies it then. Staff can cancel it. */
  booked?: boolean;
};

/**
 * DC-88: a vehicle change saved from a request, as Parking recorded it (the request's id is
 * on the vehicle history row). A change made in the admin portal is never one of these.
 */
export type DoneChange = {
  allocation_id: string;
  zone_name: string;
  space_number: string;
  old_vehicle: VehicleSummary;
  new_vehicle: VehicleSummary;
  card_action: CardAction;
  effective_date: string;
  changed_by: string;
  changed_at: string;
  /** #84: booked for a later date and not applied yet. */
  booked?: boolean;
};

/** "Done: space VY-01 (B01) has 59X1-777.09 instead of 59X1-234.56 from 08/12/2026, new card." */
export function doneText(d: DoneChange): string {
  if (d.booked) {
    return (
      `Booked: from ${formatDate(d.effective_date)}, space ${d.space_number} (${d.zone_name}) will have ` +
      `${formatPlate(d.new_vehicle.plate)} instead of ${formatPlate(d.old_vehicle.plate)}` +
      `${d.card_action === "replace" ? ", with a new card from stock on that day" : ", same card"}. ` +
      "The daily pass applies it on that date."
    );
  }
  return (
    `Done: space ${d.space_number} (${d.zone_name}) has ${formatPlate(d.new_vehicle.plate)} ` +
    `instead of ${formatPlate(d.old_vehicle.plate)} from ${formatDate(d.effective_date)}` +
    `${d.card_action === "replace" ? ", new card" : ", same card"}.`
  );
}

type ChangeWarning = { code: "past_date" | "unverified_plate"; message: string };

type VehicleChangePreview = {
  allocation: ParkedVehicle;
  current_vehicle: VehicleSummary;
  new_vehicle: VehicleSummary | null;
  effective_date: string;
  card_action: CardAction;
  current_card: StockCard | null;
  in_stock: number;
  suggested_card: StockCard | null;
  stock_cards: StockCard[];
  blocked_reason: string | null;
  warnings: ChangeWarning[];
  /** The confirmation the change would send (#94): set once the new vehicle is known. */
  drafts: ConfirmationDraft[];
};

type VehicleChangeResult = {
  allocation: ParkedVehicle;
  old_vehicle: VehicleSummary;
  new_vehicle: VehicleSummary;
  effective_date: string;
  card_action: CardAction;
  kept_card: ParkingCard | null;
  locked_card: ParkingCard | null;
  new_card: ParkingCard | null;
  history: VehiclePeriod[];
  already_saved: boolean;
  drafts: ConfirmationDraft[];
  /** #84: booked for a later date; the space keeps its vehicle and card until then. */
  booked?: boolean;
};

/** #94: a change approved from its request, and whether its confirmation went out. */
type VehicleChangeApproval = { change: VehicleChangeResult; sent: boolean; send_error: string | null };

/** The confirmation's send, after a change approved from a request; `retry` sends it again. */
type Sending = { sent: boolean; error: string | null; retry: () => Promise<VehicleChangeApproval> };

/** The vehicle to create when the new plate is not in Directory yet (from the request). */
export type NewVehicleSuggestion = {
  member_id: string;
  plate: string;
  plate_verified: boolean;
  brand_model: string | null;
  vehicle_type: VehicleType | null;
};

type ProposalStep = { code: string; message: string };

type VehicleChangeProposal = {
  request_id: string;
  plate: { text: string; normalized: string; verified: boolean } | null;
  brand_model: string | null;
  effective_date: string | null;
  effective_date_text: string | null;
  effective_date_candidates: string[];
  new_vehicle: VehicleSummary | null;
  vehicle_to_create: NewVehicleSuggestion | null;
  permission: { allowed: boolean; code: string; reason: string | null } | null;
  allocations: ParkedVehicle[];
  allocation_id: string | null;
  review: VehicleChangePreview | null;
  steps: ProposalStep[];
  ready: boolean;
  /** DC-88: the changes staff already approved from this request. */
  done_changes: DoneChange[];
};

/** What a request already knows, to fill the modal in. */
type Prefill = {
  newVehicleId?: string | null;
  effectiveDate?: string | null;
  sourceRequestId?: string;
  suggestion?: NewVehicleSuggestion | null;
  /** The language the customer wrote in: its confirmation draft comes first (DC-84). */
  language?: string | null;
  /** Who the reply greets (the request's `greeting_name`): the draft shows it as sent. */
  greeting?: string | null;
};

const CARD_ACTION_LABELS: Record<CardAction, string> = {
  keep: "Keep the card",
  replace: "Replace the card",
};

function vehicleLine(v: { plate: string; brand_model: string | null; vehicle_type: VehicleType }) {
  return [formatPlate(v.plate), v.brand_model, VEHICLE_TYPE_NAMES[v.vehicle_type]].filter(Boolean).join(" · ");
}

export function ChangeVehicleModal({
  tenantId,
  row,
  prefill,
  onClose,
  onSaved,
}: {
  tenantId: string;
  /** The registration whose vehicle changes; the modal is open while it is set. */
  row: ParkedVehicle | null;
  prefill?: Prefill;
  onClose: () => void;
  onSaved: () => void;
}) {
  const [result, setResult] = useState<VehicleChangeResult | null>(null);
  const [sending, setSending] = useState<Sending | null>(null);
  // The modal stays mounted between rows: forget the last result, or reopening shows it
  // again instead of the form (#84: no Cancel booking after booking a change).
  const close = () => {
    setResult(null);
    setSending(null);
    onClose();
  };
  return (
    <Modal
      title={row ? `Change vehicle · space ${row.space_number}` : ""}
      open={row !== null}
      width={720}
      footer={null}
      onCancel={close}
      destroyOnHidden
      mask={{ closable: false }}
    >
      {row && (
        <div className="replace-main">
          {result ? (
            <ChangeDone
              result={result}
              sending={sending}
              language={prefill?.language ?? null}
              onClose={close}
              onSent={() => {
                setSending((old) => old && { ...old, sent: true, error: null });
                onSaved();
              }}
            />
          ) : (
            <ChangeForm
              tenantId={tenantId}
              row={row}
              prefill={prefill}
              onCancel={close}
              onDone={(done, sent) => {
                setResult(done);
                setSending(sent ?? null);
                onSaved();
              }}
            />
          )}
          {!result && (
            <details className="replace-rules">
              <summary>Rules</summary>
              <ul>
                <li>The registration goes on with the new vehicle: same space, same monthly fee.</li>
                <li>The new vehicle must belong to the same owner and be of the same type as the space.</li>
                <li>A different vehicle type is an Adjust space request, not a vehicle change.</li>
                <li>
                  Effective date: today, earlier, or later. A later date is booked: the space keeps its vehicle and card
                  until that day, then the daily pass makes the change. Cancel a booking in the vehicle history.
                </li>
                <li>Keep: the card moves to the new plate. Replace: the old card is locked, a new one comes from stock.</li>
              </ul>
            </details>
          )}
        </div>
      )}
    </Modal>
  );
}

function ChangeForm({
  tenantId,
  row,
  prefill,
  onCancel,
  onDone,
}: {
  tenantId: string;
  row: ParkedVehicle;
  prefill?: Prefill;
  onCancel: () => void;
  onDone: (result: VehicleChangeResult, sending?: Sending) => void;
}) {
  const { message, modal } = App.useApp();
  const [vehicles, setVehicles] = useState<VehicleListItem[] | null>(null);
  const [newVehicleId, setNewVehicleId] = useState<string | undefined>(prefill?.newVehicleId ?? undefined);
  const [effectiveDate, setEffectiveDate] = useState(prefill?.effectiveDate ?? localToday());
  const [cardAction, setCardAction] = useState<CardAction>("keep");
  const [newCardId, setNewCardId] = useState<string | undefined>();
  const [preview, setPreview] = useState<VehicleChangePreview | null>(null);
  const [history, setHistory] = useState<VehiclePeriod[]>([]);
  const [adding, setAdding] = useState(false);
  const [saving, setSaving] = useState(false);
  // Set synchronously, so a double click sends one request (the server also dedupes).
  const submitting = useRef(false);
  // #94: from a request, approving also sends the confirmation (one email per key).
  const fromRequest = prefill?.sourceRequestId ?? null;
  const [reply, setReply] = useState("");
  const key = useRef(`vehicle-change-${crypto.randomUUID()}`);
  const today = localToday();

  const loadVehicles = useCallback(
    () =>
      tenantRequest<VehicleListItem[]>(tenantId, `/v1/directory/vehicles?member_id=${row.member_id}`)
        .then(setVehicles)
        .catch(() => setVehicles([])),
    [tenantId, row.member_id],
  );

  useEffect(() => {
    void loadVehicles();
    void tenantRequest<VehiclePeriod[]>(tenantId, `/v1/parking/allocations/${row.allocation_id}/vehicles`)
      .then(setHistory)
      .catch(() => setHistory([]));
  }, [tenantId, row.allocation_id, loadVehicles]);

  // #84: cancelling a booked change lets the space take another change: check again.
  const [checkAgain, setCheckAgain] = useState(0);
  const cancelBooking = async () => {
    try {
      setHistory(
        await tenantRequest<VehiclePeriod[]>(
          tenantId,
          `/v1/parking/allocations/${row.allocation_id}/vehicle-change/cancel`,
          "POST",
        ),
      );
      setCheckAgain((n) => n + 1);
      message.success("The booked vehicle change was cancelled.");
    } catch (error) {
      message.error(errorMessage(error, "Could not cancel the booking."));
    }
  };

  useEffect(() => {
    if (!effectiveDate) return;
    let current = true;
    const query = new URLSearchParams({ effective_date: effectiveDate, card_action: cardAction });
    if (newVehicleId) query.set("new_vehicle_id", newVehicleId);
    // The confirmation names the replacement card staff picked.
    if (cardAction === "replace" && newCardId) query.set("new_card_id", newCardId);
    tenantRequest<VehicleChangePreview>(tenantId, `/v1/parking/allocations/${row.allocation_id}/vehicle-change?${query}`)
      .then((shown) => current && setPreview(shown))
      .catch((e) => current && message.error(errorMessage(e, "Could not check the change.")));
    return () => {
      current = false;
    };
  }, [tenantId, row.allocation_id, newVehicleId, effectiveDate, cardAction, newCardId, message, checkAgain]);

  // Only the owner's other vehicles can take the space.
  const choices = (vehicles ?? []).filter((v) => v.id !== row.vehicle_id);
  const blocked = preview?.blocked_reason ?? null;
  // #84: a date after today books the change; the daily pass applies it on that date.
  const later = !!effectiveDate && effectiveDate > today;
  const pickedCardId = newCardId ?? preview?.suggested_card?.id;
  const replyText = preview?.drafts.length ? reply.trim() : "";
  const canSave =
    !!preview && !blocked && !!newVehicleId && !!effectiveDate && !saving && (!fromRequest || !!replyText);

  async function save() {
    if (!preview || submitting.current) return;
    const warnings = preview.warnings;
    if (warnings.length > 0 || fromRequest) {
      const confirmed = await modal.confirm({
        title: warnings.length > 0 ? "Check before approving" : "Approve and send this reply?",
        content: (
          <>
            {warnings.length > 0 && (
              <ul style={{ paddingLeft: 18, margin: 0 }}>
                {warnings.map((w) => (
                  <li key={w.code}>{w.message}</li>
                ))}
              </ul>
            )}
            {fromRequest && (
              <p style={{ margin: warnings.length > 0 ? "8px 0 0" : 0 }}>
                The change is saved and the confirmation goes to the customer in the request&apos;s email thread. A
                sent email cannot be taken back.
              </p>
            )}
          </>
        ),
        okText: warnings.length > 0 ? "Approve anyway" : "Approve and send reply",
        cancelText: "Go back",
      });
      if (!confirmed) return;
    }
    const codes = new Set(warnings.map((w) => w.code));
    const change = (confirmAll: boolean) => ({
      new_vehicle_id: newVehicleId,
      effective_date: effectiveDate,
      card_action: cardAction,
      // #84: a booked change takes its card from stock on the date, not one picked now.
      new_card_id: cardAction === "replace" && !later ? (pickedCardId ?? null) : null,
      confirm_past_date: confirmAll || codes.has("past_date"),
      confirm_unverified_plate: confirmAll || codes.has("unverified_plate"),
    });
    const body = replyText;
    const approve = (confirmAll: boolean) =>
      tenantRequest<VehicleChangeApproval>(tenantId, `/v1/requests/${fromRequest}/vehicle-change/approve`, "POST", {
        allocation_id: row.allocation_id,
        ...change(confirmAll),
        reply_body: body,
        idempotency_key: key.current,
      });
    const send = async (confirmAll: boolean): Promise<{ done: VehicleChangeResult; sending?: Sending }> => {
      if (!fromRequest) {
        const done = await tenantRequest<VehicleChangeResult>(
          tenantId,
          `/v1/parking/allocations/${row.allocation_id}/vehicle-change`,
          "POST",
          change(confirmAll),
        );
        return { done };
      }
      const approved = await approve(confirmAll);
      // A retry saves nothing again (Parking returns the saved change) and sends one email.
      return {
        done: approved.change,
        sending: { sent: approved.sent, error: approved.send_error, retry: () => approve(true) },
      };
    };
    submitting.current = true;
    setSaving(true);
    try {
      let done: { done: VehicleChangeResult; sending?: Sending };
      try {
        done = await send(false);
      } catch (error) {
        // A warning the screen had not shown yet (the date passed meanwhile): ask once more.
        if (!(error instanceof ApiError && error.code === "confirmation_required")) throw error;
        const confirmed = await modal.confirm({
          title: "Check before approving",
          content: error.detail,
          okText: "Approve anyway",
          cancelText: "Go back",
        });
        if (!confirmed) return;
        done = await send(true);
      }
      const saved = `Space ${done.done.allocation.space_number} now has vehicle ${formatPlate(done.done.new_vehicle.plate)}.`;
      if (done.sending && !done.sending.sent) message.warning(`${saved} The reply was not sent.`);
      else message.success(done.sending ? `${saved} The confirmation was sent to the customer.` : saved);
      onDone(done.done, done.sending);
    } catch (error) {
      message.error(errorMessage(error, "Could not change the vehicle. Please try again."));
    } finally {
      submitting.current = false;
      setSaving(false);
    }
  }

  return (
    <>
      <div className="replace-head">
        <h2>
          {row.company_name} · {row.member_name}
        </h2>
      </div>
      <p className="ops-note replace-lead">
        Space {row.space_number} ({row.zone_name}) · since {formatDate(row.start_date)}
        {row.end_date ? ` until ${formatDate(row.end_date)}` : ""} · card {row.card_code ?? "none"}
      </p>

      <dl className="card-facts replace-facts">
        <dt>Current vehicle</dt>
        <dd>{vehicleLine(row)}</dd>
      </dl>

      <label className="filter-field replace-field-wide">
        <Typography.Text type="secondary">New vehicle (owner&apos;s vehicles in Directory)</Typography.Text>
        <Select
          aria-label="New vehicle"
          placeholder="Choose the new vehicle"
          loading={vehicles === null}
          value={newVehicleId}
          onChange={setNewVehicleId}
          notFoundContent="The owner has no other vehicle. Add it below."
          options={choices.map((v) => ({
            value: v.id,
            label: `${vehicleLine({ plate: v.plate_raw, brand_model: v.brand_model, vehicle_type: v.vehicle_type })}${
              v.plate_verified ? "" : " · plate unverified"
            }`,
          }))}
        />
      </label>
      {adding ? (
        <AddVehicle
          tenantId={tenantId}
          row={row}
          suggestion={prefill?.suggestion ?? null}
          onCancel={() => setAdding(false)}
          onAdded={(id) => {
            setAdding(false);
            void loadVehicles().then(() => setNewVehicleId(id));
          }}
        />
      ) : (
        <Button type="link" size="small" onClick={() => setAdding(true)}>
          {prefill?.suggestion ? `Add vehicle ${formatPlate(prefill.suggestion.plate)} to Directory` : "Add a new vehicle for this owner"}
        </Button>
      )}

      <label className="filter-field replace-field">
        <Typography.Text type="secondary">Effective date (first day of the new vehicle)</Typography.Text>
        <Input
          aria-label="Effective date"
          type="date"
          value={effectiveDate}
          onChange={(e) => setEffectiveDate(e.target.value)}
        />
      </label>

      <fieldset className="replace-reasons">
        <legend>Parking card</legend>
        <Radio.Group value={cardAction} onChange={(e) => setCardAction(e.target.value)}>
          <Radio value="keep">
            {CARD_ACTION_LABELS.keep}
            <span className="ops-note">
              {" "}
              · {preview?.current_card ? `card ${preview.current_card.code} moves to the new plate` : "no card to move"}
            </span>
          </Radio>
          <Radio value="replace" disabled={preview !== null && preview.in_stock === 0}>
            {CARD_ACTION_LABELS.replace}
            <span className="ops-note">
              {" "}
              ·{" "}
              {later
                ? `${preview?.current_card ? `card ${preview.current_card.code} is locked and ` : ""}a new card comes from stock on ${formatDate(effectiveDate)}`
                : `${preview?.current_card ? `card ${preview.current_card.code} is locked, ` : ""}a new card from stock (${preview?.in_stock ?? "…"} in stock)`}
            </span>
          </Radio>
        </Radio.Group>
        {/* CONFIRM(#51, BeBee): which one is the rule; both are built, keep by default. */}
      </fieldset>
      {cardAction === "replace" && !later && preview && preview.stock_cards.length > 0 && (
        <label className="filter-field replace-field">
          <Typography.Text type="secondary">New card from stock</Typography.Text>
          <Select
            aria-label="New card from stock"
            showSearch={{ optionFilterProp: "label" }}
            value={pickedCardId}
            onChange={setNewCardId}
            options={preview.stock_cards.map((c) => ({ value: c.id, label: `${c.code} · in stock` }))}
          />
        </label>
      )}

      {!preview ? (
        <Spin />
      ) : blocked ? (
        <Alert type="error" showIcon className="replace-alert" title={blocked} />
      ) : (
        <>
          {preview.new_vehicle && (
            <dl className="card-facts replace-facts">
              <dt>New vehicle</dt>
              <dd>
                {vehicleLine(preview.new_vehicle)}
                {!preview.new_vehicle.plate_verified && (
                  <Tag color="orange" style={{ marginLeft: 8 }}>
                    Plate unverified
                  </Tag>
                )}
              </dd>
              <dt>From</dt>
              <dd>{formatDate(effectiveDate)}</dd>
            </dl>
          )}
          {preview.warnings.map((w) => (
            <Alert key={w.code} type="warning" showIcon className="replace-alert" title={w.message} />
          ))}
          <p className="replace-lead">The monthly fee does not change: it stays one registration.</p>
          {fromRequest && (
            <>
              <h3 className="replace-subhead">Reply to the customer</h3>
              {preview.drafts.length > 0 ? (
                <>
                  <p className="ops-note">
                    Written by code from the change. Check or edit it: approving sends the open tab&apos;s text.
                  </p>
                  <DraftTabs
                    drafts={preview.drafts}
                    language={prefill?.language ?? null}
                    greeting={prefill?.greeting ?? null}
                    onChange={setReply}
                  />
                </>
              ) : (
                <p className="ops-note">Choose the new vehicle to see the confirmation.</p>
              )}
            </>
          )}
        </>
      )}

      <VehicleHistory history={history} onCancelBooking={cancelBooking} />

      <div className="card-actions replace-buttons">
        <Button onClick={onCancel}>Cancel</Button>
        <Button
          type="primary"
          loading={saving}
          disabled={!canSave || (cardAction === "replace" && !pickedCardId)}
          onClick={() => void save()}
        >
          {fromRequest ? "Approve and send reply" : "Approve vehicle change"}
        </Button>
      </div>
    </>
  );
}

/** Staff create the new vehicle first when its plate is not in Directory (same owner). */
export function AddVehicle({
  tenantId,
  row,
  suggestion,
  onCancel,
  onAdded,
}: {
  tenantId: string;
  row: ParkedVehicle;
  suggestion: NewVehicleSuggestion | null;
  onCancel: () => void;
  onAdded: (vehicleId: string) => void;
}) {
  const { message, modal } = App.useApp();
  const [plate, setPlate] = useState(suggestion?.plate ?? "");
  const [brandModel, setBrandModel] = useState(suggestion?.brand_model ?? "");
  const [saving, setSaving] = useState(false);

  async function add() {
    const send = (plateConfirmed: boolean) =>
      tenantRequest<{ id: string }>(tenantId, "/v1/directory/vehicles", "POST", {
        member_id: row.member_id,
        plate: plate.trim(),
        // The space's type: another type is an Adjust space request.
        vehicle_type: row.vehicle_type,
        brand_model: brandModel.trim() || null,
        plate_confirmed: plateConfirmed,
      });
    setSaving(true);
    try {
      let created: { id: string };
      try {
        created = await send(false);
      } catch (error) {
        if (!(error instanceof ApiError && error.code === "confirmation_required")) throw error;
        const confirmed = await modal.confirm({
          title: "Plate in an unusual format",
          content: error.detail,
          okText: "Save as unverified",
          cancelText: "Fix the plate",
        });
        if (!confirmed) return;
        created = await send(true);
      }
      message.success(`Vehicle ${plate.trim()} added for ${row.member_name}.`);
      onAdded(created.id);
    } catch (error) {
      message.error(errorMessage(error, "Could not add the vehicle."));
    } finally {
      setSaving(false);
    }
  }

  return (
    <div style={{ display: "grid", gap: 8, margin: "8px 0 16px" }}>
      <Typography.Text strong>
        New {VEHICLE_TYPE_NAMES[row.vehicle_type].toLowerCase()} for {row.member_name}
      </Typography.Text>
      <div className="filter-bar">
        <label className="filter-field">
          <Typography.Text type="secondary">Plate</Typography.Text>
          <Input aria-label="Plate" value={plate} maxLength={20} onChange={(e) => setPlate(e.target.value)} />
        </label>
        <label className="filter-field">
          <Typography.Text type="secondary">Make and model</Typography.Text>
          <Input
            aria-label="Make and model"
            value={brandModel}
            maxLength={100}
            onChange={(e) => setBrandModel(e.target.value)}
          />
        </label>
      </div>
      <Space>
        <Button onClick={onCancel}>Cancel</Button>
        <Button type="primary" loading={saving} disabled={!plate.trim()} onClick={() => void add()}>
          Add vehicle
        </Button>
      </Space>
    </div>
  );
}

function VehicleHistory({
  history,
  onCancelBooking,
}: {
  history: VehiclePeriod[];
  /** #84: cancels the change booked for a later date; shown on its row when given. */
  onCancelBooking?: () => Promise<void>;
}) {
  const [cancelling, setCancelling] = useState(false);
  if (history.length === 0) return null;
  return (
    <>
      <h3 className="replace-subhead">Vehicle history</h3>
      <Table<VehiclePeriod>
        size="small"
        rowKey="id"
        pagination={false}
        dataSource={history}
        columns={[
          { title: "Plate", dataIndex: "plate", render: (plate: string) => formatPlate(plate) },
          { title: "Make and model", dataIndex: "brand_model", render: (v: string | null) => v ?? "" },
          { title: "From", dataIndex: "valid_from", render: formatDate },
          { title: "To", dataIndex: "valid_to", render: (v: string | null) => (v ? formatDate(v) : "Now") },
          {
            title: "",
            key: "booked",
            render: (_: unknown, p: VehiclePeriod) =>
              p.booked ? (
                <>
                  <Tag color="blue">Booked</Tag>
                  {onCancelBooking && (
                    <Button
                      size="small"
                      danger
                      loading={cancelling}
                      onClick={() => {
                        setCancelling(true);
                        void onCancelBooking().finally(() => setCancelling(false));
                      }}
                    >
                      Cancel booking
                    </Button>
                  )}
                </>
              ) : null,
          },
        ]}
      />
    </>
  );
}

function ChangeDone({
  result,
  sending,
  language,
  onClose,
  onSent,
}: {
  result: VehicleChangeResult;
  /** Set when the change was approved from a request: its confirmation's send (#94). */
  sending: Sending | null;
  language: string | null;
  onClose: () => void;
  onSent: () => void;
}) {
  const { message } = App.useApp();
  const [retrying, setRetrying] = useState(false);
  const [retryError, setRetryError] = useState<string | null>(null);
  const retry = async () => {
    if (!sending || retrying) return;
    setRetrying(true);
    try {
      const again = await sending.retry();
      if (again.sent) {
        message.success("The confirmation was sent to the customer.");
        onSent();
      } else {
        setRetryError(again.send_error);
      }
    } catch (error) {
      setRetryError(errorMessage(error, "The reply was not sent."));
    } finally {
      setRetrying(false);
    }
  };
  const card = result.booked
    ? result.kept_card
      ? `${result.kept_card.code} kept; it moves to the new vehicle on ${formatDate(result.effective_date)}`
      : result.locked_card
        ? `Old card ${result.locked_card.code} is locked and a new card comes from stock on ${formatDate(result.effective_date)}`
        : "No card"
    : result.kept_card
      ? `${result.kept_card.code} kept, now on ${formatPlate(result.kept_card.plate)}`
      : result.new_card
      ? `New card ${result.new_card.code}${result.locked_card ? `; old card ${result.locked_card.code} locked (keeps ${formatPlate(result.locked_card.plate)})` : ""}`
      : "No card";
  return (
    <>
      <Alert
        type={result.already_saved ? "info" : "success"}
        showIcon
        className="replace-alert"
        title={
          result.already_saved
            ? "This change was already saved. Nothing was changed again."
            : result.booked
              ? `Booked: from ${formatDate(result.effective_date)}, space ${result.allocation.space_number} will have vehicle ${formatPlate(result.new_vehicle.plate)}. The daily pass applies it on that date.`
              : `Space ${result.allocation.space_number} now has vehicle ${formatPlate(result.new_vehicle.plate)}.`
        }
      />
      <dl className="card-facts replace-facts">
        <dt>Space</dt>
        <dd>
          {result.allocation.space_number} ({result.allocation.zone_name}) · {result.allocation.company_name}
        </dd>
        <dt>Old vehicle</dt>
        <dd>{vehicleLine(result.old_vehicle)}</dd>
        <dt>New vehicle</dt>
        <dd>
          {vehicleLine(result.new_vehicle)} · from {formatDate(result.effective_date)}
        </dd>
        <dt>Card</dt>
        <dd>{card}</dd>
      </dl>
      <VehicleHistory history={result.history} />
      {sending ? (
        sending.sent ? (
          <Alert
            type="success"
            showIcon
            className="replace-alert"
            title="The confirmation was sent to the customer. It is in the request's conversation."
          />
        ) : (
          <Alert
            type="error"
            showIcon
            className="replace-alert"
            title="The change is saved, but the reply was not sent."
            description={retryError ?? sending.error}
            action={
              <Button size="small" loading={retrying} onClick={() => void retry()}>
                Send reply
              </Button>
            }
          />
        )
      ) : (
        <>
          <h3 className="replace-subhead">Confirmation draft</h3>
          <p className="ops-note">A change made here is not sent to anyone. Copy the draft if the customer asked.</p>
          <DraftTabs drafts={result.drafts} language={language} />
        </>
      )}
      <div className="card-actions replace-buttons">
        <Button type="primary" onClick={onClose}>
          Done
        </Button>
      </div>
    </>
  );
}

const STEP_TYPES: Record<string, "error" | "warning" | "info"> = {
  unknown_sender: "error",
  not_authorised: "error",
  blocked: "error",
  no_allocation: "error",
  owner_unknown: "error",
  plate_unverified: "warning",
  same_vehicle: "warning",
  confirm: "warning",
  effective_date_suggested: "warning",
  effective_date_ambiguous: "warning",
};

const NO_MESSAGES: MessageRead[] = [];

/** The request detail's "Vehicle change" card: what the email proposes, built by code. */
export function VehicleChangeCard({
  tenantId,
  requestId,
  messages = NO_MESSAGES,
  extracted = null,
  language = null,
  greeting = null,
}: {
  tenantId: string;
  requestId: string;
  /** The request's emails and checked details: the space is found from a plate or owner in them. */
  messages?: MessageRead[];
  extracted?: Extracted | null;
  /** The language the customer wrote in: the confirmation draft in it comes first. */
  language?: string | null;
  /** Who the reply greets (the request's `greeting_name`). */
  greeting?: string | null;
}) {
  const [allocationId, setAllocationId] = useState<string | undefined>();
  const [proposal, setProposal] = useState<VehicleChangeProposal | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [reviewing, setReviewing] = useState(false);
  const [refresh, setRefresh] = useState(0);

  useEffect(() => {
    let current = true;
    const query = allocationId ? `?allocation_id=${allocationId}` : "";
    tenantRequest<VehicleChangeProposal>(tenantId, `/v1/requests/${requestId}/vehicle-change${query}`)
      .then((shown) => {
        if (!current) return;
        // Several spaces and none chosen yet: take the one the emails name, when code finds it.
        if (!allocationId && !shown.allocation_id && shown.allocations.length > 1) {
          const found = matchVehicle(shown.allocations, messages, extracted, true).row;
          if (found) {
            setAllocationId(found.allocation_id);
            return;
          }
        }
        setProposal(shown);
        setError(null);
      })
      .catch((e) => current && setError(errorMessage(e, "Could not build the proposal.")));
    return () => {
      current = false;
    };
  }, [tenantId, requestId, allocationId, refresh, messages, extracted]);

  // DC-88: the changes Parking recorded for this request. The one to the plate the emails
  // give now replaces the steps; any other (a plate corrected later) is still listed.
  const doneChanges = proposal?.done_changes ?? [];
  const done =
    doneChanges.find((d) => !!proposal?.plate && normalizePlate(d.new_vehicle.plate) === proposal.plate.normalized) ??
    null;

  const chosen = proposal?.allocations.find((a) => a.allocation_id === proposal.allocation_id) ?? null;

  return (
    <Card
      size="small"
      title="Vehicle change"
      extra={
        <Button size="small" type="primary" disabled={!chosen || !!done} onClick={() => setReviewing(true)}>
          Review and approve
        </Button>
      }
    >
      {error ? (
        <Alert type="error" showIcon title={error} />
      ) : !proposal ? (
        <Spin />
      ) : (
        <Space orientation="vertical" style={{ width: "100%" }}>
          <dl className="card-facts">
            <dt>New plate</dt>
            <dd>
              {proposal.plate ? proposal.plate.text : "Not in the email"}
              {proposal.plate && !proposal.plate.verified && (
                <Tag color="orange" style={{ marginLeft: 8 }}>
                  Unverified
                </Tag>
              )}
              {proposal.new_vehicle ? (
                <Tag color="green" style={{ marginLeft: 8 }}>
                  In Directory · {proposal.new_vehicle.member_name}
                </Tag>
              ) : (
                proposal.plate && <Tag style={{ marginLeft: 8 }}>Not in Directory yet</Tag>
              )}
            </dd>
            <dt>Make and model</dt>
            <dd>{proposal.brand_model ?? "Not in the email"}</dd>
            <dt>Effective date</dt>
            <dd>
              {proposal.effective_date
                ? formatDate(proposal.effective_date)
                : proposal.effective_date_candidates.length
                  ? proposal.effective_date_candidates.map(formatDate).join(" or ")
                  : "Not in the email"}
            </dd>
            <dt>Space</dt>
            <dd>
              {proposal.allocations.length > 1 ? (
                <Select
                  aria-label="Space"
                  size="small"
                  style={{ minWidth: 260 }}
                  placeholder="Choose the space"
                  value={proposal.allocation_id ?? undefined}
                  onChange={setAllocationId}
                  options={proposal.allocations.map((a) => ({
                    value: a.allocation_id,
                    label: `${a.space_number} (${a.zone_name}) · ${formatPlate(a.plate)}`,
                  }))}
                />
              ) : chosen ? (
                `${chosen.space_number} (${chosen.zone_name}) · now ${formatPlate(chosen.plate)}`
              ) : (
                "None"
              )}
            </dd>
          </dl>
          {doneChanges.map((d) => (
            <Alert key={d.allocation_id + d.changed_at} type="success" showIcon title={doneText(d)} />
          ))}
          {done ? null : proposal.steps.length === 0 ? (
            <Alert type="success" showIcon title="Ready: staff can approve as proposed." />
          ) : (
            proposal.steps.map((s) => (
              <Alert key={s.code + s.message} type={STEP_TYPES[s.code] ?? "info"} showIcon title={s.message} />
            ))
          )}
          <Typography.Text type="secondary">
            Proposed by code from what the AI read; nothing changes until staff approve.
          </Typography.Text>
        </Space>
      )}
      <ChangeVehicleModal
        tenantId={tenantId}
        row={reviewing ? chosen : null}
        prefill={{
          newVehicleId: proposal?.new_vehicle?.vehicle_id ?? null,
          effectiveDate: proposal?.effective_date ?? null,
          sourceRequestId: requestId,
          suggestion: proposal?.vehicle_to_create ?? null,
          language,
          greeting,
        }}
        onClose={() => setReviewing(false)}
        onSaved={() => setRefresh((n) => n + 1)}
      />
    </Card>
  );
}
