"use client";

import { App, Button, Select, Spin } from "antd";
import { type ReactNode, useCallback, useEffect, useState } from "react";
import { tenantRequest } from "@/features/dev-tenant";
import { StatusChip } from "./chips";
import { AiReadPanel, ReplyPanel } from "./request-detail";
import {
  FIELD_NAMES,
  type RequestDetail,
  formatAge,
  formatDate,
} from "./types";

/**
 * The review screens a request opens (ui-ux-design: "Approve allocation (US-07)" and
 * "Change, adjust, cancel review (US-10 to US-12)"). They gather what staff check before
 * deciding: the proposed space or the allocation to change, the parking cards, the checks,
 * and the reply. The reply is sent for real (US-17). Approving, changing and cancelling an
 * allocation from here are not wired yet: those buttons say why (ui-guide.md, principle 6).
 */

type Props = {
  tenantId: string;
  requestId: string;
  onBack: () => void;
  onChanged: () => void;
};

type CardStock = { in_stock: number; next_code: string | null };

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
  return detail.type === "new_space" ? <ApproveAllocation {...props} /> : <ReviewChange {...props} />;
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

function Check({ ok, children }: { ok: boolean; children: ReactNode }) {
  return (
    <li className={ok ? "sr-check-ok" : "sr-check-no"}>
      <span aria-hidden>{ok ? "✓" : "✗"}</span> {children}
      <span className="sr-visually-hidden">{ok ? " (passed)" : " (not passed)"}</span>
    </li>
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

/** US-07: approve a space for a New space request. */
function ApproveAllocation(props: ScreenProps) {
  const { tenantId, detail } = props;
  const [stock, setStock] = useState<CardStock | null>(null);
  const check = detail.availability;
  const candidates = check?.candidates ?? [];
  const [spaceId, setSpaceId] = useState<string | null>(candidates[0]?.space_id ?? null);
  const e = detail.extracted;

  useEffect(() => {
    void tenantRequest<CardStock>(tenantId, "/v1/parking/cards/stock").then(setStock);
  }, [tenantId]);

  const type = e?.vehicle_type ? VEHICLE[e.vehicle_type] : null;
  const start = e?.start_date?.value ? formatDate(e.start_date.value) : null;
  const missing = detail.details_missing.map((f) => FIELD_NAMES[f] ?? f);
  const free = (check?.free_count ?? 0) > 0;
  const cardsOk = (stock?.in_stock ?? 0) >= 1;

  return (
    <Frame
      detail={detail}
      title="Approve allocation"
      onBack={props.onBack}
      lead={`${sender(detail)}${type ? ` for 1 ${type.toLowerCase()} space` : ""}${start ? ` from ${start}` : ""}.`}
      aside={
        <ReplyAndDecision
          {...props}
          decisions={
            <>
              <Button type="primary" disabled>
                Approve and send reply
              </Button>
              <Button disabled>Offer waitlist instead</Button>
            </>
          }
          blockedNote={
            <>
              Approving from the request is not wired yet: the plate in the email must first be a
              vehicle registered in Directory. For now, register it and approve under{" "}
              <b>Parking → Parking registration</b>, then send the reply here. The waitlist comes
              with US-08. To ask for missing details, send the reply with the question.
            </>
          }
        />
      }
    >
      <Section label="Proposed spaces" title="Proposed spaces">
        <p className="sr-note">Allocations start on a date and run month by month until someone cancels.</p>
        <div className="sr-table-wrap">
          <table className="sr-table">
            <thead>
              <tr>
                <th>Vehicle</th>
                <th>Plate</th>
                <th>Space</th>
                <th>Start</th>
              </tr>
            </thead>
            <tbody>
              <tr>
                <td>
                  {type ?? <span className="sr-missing-text">Car or scooter?</span>}
                  {e?.vehicle_model ? ` · ${e.vehicle_model}` : ""}
                </td>
                <td className="sr-num">
                  {e?.plate ? (
                    <>
                      {e.plate.normalized}
                      {!e.plate.verified && <span className="sr-flag sr-tone-amber">Unverified</span>}
                    </>
                  ) : (
                    <span className="sr-missing-text">Missing</span>
                  )}
                </td>
                <td>
                  {candidates.length > 0 ? (
                    <Select
                      aria-label="Space"
                      size="small"
                      value={spaceId}
                      onChange={setSpaceId}
                      style={{ minWidth: 150 }}
                      options={candidates.map((c) => ({
                        value: c.space_id,
                        label: `${c.zone_name} · ${c.number}`,
                      }))}
                    />
                  ) : (
                    <span className="sr-missing-text">{check ? "None free" : "Not checked yet"}</span>
                  )}
                </td>
                <td>{start ?? <span className="sr-missing-text">Missing</span>}</td>
              </tr>
            </tbody>
          </table>
        </div>
        <p className="sr-note sr-mt">The monthly fee is on the payment notice (US-20), worked out from the rate card.</p>
      </Section>

      <Section label="Parking cards" title="Parking cards">
        <p className="sr-note">One card per vehicle, from stock, handed out at the front desk.</p>
        <dl className="sr-facts">
          <dt>{type ?? "Vehicle"} cards needed</dt>
          <dd>
            1 ·{" "}
            <span className={cardsOk ? "sr-ok-text" : "sr-missing-text"}>
              {stock ? `${stock.in_stock} in stock${stock.next_code ? `, next ${stock.next_code}` : ""}` : "…"}
            </span>
          </dd>
        </dl>
      </Section>

      <Section label="Checks" title="Checks before approving">
        <ul className="sr-checks-list">
          <Check ok={detail.member_id !== null}>
            {detail.member_id ? `Sender is a member of ${detail.company_name}` : "Sender is not a known member"}
          </Check>
          <Check ok={missing.length === 0}>
            {missing.length === 0 ? "Every detail the request needs is here" : `Still missing: ${missing.join(", ")}`}
          </Check>
          <Check ok={free}>
            {check
              ? free
                ? `${check.free_count} ${VEHICLE[check.vehicle_type].toLowerCase()} space(s) free from ${formatDate(check.start_date)}`
                : "No space of this type is free"
              : "Free spaces not checked yet"}
          </Check>
          <Check ok={cardsOk}>{cardsOk ? "Enough cards in stock" : "No card in stock"}</Check>
          <Check ok={!e?.start_date_too_soon}>
            {e?.start_date_too_soon ? "Start date too soon to register the card" : "Start date leaves time to register the card"}
          </Check>
        </ul>
      </Section>

      <AiReadPanel detail={detail} />
    </Frame>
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
            {VEHICLE[a.vehicle_type]} · {a.plate}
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
            <Button type="primary" disabled>
              {primary}
            </Button>
          }
          blockedNote={
            <>
              Changing the allocation from the request comes with {story}. For now make the change
              under <b>Parking → Parking registration</b>, then send the reply here.
            </>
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
