"use client";

import { Alert, App, Button, Input, Select, Typography } from "antd";
import { useRef, useState } from "react";
import { tenantRequest } from "@/features/dev-tenant";
import { errorMessage } from "@/lib/api";
import { type ParkedVehicle, VEHICLE_TYPE_NAMES, type VehicleType, formatDate, localToday } from "./types";

/* Cancel a space (US-12, #53): the customer gives the last day of use.
 *
 * Workflow on this panel:
 * 1. Staff pick the allocation and check the last day of use (the AI's date when it read one;
 *    without one, staff ask the customer in the reply first).
 * 2. The panel shows the effect: the space is free after that day, the card is locked from
 *    the next day, and the final month is half (last day on or before the 15th) or full.
 * 3. "Approve cancel" ends the allocation through the parking API (`end_reason` cancelled).
 *    The backend calculates the final month; the result shows its answer.
 * A past last day needs a staff reason, and the bilingual confirmation draft and the
 * freed-space offer (US-09) come with US-12's backend; the panel says so.
 * Decisions: docs/decisions/DC-53-us-12-cancel-space.md. */

type Allocation = {
  allocation_id: string;
  vehicle_type: VehicleType;
  plate: string;
  zone_name: string;
  space_number: string;
  start_date: string;
  end_date: string | null;
};

const MONTH = { full: "a full month", half: "half a month" } as const;

/** The day after `value` ("2026-12-10" gives "2026-12-11"). */
function nextDay(value: string) {
  const [year, month, day] = value.split("-").map(Number);
  return new Date(Date.UTC(year, month - 1, day + 1)).toISOString().slice(0, 10);
}

export function CancelSpacePanel({
  tenantId,
  allocations,
  askedEnd,
}: {
  tenantId: string;
  /** The requesting company's current allocations. */
  allocations: Allocation[];
  /** The last day of use the AI read from the email, when it could. */
  askedEnd: string | null;
}) {
  const { message, modal } = App.useApp();
  const [allocationId, setAllocationId] = useState(allocations[0]?.allocation_id);
  const [endDate, setEndDate] = useState(askedEnd ?? "");
  const [busy, setBusy] = useState(false);
  const [ended, setEnded] = useState<ParkedVehicle | null>(null);
  // Set synchronously, so a double click sends one request.
  const submitting = useRef(false);

  if (allocations.length === 0) return null;
  const chosen = allocations.find((a) => a.allocation_id === allocationId);
  const label = (a: Allocation) =>
    `${VEHICLE_TYPE_NAMES[a.vehicle_type]} · ${a.plate} · space ${a.zone_name}-${a.space_number}`;

  if (ended) {
    return (
      <Alert
        type="success"
        showIcon
        title={`Cancelled: ${ended.plate} on space ${ended.zone_name}-${ended.space_number} ends ${formatDate(ended.end_date!)}.`}
        description={
          <>
            The final month is charged as {ended.last_month ? MONTH[ended.last_month] : "the rate cards say"}. The
            card {ended.card_code ?? ""} is locked from {formatDate(nextDay(ended.end_date!))}. Tell the customer
            in the reply and remind them to return the card to the front desk.
          </>
        }
      />
    );
  }

  const past = endDate !== "" && endDate < localToday();
  const beforeStart = chosen !== undefined && endDate !== "" && endDate < chosen.start_date;
  // CONFIRM(#53): a preview route in US-12's backend will return this; the rule is the one
  // in billing (last day on or before the 15th is half a month), and the approval shows
  // the backend's own answer.
  const finalMonth = endDate ? (Number(endDate.slice(8)) <= 15 ? "half" : "full") : null;
  const blocked = !chosen
    ? "Pick the allocation."
    : !endDate
      ? "The email has no last day of use. Ask the customer in the reply first."
      : beforeStart
        ? `The last day cannot be before the start, ${formatDate(chosen.start_date)}.`
        : past
          ? "A past last day needs a staff reason; recording it comes with US-12's backend. Make it under Parking registration for now."
          : null;

  const approve = () =>
    modal.confirm({
      title: `Cancel ${chosen!.plate} on space ${chosen!.zone_name}-${chosen!.space_number}?`,
      content: `The last day of use is ${formatDate(endDate)}. The space is free after it and the card is locked from ${formatDate(nextDay(endDate))}.`,
      okText: "Approve cancel",
      cancelText: "Go back",
      onOk: async () => {
        if (submitting.current) return;
        submitting.current = true;
        setBusy(true);
        try {
          const done = await tenantRequest<ParkedVehicle>(
            tenantId,
            `/v1/parking/allocations/${chosen!.allocation_id}/end`,
            "POST",
            { end_date: endDate, end_reason: "cancelled" },
          );
          setEnded(done);
          message.success("The space is cancelled.");
        } catch (e) {
          message.error(errorMessage(e, "Could not cancel the space."));
        } finally {
          submitting.current = false;
          setBusy(false);
        }
      },
    });

  return (
    <div>
      <dl className="sr-facts">
        <dt>Allocation</dt>
        <dd>
          {allocations.length > 1 ? (
            <Select
              aria-label="Allocation"
              size="small"
              style={{ minWidth: 300 }}
              value={allocationId}
              onChange={setAllocationId}
              options={allocations.map((a) => ({ value: a.allocation_id, label: label(a) }))}
            />
          ) : (
            label(allocations[0])
          )}
        </dd>
        <dt>Last day of use</dt>
        <dd>
          <Input
            aria-label="Last day of use"
            type="date"
            size="small"
            style={{ width: 170 }}
            value={endDate}
            onChange={(e) => setEndDate(e.target.value)}
          />{" "}
          {askedEnd ? (
            <Typography.Text type="secondary">AI read {formatDate(askedEnd)}</Typography.Text>
          ) : (
            <Typography.Text type="danger">Not in the email</Typography.Text>
          )}
        </dd>
        {endDate && !beforeStart && (
          <>
            <dt>Effect</dt>
            <dd>
              Free after {formatDate(endDate)} · card locked from {formatDate(nextDay(endDate))} · final month{" "}
              {MONTH[finalMonth!]}
            </dd>
          </>
        )}
      </dl>

      {chosen?.end_date && (
        <Alert
          type="info"
          showIcon
          className="sr-mt"
          title={`This allocation already ends ${formatDate(chosen.end_date)}; approving sets the new last day.`}
        />
      )}
      {blocked && endDate && <Alert type="warning" showIcon className="sr-mt" title={blocked} />}

      <div className="card-actions sr-mt">
        <Button type="primary" loading={busy} disabled={blocked !== null} title={blocked ?? undefined} onClick={approve}>
          Approve cancel
        </Button>
      </div>
      <p className="sr-note sr-mt">
        Last day on or before the 15th: half a month; after the 15th: a full month. The confirmation
        draft in both languages and offering the freed space to the queue (US-09) come with US-12&apos;s
        backend; write the reply on the right for now.
      </p>
    </div>
  );
}
