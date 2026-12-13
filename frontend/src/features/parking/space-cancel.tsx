"use client";

import { Alert, App, Button, Input, Select, Spin, Typography } from "antd";
import { useEffect, useRef, useState } from "react";
import { tenantRequest } from "@/features/dev-tenant";
import { errorMessage } from "@/lib/api";
import { HowToFix } from "@/features/help/help-panel";
import { formatPlate } from "@/lib/plate";
import { ApproveHint, CHECKING, type PlanReporter, missingText } from "./missing";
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
  /** The confirmation approving would send, the customer's language first. */
  drafts: ConfirmationDraft[];
};

type CancelRead = { allocation: ParkedVehicle; card_locked_from: string; drafts: ConfirmationDraft[] };

const MONTH = { full: "a full month", half: "half a month" } as const;

export function CancelSpacePanel({
  tenantId,
  companyId,
  allocations,
  askedEnd,
  initialAllocationId = null,
  onPlan,
}: {
  tenantId: string;
  /** The company of the request: another company's allocation is refused. */
  companyId: string;
  /** The requesting company's current allocations. */
  allocations: Allocation[];
  /** The last day of use the AI read from the email, when it could. */
  askedEnd: string | null;
  /** The allocation the request names (found by code from its plate or owner). */
  initialAllocationId?: string | null;
  /** Review change: the page has one Approve for all the vehicles. The panel then shows no
   * button of its own and reports what it lacks and how to save it. */
  onPlan?: PlanReporter;
}) {
  const { message, modal } = App.useApp();
  const [allocationId, setAllocationId] = useState<string | undefined>(
    // Never a guess: the vehicle the emails name, or the only one.
    initialAllocationId ?? (allocations.length === 1 ? allocations[0].allocation_id : undefined),
  );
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

  // The preview answers for the current choice only once it has arrived.
  const current = preview && preview.allocation.allocation_id === allocationId && preview.end_date === endDate ? preview : null;
  const needsReason = current?.reason_required ?? false;
  const planMissing = [
    !allocationId && "the vehicle whose space ends",
    !endDate && "the last day of use",
    needsReason && !reason.trim() && "a reason (the last day of use has passed)",
  ].filter((m): m is string => !!m);
  const planBlocked = planMissing.length > 0 ? null : (previewError ?? (current ? null : CHECKING));
  // DC-85: the "How to fix" guide for what stops the approval, shown in the page's summary.
  const planGuide = !allocationId
    ? null
    : !endDate
      ? "cancel:no_end_date"
      : needsReason && !reason.trim()
        ? "cancel:past_end"
        : previewError
          ? "cancel:refused"
          : null;

  // Saves the cancel; the page's Approve calls it through the plan.
  const save = async (): Promise<CancelRead> => {
    if (!allocationId) throw new Error("No vehicle chosen.");
    const body = { end_date: endDate, company_id: companyId, reason: needsReason ? reason.trim() : null };
    return tenantRequest<CancelRead>(tenantId, `/v1/parking/allocations/${allocationId}/cancel`, "POST", body);
  };
  const saveRef = useRef(save);
  useEffect(() => {
    saveRef.current = save;
  });
  const planKey = planMissing.join("|");
  const planDrafts = current?.drafts;
  useEffect(() => {
    if (!onPlan || !allocationId) return;
    onPlan(allocationId, {
      missing: planKey ? planKey.split("|") : [],
      blocked: planBlocked,
      guide: planGuide,
      run: async () => {
        const done = await saveRef.current();
        const ended = done.allocation;
        return {
          text: `${formatPlate(ended.plate)} on space ${ended.space_number} (${ended.zone_name}) ends ${formatDate(ended.end_date!)}; the card is locked from ${formatDate(done.card_locked_from)}.`,
          drafts: done.drafts,
        };
      },
      drafts: planDrafts,
    });
  }, [onPlan, allocationId, planKey, planBlocked, planGuide, planDrafts]);
  useEffect(() => {
    if (!onPlan || !allocationId) return;
    return () => onPlan(allocationId, null);
  }, [onPlan, allocationId]);

  if (allocations.length === 0) return null;
  const label = (a: Allocation) =>
    `${VEHICLE_TYPE_NAMES[a.vehicle_type]} · ${formatPlate(a.plate)} · space ${a.space_number} (${a.zone_name})`;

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

  const missing = missingText([
    !allocationId && "the vehicle whose space ends",
    !endDate && "the last day of use (the reply asks the customer)",
  ]);
  const blocked = missing
    ? missing
    : previewError
        ? previewError
        : !current
          ? CHECKING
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
          setDone(await save());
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
        {/* One vehicle: chosen above the panel (Review change), so not repeated here. */}
        {allocations.length > 1 && (
          <>
            <dt>Vehicle</dt>
            <dd>
              <Select
                aria-label="Vehicle whose space ends"
                style={{ minWidth: 300 }}
                placeholder="Choose the vehicle"
                value={allocationId}
                onChange={setAllocationId}
                options={allocations.map((a) => ({ value: a.allocation_id, label: label(a) }))}
              />
            </dd>
          </>
        )}
        <dt>Last day of use</dt>
        <dd>
          <Input
            aria-label="Last day of use"
            type="date"
            style={{ width: 170 }}
            value={endDate}
            onChange={(e) => setEndDate(e.target.value)}
          />
          {askedEnd ? (
            <Typography.Text type="secondary" style={{ marginLeft: 20 }}>AI read {formatDate(askedEnd)}</Typography.Text>
          ) : (
            <>
              <Typography.Text type="danger" style={{ marginLeft: 20 }}>Not in the email</Typography.Text>
              {!endDate && <HowToFix guideId="cancel:no_end_date" />}
            </>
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
                maxLength={300}
                placeholder="Why the last day is in the past"
                value={reason}
                onChange={(e) => setReason(e.target.value)}
              />
              {!reason.trim() && <HowToFix guideId="cancel:past_end" />}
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
      {previewError && (
        <Alert
          type="warning"
          showIcon
          className="sr-mt"
          title={previewError}
          description={<HowToFix guideId="cancel:refused" />}
        />
      )}

      {!onPlan && (
        <div className="card-actions sr-mt">
          <Button type="primary" loading={busy} disabled={blocked !== null} title={blocked ?? undefined} onClick={approve}>
            Approve cancel
          </Button>
          <ApproveHint text={blocked === "Checking…" ? null : blocked} />
        </div>
      )}
      <p className="sr-note sr-mt">
        Last day on or before the 15th: half a month; after the 15th: a full month. The card works
        through the last day and is locked the next day, when the space is offered to the first in
        the queue.
      </p>
    </div>
  );
}
