"use client";

import { formatPlate } from "@/lib/plate";
import { App, Button, Spin } from "antd";
import { type ReactNode, useCallback, useEffect, useState } from "react";
import { tenantRequest } from "@/features/dev-tenant";
import { SpaceSwapPanel } from "@/features/parking/space-swap";
import { StatusChip } from "./chips";
import { ReplyPanel } from "./request-detail";
import {
  type RequestDetail,
  formatAge,
  formatDate,
} from "./types";

/**
 * The review screen for a change, adjustment or cancellation (ui-ux-design: "Change, adjust,
 * cancel review (US-10 to US-12)"): what the customer wrote, the company's allocations, what
 * the change would be, and the reply, which is sent for real (US-17). Making the change from
 * here is not wired yet: that button says why (ui-guide.md, principle 6). New space requests
 * are approved on their own page (US-07, `/requests/approve`).
 */

type Props = {
  tenantId: string;
  requestId: string;
  onBack: () => void;
  onChanged: () => void;
};

type Allocation = {
  vehicle_id: string;
  vehicle_type: "car" | "scooter";
  plate: string;
  brand_model: string | null;
  allocation_id: string;
  zone_name: string;
  space_number: string;
  start_date: string;
  end_date: string | null;
};

const VEHICLE = { car: "Car", scooter: "Scooter" } as const;

export function RequestReview({ tenantId, requestId, onBack, onChanged }: Props) {
  const { message } = App.useApp();
  const [detail, setDetail] = useState<RequestDetail | null>(null);

  const load = useCallback(
    () =>
      tenantRequest<RequestDetail>(tenantId, `/v1/requests/${requestId}`)
        .then(setDetail)
        .catch(() => message.error("Could not load the request.")),
    [tenantId, requestId, message],
  );
  useEffect(() => {
    void load();
  }, [load]);

  if (!detail) return <Spin />;

  const changed = (next: RequestDetail) => {
    setDetail(next);
    onChanged();
  };
  const props = { tenantId, detail, onBack, onChanged: changed };
  // New space requests are approved on their own page (US-07, `/requests/approve`).
  return <ReviewChange {...props} />;
}

type ScreenProps = {
  tenantId: string;
  detail: RequestDetail;
  onBack: () => void;
  onChanged: (next: RequestDetail) => void;
};

function Frame({
  detail,
  title,
  lead,
  onBack,
  children,
  aside,
}: {
  detail: RequestDetail;
  title: string;
  lead: ReactNode;
  onBack: () => void;
  children: ReactNode;
  aside: ReactNode;
}) {
  return (
    <div className="sr-review">
      <p className="sr-crumbs">
        <button type="button" className="sr-link" onClick={onBack}>
          Service requests
        </button>{" "}
        / #{detail.request_number} / {title}
      </p>
      <div className="sr-review-head">
        <h1>{title}</h1>
        <StatusChip status={detail.status} />
      </div>
      <p className="sr-review-lead">{lead}</p>
      <div className="sr-review-cols">
        <div className="sr-review-main">{children}</div>
        <aside className="sr-review-aside">{aside}</aside>
      </div>
    </div>
  );
}

function Section({ label, title, children }: { label: string; title: string; children: ReactNode }) {
  return (
    <section className="sr-panel sr-review-section" aria-label={label}>
      <h2>{title}</h2>
      {children}
    </section>
  );
}

function sender(detail: RequestDetail) {
  const latest = [...detail.messages].reverse().find((m) => m.direction === "in");
  return `${detail.company_name ?? "Not matched to a member"} · ${detail.sender_external_id} · asked ${formatAge(latest?.received_at ?? detail.created_at)}`;
}

/** The reply and the decision buttons, the right column of both screens. */
function ReplyAndDecision({
  tenantId,
  detail,
  onChanged,
  onBack,
  decisions,
  blockedNote,
}: ScreenProps & { decisions: ReactNode; blockedNote: ReactNode }) {
  return (
    <>
      <ReplyPanel tenantId={tenantId} detail={detail} onChanged={onChanged} />
      <section className="sr-panel" aria-label="Decision">
        <h2 className="sr-review-h2">Decision</h2>
        <div className="sr-review-decisions">
          {decisions}
          <button type="button" className="sr-link" onClick={onBack}>
            Back to the request
          </button>
        </div>
        <p className="sr-note sr-mt">{blockedNote}</p>
      </section>
    </>
  );
}

type Tab = "vehicle" | "adjust" | "cancel";
const TABS: { key: Tab; label: string; type: string }[] = [
  { key: "vehicle", label: "Change vehicle", type: "change_vehicle" },
  { key: "adjust", label: "Adjust space", type: "adjust_space" },
  { key: "cancel", label: "Cancel space", type: "cancel_space" },
];

/** US-10 to US-12: change the vehicle, adjust or cancel a space. */
function ReviewChange(props: ScreenProps) {
  const { tenantId, detail } = props;
  const suggested = TABS.find((t) => t.type === detail.type)?.key ?? "vehicle";
  const [tab, setTab] = useState<Tab>(suggested);
  const [allocations, setAllocations] = useState<Allocation[] | null>(null);
  const [picked, setPicked] = useState<string | null>(null);
  const e = detail.extracted;
  const latestIn = [...detail.messages].reverse().find((m) => m.direction === "in");

  useEffect(() => {
    if (!detail.company_id) return;
    void tenantRequest<Allocation[]>(
      tenantId,
      `/v1/parking/vehicles?${new URLSearchParams({ company_id: detail.company_id })}`,
    ).then((rows) => {
      setAllocations(rows);
      setPicked(rows[0]?.allocation_id ?? null);
    });
  }, [tenantId, detail.company_id]);

  const primary = {
    vehicle: "Approve change and send reply",
    adjust: "Approve new space and send reply",
    cancel: "Approve cancel and send reply",
  }[tab];
  const story = { vehicle: "US-10", adjust: "US-11", cancel: "US-12" }[tab];

  const allocationPicker = (legend: string) =>
    !detail.company_id ? (
      <p className="sr-missing-text">The sender is not matched to a company, so their allocations are unknown.</p>
    ) : allocations === null ? (
      <Spin size="small" />
    ) : allocations.length === 0 ? (
      <p className="sr-note">{detail.company_name} has no current allocation.</p>
    ) : (
      <fieldset className="sr-outcome">
        <legend>{legend}</legend>
        {allocations.map((a) => (
          <label key={a.allocation_id} className="sr-radio-row">
            <input
              type="radio"
              name="allocation"
              checked={picked === a.allocation_id}
              onChange={() => setPicked(a.allocation_id)}
            />{" "}
            {VEHICLE[a.vehicle_type]} · {formatPlate(a.plate)}
            {a.brand_model ? ` · ${a.brand_model}` : ""} · space {a.zone_name}-{a.space_number}
            {a.end_date ? ` · ends ${formatDate(a.end_date)}` : ""}
          </label>
        ))}
      </fieldset>
    );

  return (
    <Frame
      detail={detail}
      title="Review change"
      onBack={props.onBack}
      lead={`${sender(detail)}. Choose what kind of change this is; the AI suggested the first tab.`}
      aside={
        <ReplyAndDecision
          {...props}
          decisions={
            // Change vehicle (US-10) and Adjust space (US-11) are approved in their own
            // panels; Cancel space waits for US-12.
            tab === "cancel" ? (
              <Button type="primary" disabled>
                {primary}
              </Button>
            ) : null
          }
          blockedNote={
            tab === "vehicle" ? (
              <>
                Approve the change in the <b>Vehicle change</b> panel of the request, then send
                the reply here.
              </>
            ) : tab === "adjust" ? (
              <>
                Approve the new space or join the queue under <b>Adjust spaces</b>, then send the
                reply here.
              </>
            ) : (
              <>
                Changing the allocation from the request comes with {story}. For now make the
                change under <b>Parking → Parking registration</b>, then send the reply here.
              </>
            )
          }
        />
      }
    >
      <div role="tablist" aria-label="Kind of change" className="sr-tabs">
        {TABS.map((t) => (
          <button
            key={t.key}
            type="button"
            role="tab"
            aria-selected={tab === t.key}
            className="sr-tab"
            onClick={() => setTab(t.key)}
          >
            {t.label}
            {t.key === suggested && <span className="sr-ai"> · AI</span>}
          </button>
        ))}
      </div>

      <Section label="What the customer wrote" title="What they wrote">
        <p className="sr-body">{latestIn?.has_text ? latestIn.body_text : "(No text)"}</p>
      </Section>

      {tab === "vehicle" && (
        <Section label="Change vehicle" title="Change the vehicle on an allocation">
          <p className="sr-note">The space, card and fee stay the same. Only the plate changes; it is still one allocation.</p>
          {allocationPicker("Which vehicle?")}
          <dl className="sr-facts sr-mt">
            <dt>New plate</dt>
            <dd>{e?.plate?.normalized ?? <span className="sr-missing-text">Missing</span>}</dd>
            <dt>New brand and model</dt>
            <dd>{e?.vehicle_model ?? <span className="sr-missing-text">Missing</span>}</dd>
            <dt>Effective from</dt>
            <dd>{e?.start_date?.value ? formatDate(e.start_date.value) : <span className="sr-missing-text">Missing</span>}</dd>
          </dl>
          <p className="sr-note sr-mt">A change of vehicle type (scooter to car) goes through Adjust space, because the space and fee change.</p>
        </Section>
      )}

      {tab === "adjust" && (
        <Section label="Adjust space" title="Adjust spaces">
          <p className="sr-note">Add a space, or move to another one. A move ends the old allocation and starts a new one.</p>
          <dl className="sr-facts">
            <dt>Now</dt>
            <dd>
              {allocations === null
                ? "…"
                : allocations.length === 0
                  ? "No current allocation"
                  : allocations.map((a) => `${VEHICLE[a.vehicle_type]} ${a.zone_name}-${a.space_number}`).join(", ")}
            </dd>
            <dt>Asked</dt>
            <dd>
              {e?.vehicle_type ? VEHICLE[e.vehicle_type] : "Vehicle type missing"}
              {e?.start_date?.value ? ` from ${formatDate(e.start_date.value)}` : ""}
            </dd>
          </dl>
          {allocations && allocations.length > 0 && (
            <div className="sr-mt">
              <SpaceSwapPanel
                tenantId={tenantId}
                requestId={detail.id}
                allocations={allocations}
                askedType={e?.vehicle_type ?? null}
                askedDate={e?.start_date?.value ?? null}
              />
            </div>
          )}
        </Section>
      )}

      {tab === "cancel" && (
        <Section label="Cancel space" title="Cancel a space">
          <p className="sr-note">The allocation gets an end date; the space is free after it.</p>
          {allocationPicker("Which allocation?")}
          <dl className="sr-facts sr-mt">
            <dt>End date</dt>
            <dd>{e?.end_date?.value ? formatDate(e.end_date.value) : <span className="sr-missing-text">Missing</span>}</dd>
          </dl>
          <p className="sr-note sr-mt">
            If the end date is on or before the 15th, the last month is charged as half. Remind the
            customer to return the card to the front desk.
          </p>
        </Section>
      )}
    </Frame>
  );
}
