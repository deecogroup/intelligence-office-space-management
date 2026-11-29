"use client";

import { Alert, App, Button, Input, Select, Spin, Typography } from "antd";
import { useEffect, useRef, useState } from "react";
import { tenantRequest } from "@/features/dev-tenant";
import { errorMessage } from "@/lib/api";
import { DraftTabs } from "./card-replacement";
import {
  type ConfirmationDraft,
  type ParkedVehicle,
  VEHICLE_TYPE_NAMES,
  type VehicleType,
  formatDate,
} from "./types";

/* Cancel a space (US-12, #53): the customer gives the last day of use.
 *
 * Workflow on this panel:
 * 1. Staff pick the allocation and check the last day of use (the AI's date when it read one;
 *    without one, staff ask the customer in the reply first).
 * 2. The API previews the effect: the final month is half (last day on or before the 15th)
 *    or full, and the card is locked from the next day. A past last day needs a reason.
 * 3. "Approve cancel" ends the allocation (`end_reason` cancelled) for the request's company
 *    only, and returns the confirmation in both languages for staff to send.
 * The daily pass (US-09) locks the card the day after the last day and offers the freed
 * space to the first in the queue.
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

type CancelPreview = {
  allocation: ParkedVehicle;
  end_date: string;
  last_month: "full" | "half";
  card_locked_from: string;
  reason_required: boolean;
};

type CancelRead = { allocation: ParkedVehicle; card_locked_from: string; drafts: ConfirmationDraft[] };

const MONTH = { full: "a full month", half: "half a month" } as const;

export function CancelSpacePanel({
  tenantId,
  companyId,
  allocations,
  askedEnd,
}: {
  tenantId: string;
  /** The company of the request: another company's allocation is refused. */
  companyId: string;
  /** The requesting company's current allocations. */
  allocations: Allocation[];
  /** The last day of use the AI read from the email, when it could. */
  askedEnd: string | null;
}) {
  const { message, modal } = App.useApp();
  const [allocationId, setAllocationId] = useState(allocations[0]?.allocation_id);
  const [endDate, setEndDate] = useState(askedEnd ?? "");
  const [reason, setReason] = useState("");
  const [preview, setPreview] = useState<CancelPreview | null>(null);
  const [previewError, setPreviewError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState<CancelRead | null>(null);
  // Set synchronously, so a double click sends one request.
  const submitting = useRef(false);

  // Step 2: the backend's preview for the chosen allocation and day.
  useEffect(() => {
    if (!allocationId || !endDate) return;
    let live = true;
    const query = new URLSearchParams({ end_date: endDate, company_id: companyId });
    tenantRequest<CancelPreview>(tenantId, `/v1/parking/allocations/${allocationId}/cancel?${query}`)
      .then((shown) => {
        if (!live) return;
        setPreview(shown);
        setPreviewError(null);
      })
      .catch((e) => {
        if (!live) return;
        setPreview(null);
        setPreviewError(errorMessage(e, "Could not check the cancel."));
      });
    return () => {
      live = false;
    };
  }, [tenantId, companyId, allocationId, endDate]);

  if (allocations.length === 0) return null;
  const label = (a: Allocation) =>
    `${VEHICLE_TYPE_NAMES[a.vehicle_type]} · ${a.plate} · space ${a.zone_name}-${a.space_number}`;

  if (done) {
    const ended = done.allocation;
    return (
      <>
        <Alert
          type="success"
          showIcon
          title={`Cancelled: ${ended.plate} on space ${ended.zone_name}-${ended.space_number} ends ${formatDate(ended.end_date!)}.`}
          description={`The final month is charged as ${ended.last_month ? MONTH[ended.last_month] : "the rate cards say"}. The card is locked from ${formatDate(done.card_locked_from)}. Check the confirmation below and send it in the reply.`}
        />
        <div className="sr-mt">
          <DraftTabs drafts={done.drafts} />
        </div>
      </>
    );
  }

  // The preview answers for the current choice only once it has arrived.
  const current = preview && preview.allocation.allocation_id === allocationId && preview.end_date === endDate ? preview : null;
  const needsReason = current?.reason_required ?? false;
  const blocked = !allocationId
    ? "Pick the allocation."
    : !endDate
      ? "The email has no last day of use. Ask the customer in the reply first."
      : previewError
        ? previewError
        : !current
          ? "Checking…"
          : needsReason && !reason.trim()
            ? "The last day of use has passed. Give a reason."
            : null;

  const approve = () =>
    modal.confirm({
      title: `Cancel ${current!.allocation.plate} on space ${current!.allocation.zone_name}-${current!.allocation.space_number}?`,
      content: `The last day of use is ${formatDate(endDate)}. The card is locked from ${formatDate(current!.card_locked_from)}.`,
      okText: "Approve cancel",
      cancelText: "Go back",
      onOk: async () => {
        if (submitting.current) return;
        submitting.current = true;
        setBusy(true);
        try {
          const body = { end_date: endDate, company_id: companyId, reason: needsReason ? reason.trim() : null };
          setDone(
            await tenantRequest<CancelRead>(tenantId, `/v1/parking/allocations/${allocationId}/cancel`, "POST", body),
          );
          message.success("The space is cancelled.");
        } catch (e) {
          message.error(errorMessage(e, "Could not cancel the space."));
        } finally {
          submitting.current = false;
          setBusy(false);
        }
      },
    });

  const chosen = allocations.find((a) => a.allocation_id === allocationId);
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
        {current && (
          <>
            <dt>Effect</dt>
            <dd>
              Free after {formatDate(current.end_date)} · card locked from {formatDate(current.card_locked_from)} · final
              month {MONTH[current.last_month]}
            </dd>
          </>
        )}
        {needsReason && (
          <>
            <dt>Reason</dt>
            <dd>
              <Input
                aria-label="Reason for a past last day"
                size="small"
                maxLength={300}
                placeholder="Why the last day is in the past"
                value={reason}
                onChange={(e) => setReason(e.target.value)}
              />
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
      {endDate && !current && !previewError && <Spin size="small" />}
      {previewError && <Alert type="warning" showIcon className="sr-mt" title={previewError} />}

      <div className="card-actions sr-mt">
        <Button type="primary" loading={busy} disabled={blocked !== null} title={blocked ?? undefined} onClick={approve}>
          Approve cancel
        </Button>
      </div>
      <p className="sr-note sr-mt">
        Last day on or before the 15th: half a month; after the 15th: a full month. The card works
        through the last day and is locked the next day, when the space is offered to the first in
        the queue.
      </p>
    </div>
  );
}
