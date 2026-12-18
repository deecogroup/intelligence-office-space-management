"use client";

import { formatPlate, normalizePlate } from "@/lib/plate";
import { Alert, App, Button, Input, Radio, Select, Spin } from "antd";
import { type ReactNode, useCallback, useEffect, useRef, useState } from "react";
import { tenantRequest } from "@/features/dev-tenant";
import { CancelSpacePanel } from "@/features/parking/space-cancel";
import { DraftTabs } from "@/features/parking/card-replacement";
import {
  type ApprovalPlan,
  type ApprovalResult,
  CHECKING,
  type PlanReporter,
  missingText,
} from "@/features/parking/missing";
import { SpaceSwapPanel } from "@/features/parking/space-swap";
import { type ConfirmationDraft, type ParkedVehicle, localToday } from "@/features/parking/types";
import { type CardAction, type DoneChange, doneText } from "@/features/parking/vehicle-change";
import { ApiError, errorMessage } from "@/lib/api";
import { personalGreeting } from "@/lib/greeting";
import type { VehicleListItem } from "@/features/directory/types";
import { HowToFix } from "@/features/help/help-panel";
import { StatusChip } from "./chips";
import { AiReadPanel, ReplyPanel } from "./request-detail";
import { RichText } from "./rich-text";
import {
  type PlateValue,
  type RequestDetail,
  STATUS_NAMES,
  formatAge,
  formatDate,
  formatDateTime,
} from "./types";
import { matchVehicles, namedWithoutSpace, plainName } from "./vehicle-match";

/**
 * The review screen for a change, adjustment or cancellation (ui-ux-design: "Change, adjust,
 * cancel review (US-10 to US-12)"): what the AI read (checked by code), the vehicle the
 * change is about (found by code from the plate or the owner's name in the emails, else
 * asked of the customer), what the change would be, and the reply, which is sent for real (US-17). Making the change from
 * here is not wired yet: that button says why (ui-guide.md, principle 6). New space requests
 * are approved on their own page (US-07, `/requests/approve`).
 */

type Props = {
  tenantId: string;
  requestId: string;
  onBack: () => void;
  onChanged: () => void;
};

/** A vehicle holding a space now (Parking's vehicle list). */
type Allocation = ParkedVehicle;

/** One vehicle in the summary above the page's single Approve. */
type SummaryItem = { key: string; label: string; plan: ApprovalPlan };

/** What the page's Approve saved, per vehicle (allocation id). */
type Approved = Record<string, ApprovalResult & { label: string }>;

const VEHICLE = { car: "Car", scooter: "Scooter" } as const;

/** Spaces a company holds and the most its lease allows, per vehicle type (null: no limit). */
type Lease = Record<"car" | "scooter", { held: number; limit: number | null }>;

/** "1 car space", "2 scooter spaces". */
function spaces(count: number, type: "car" | "scooter") {
  return `${count} ${type} space${count === 1 ? "" : "s"}`;
}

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
  // The reply to the customer's latest email went out already: the AI's reply is sent by
  // itself (DC-41), so staff have nothing to check or send here.
  const latestIn = [...detail.messages].reverse().find((m) => m.direction === "in");
  const sent = latestIn
    ? [...detail.messages].reverse().find((m) => m.direction === "out" && m.received_at >= latestIn.received_at)
    : undefined;
  return (
    <>
      {sent ? (
        <section className="sr-panel" aria-label="Reply">
          <h2 className="sr-review-h2">
            Reply <span className="sr-ai">· {sent.sent_by === "system" ? "sent automatically" : "sent"} {formatAge(sent.received_at)}</span>
          </h2>
          <p className="sr-note">
            {sent.sent_by === "system"
              ? "The AI's reply went to the customer by itself; staff do not need to check it."
              : "This reply went to the customer."}
          </p>
          <div className="sr-sent-reply">
            <RichText text={sent.body_text} />
          </div>
        </section>
      ) : (
        <ReplyPanel tenantId={tenantId} detail={detail} onChanged={onChanged} />
      )}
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
type ReplyLanguage = "vi" | "en";

/**
 * One email from each vehicle's confirmation, in the chosen language. Each confirmation is
 * "greeting, text, sign-off"; with several that share them, the email has the greeting once
 * (with the sender's name, `who`, as the send writes it) and the sign-off once, each
 * vehicle's text between.
 */
function confirmationBody(drafts: ConfirmationDraft[][], language: ReplyLanguage, who: string | null | undefined) {
  return personalGreeting(joinConfirmations(drafts, language), who);
}

function joinConfirmations(drafts: ConfirmationDraft[][], language: ReplyLanguage) {
  const bodies = drafts
    .map((list) => (list.find((d) => d.language === language) ?? list[0])?.body.trim())
    .filter((b): b is string => !!b);
  const parts = bodies.map((b) => b.split(/\n\s*\n/));
  const [first] = parts;
  const shared =
    parts.length > 1 &&
    parts.every((p) => p.length > 2 && p[0] === first[0] && p[p.length - 1] === first[first.length - 1]);
  if (!shared) return bodies.join("\n\n");
  return [first[0], ...parts.flatMap((p) => p.slice(1, -1)), first[first.length - 1]].join("\n\n");
}
const TABS: { key: Tab; label: string; type: string }[] = [
  { key: "vehicle", label: "Change vehicle", type: "change_vehicle" },
  { key: "adjust", label: "Adjust space", type: "adjust_space" },
  { key: "cancel", label: "Cancel space", type: "cancel_space" },
];

/** DC-85: the "How to fix" guide when the emails do not say which vehicle, per tab. */
const NO_VEHICLE_GUIDE: Record<Tab, string> = {
  vehicle: "warn:no_vehicle",
  adjust: "adjust:no_vehicle",
  cancel: "cancel:no_vehicle",
};

/** US-10 to US-12: change the vehicle, adjust or cancel a space. */
function ReviewChange(props: ScreenProps) {
  const { tenantId, detail } = props;
  const { message, modal } = App.useApp();
  const suggested = TABS.find((t) => t.type === detail.type)?.key ?? "vehicle";
  const [tab, setTab] = useState<Tab>(suggested);
  const [allocations, setAllocations] = useState<Allocation[] | null>(null);
  // The vehicles staff chose, one dropdown each; until they change one, those the emails name.
  const [staffPicks, setStaffPicks] = useState<(string | null)[] | null>(null);
  // Bumped after an approval: the vehicles and the vehicles' panels load again.
  const [reload, setReload] = useState(0);
  // Adjust and Cancel: what each vehicle's panel lacks and how to save it, by allocation id.
  const [plans, setPlans] = useState<Record<string, ApprovalPlan>>({});
  const reportPlan: PlanReporter = useCallback((id, plan) => {
    setPlans((old) => {
      const next = { ...old };
      if (plan) next[id] = plan;
      else delete next[id];
      return next;
    });
  }, []);
  // Change vehicle: the parking card per vehicle (kept unless staff choose a new one).
  const [cards, setCards] = useState<Record<string, CardAction>>({});
  // What the page's Approve saved, per tab and vehicle; saved ones are not sent again.
  const [approvedBy, setApprovedBy] = useState<Record<Tab, Approved>>({ vehicle: {}, adjust: {}, cancel: {} });
  const [busy, setBusy] = useState(false);
  // Change vehicle: the Directory vehicle added for a new plate, so a retry adds it once.
  const addedVehicles = useRef(new Map<string, string>());
  // #94, #96: once every vehicle is approved, their confirmation goes to the customer (one
  // email per key, so a retry after a failed send sends once). Text from code, not the AI.
  const [confirmKey, setConfirmKey] = useState(() => `change-confirm-${crypto.randomUUID()}`);
  const [confirmation, setConfirmation] = useState<{
    tab: Tab;
    drafts: ConfirmationDraft[][];
    language: ReplyLanguage;
    body: string;
    sent: boolean;
    error: string | null;
  } | null>(null);
  // The confirmation's language, chosen before approving: the customer's (Vietnamese stays
  // Vietnamese, anything else English, as the AI replies), or the other one.
  const [replyLanguage, setReplyLanguage] = useState<ReplyLanguage>(detail.language === "vi" ? "vi" : "en");
  const [resending, setResending] = useState(false);
  const e = detail.extracted;

  useEffect(() => {
    if (!detail.company_id) return;
    void tenantRequest<Allocation[]>(
      tenantId,
      `/v1/parking/vehicles?${new URLSearchParams({ company_id: detail.company_id })}`,
    ).then(setAllocations);
  }, [tenantId, detail.company_id, reload]);

  // DC-53: the company's Directory vehicles, to tell staff when the email names one that
  // holds no space (Cancel and Adjust space), rather than "the email does not say which".
  const [owned, setOwned] = useState<VehicleListItem[]>([]);
  useEffect(() => {
    if (!detail.company_id) return;
    void tenantRequest<VehicleListItem[]>(
      tenantId,
      `/v1/directory/vehicles?${new URLSearchParams({ company_id: detail.company_id })}`,
    )
      .then(setOwned)
      .catch(() => setOwned([]));
  }, [tenantId, detail.company_id, reload]);

  // DC-88: Change vehicle already approved for this request, as Parking recorded it (the
  // request's id is on the change), shown as done instead of "missing". Read again with the
  // vehicle list, which reloads after each approval.
  const newPlateKeys = [e?.plate, ...(e?.vehicles ?? []).map((v) => v.plate)]
    .map((p) => p?.normalized)
    .filter((p): p is string => !!p);
  // The answer, with the vehicle list it was read with (stale once that reloads).
  const [doneFound, setDoneFound] = useState<{ for: Allocation[]; done: DoneChange[] } | null>(null);
  useEffect(() => {
    if (tab !== "vehicle" || !allocations) return;
    let current = true;
    tenantRequest<{ done_changes: DoneChange[] }>(tenantId, `/v1/requests/${detail.id}/vehicle-change`)
      .then((proposal) => current && setDoneFound({ for: allocations, done: proposal.done_changes }))
      .catch(() => current && setDoneFound({ for: allocations, done: [] }));
    return () => {
      current = false;
    };
  }, [tab, tenantId, allocations, detail.id]);
  // By normalised new plate; the latest change wins.
  const doneChanges: Record<string, DoneChange> =
    doneFound && doneFound.for === allocations
      ? Object.fromEntries(doneFound.done.map((d) => [normalizePlate(d.new_vehicle.plate), d]))
      : {};
  // Approved on this page just now: keep its summary and confirmation drafts on screen.
  const doneEarlier = Object.fromEntries(
    Object.entries(doneChanges).filter(([, d]) => !approvedBy.vehicle[d.allocation_id]),
  );
  const allDone = newPlateKeys.length > 0 && newPlateKeys.every((p) => doneEarlier[p]);

  // Adjust space: what the company holds per type and what its lease still allows, counted
  // by Parking as the lease-limit check counts them (holds for requests included).
  const [lease, setLease] = useState<Lease | null>(null);
  useEffect(() => {
    if (!detail.company_id) return;
    const id = detail.company_id;
    void Promise.all([
      tenantRequest<{ car: number; scooter: number }>(tenantId, `/v1/parking/companies/${id}/spaces-held`),
      tenantRequest<{ car_space_limit: number | null; scooter_space_limit: number | null }>(
        tenantId,
        `/v1/directory/companies/${id}`,
      ),
    ])
      .then(([held, company]) =>
        setLease({
          car: { held: held.car, limit: company.car_space_limit },
          scooter: { held: held.scooter, limit: company.scooter_space_limit },
        }),
      )
      .catch(() => setLease(null));
  }, [tenantId, detail.company_id]);

  // The vehicles the emails name (plates parked now, else owners' names), worked out again
  // when a customer reply comes in. Staff can still choose others, add or remove one.
  // A member (not an administrator) with one space means that space (DC-84).
  // DC-53 (Cancel and Adjust): plates the emails name that are in Directory but hold no
  // space. Such an email names a vehicle, so the sender's own space is not assumed.
  const unparked = tab !== "vehicle" && allocations ? namedWithoutSpace(owned, allocations, detail.messages) : [];
  const memberSender = detail.member_role === "member" && unparked.length === 0 ? detail.member_id : null;
  const found = allocations
    ? matchVehicles(allocations, detail.messages, e, tab === "vehicle", memberSender)
    : null;
  const foundIds = found?.rows.map((r) => r.allocation_id) ?? [];
  const picks: (string | null)[] = staffPicks ?? (foundIds.length > 0 ? foundIds : [null]);
  const pickedRows = picks.map((id) => allocations?.find((a) => a.allocation_id === id) ?? null);
  const setPick = (i: number, id: string) => setStaffPicks(picks.map((old, j) => (j === i ? id : old)));
  const several = picks.length > 1;

  // The new vehicle the emails describe for an Adjust space move: a plate that is not one
  // parked now, with its model. Fills in the panel when the holder has none of the new type.
  const parkedPlates = new Set((allocations ?? []).map((a) => normalizePlate(a.plate)));
  const suggestedVehicle =
    !several && e?.plate && !parkedPlates.has(e.plate.normalized)
      ? { plate: e.plate.text, brand_model: e.vehicle_model }
      : { plate: null, brand_model: null };

  // Change vehicle: the new vehicle for each one replaced. One vehicle: what the AI read for
  // the request; several: the entry of the same owner, else the one in the same place.
  const listed = e?.vehicles ?? [];
  const newFor = (row: Allocation | null, i: number): { plate: PlateValue | null; model: string | null } => {
    if (listed.length === 0) return { plate: e?.plate ?? null, model: e?.vehicle_model ?? null };
    const owner = row ? plainName(row.member_name) : "";
    const sameOwner = owner ? listed.filter((v) => v.vehicle_owner && plainName(v.vehicle_owner) === owner) : [];
    const v = sameOwner.length === 1 ? sameOwner[0] : listed.length === picks.length ? listed[i] : null;
    return { plate: v?.plate ?? null, model: v?.vehicle_model ?? null };
  };
  const changeStart = e?.start_date?.value ?? null;

  // #95: what code says about the change on the space staff picked (the request's proposal,
  // the same checks as Parking's): a refusal blocks Approve and comes with the reply to send.
  // One vehicle only; for several, Parking still refuses each one when it is saved.
  const single =
    tab === "vehicle" && detail.type === "change_vehicle" && listed.length <= 1 && pickedRows.length === 1
      ? pickedRows[0]
      : null;
  const checkKey = single ? `${single.allocation_id}:${reload}` : null;
  const [checked, setChecked] = useState<{
    key: string;
    blocked: string | null;
    refusal: CodeReply | null;
    question: CodeReply | null;
  } | null>(null);
  useEffect(() => {
    if (!checkKey || !single) return;
    let current = true;
    tenantRequest<{ steps: { code: string; message: string }[]; refusal: CodeReply | null; question: CodeReply | null }>(
      tenantId,
      `/v1/requests/${detail.id}/vehicle-change?allocation_id=${single.allocation_id}`,
    )
      .then((proposal) => {
        if (!current) return;
        const reasons = proposal.steps.filter((s) => BLOCKING_STEPS.has(s.code)).map((s) => s.message);
        setChecked({
          key: checkKey,
          blocked: reasons.length ? reasons.join(" ") : null,
          refusal: proposal.refusal,
          question: proposal.question,
        });
      })
      // The space is not the holder's this request is about: Parking would refuse it too.
      .catch(
        (error) =>
          current &&
          setChecked({
            key: checkKey,
            blocked: errorMessage(error, "Code could not check this change."),
            refusal: null,
            question: null,
          }),
      );
    return () => {
      current = false;
    };
  }, [checkKey, single, tenantId, detail.id]);
  const codeSays = checked && checked.key === checkKey ? checked : null;
  // The card Replace would take and how many are in stock, from Parking's preview (the same
  // the Review and approve dialog shows), so staff see the cards before approving.
  const [stock, setStock] = useState<{ suggested: string | null; inStock: number } | null>(null);
  const stockRow = tab === "vehicle" ? (pickedRows.find((r) => r)?.allocation_id ?? null) : null;
  useEffect(() => {
    if (!stockRow) return;
    let current = true;
    const query = new URLSearchParams({ effective_date: localToday(), card_action: "replace" });
    tenantRequest<{ in_stock: number; suggested_card: { code: string } | null }>(
      tenantId,
      `/v1/parking/allocations/${stockRow}/vehicle-change?${query}`,
    )
      .then((shown) => current && setStock({ suggested: shown.suggested_card?.code ?? null, inStock: shown.in_stock }))
      .catch(() => current && setStock(null));
    return () => {
      current = false;
    };
  }, [stockRow, tenantId, reload]);
  // Code refuses the change on this row (#95, #97): its reason is the answer, not what the
  // email lacks. A colleague's plate is parked on their own space, so it is not "missing".
  const refusedRow = (row: Allocation | null) =>
    !!row && !!single && row.allocation_id === single.allocation_id && !!codeSays?.refusal;

  // #84: a later date is booked; the daily pass applies it, and takes the card, on that date.
  const later = !!changeStart && changeStart > localToday();

  /** One vehicle change: what it lacks, why it waits, and how to save it. */
  const changePlan = (row: Allocation | null, plate: PlateValue | null, model: string | null): ApprovalPlan => ({
    missing: refusedRow(row)
      ? []
      : [
          !row && "the vehicle to replace",
          // A plate parked now is a vehicle being replaced, never the new one.
          (!plate || parkedPlates.has(plate.normalized)) && "the new plate",
          !changeStart && "the effective date",
        ].filter((m): m is string => !!m),
    blocked:
      row && single && row.allocation_id === single.allocation_id && codeSays?.blocked
        ? codeSays.blocked
        : refusedRow(row)
          ? "Code refuses this change: send the reply below instead of approving."
          : row && cards[row.allocation_id] === "replace" && stock?.inStock === 0 && !later
            ? "No card in stock: keep the card, or add cards to stock first."
            : row && single && row.allocation_id === single.allocation_id && !codeSays
              ? CHECKING
              : null,
    run: async (confirm) => {
      if (!row || !plate || !changeStart) throw new Error("Not ready.");
      // The new plate may already be in Directory for the owner; else it is added (once).
      let vehicleId = addedVehicles.current.get(plate.normalized);
      if (!vehicleId) {
        const owned = await tenantRequest<VehicleListItem[]>(
          tenantId,
          `/v1/directory/vehicles?member_id=${row.member_id}`,
        );
        vehicleId = owned.find((v) => v.plate === plate.normalized)?.id;
        if (!vehicleId) {
          const added = await tenantRequest<{ id: string }>(tenantId, "/v1/directory/vehicles", "POST", {
            member_id: row.member_id,
            plate: plate.text,
            vehicle_type: row.vehicle_type,
            brand_model: model,
            // An unusual plate format is confirmed with the same "Approve anyway".
            plate_confirmed: confirm,
          });
          vehicleId = added.id;
        }
        addedVehicles.current.set(plate.normalized, vehicleId);
      }
      const done = await tenantRequest<{
        allocation: ParkedVehicle;
        new_vehicle: { plate: string };
        drafts: ApprovalResult["drafts"];
        booked?: boolean;
      }>(tenantId, `/v1/parking/allocations/${row.allocation_id}/vehicle-change`, "POST", {
        new_vehicle_id: vehicleId,
        effective_date: changeStart,
        card_action: cards[row.allocation_id] ?? "keep",
        // Replace: the backend takes the lowest-numbered card in stock.
        new_card_id: null,
        confirm_past_date: confirm,
        confirm_unverified_plate: confirm,
        source_request_id: detail.id,
      });
      return {
        // #84: a later date is booked; the daily pass applies it on that date.
        text: done.booked
          ? `Booked: from ${formatDate(changeStart)}, space ${done.allocation.space_number} (${done.allocation.zone_name}) will have ${formatPlate(done.new_vehicle.plate)} instead of ${formatPlate(row.plate)}.`
          : `Space ${done.allocation.space_number} (${done.allocation.zone_name}) now has ${formatPlate(done.new_vehicle.plate)} instead of ${formatPlate(row.plate)}.`,
        drafts: done.drafts,
      };
    },
  });

  /** #94, #96: send the change's confirmation in the request's thread; closes the request. */
  const sendConfirmation = async (drafts: ConfirmationDraft[][], language: ReplyLanguage, body: string) => {
    try {
      const next = await tenantRequest<RequestDetail>(tenantId, `/v1/requests/${detail.id}/reply`, "POST", {
        body,
        outcome: "sent",
        idempotency_key: confirmKey,
        draft_id: null,
      });
      setConfirmKey(`change-confirm-${crypto.randomUUID()}`);
      setConfirmation({ tab, drafts, language, body, sent: true, error: null });
      message.success("The confirmation was sent to the customer.");
      props.onChanged(next);
    } catch (error) {
      setConfirmation({
        tab,
        drafts,
        language,
        body,
        sent: false,
        error: errorMessage(error, "The reply was not sent."),
      });
    }
  };

  /** The page's single Approve: saves every vehicle not saved yet, one after another. */
  const approveAll = async (items: SummaryItem[]) => {
    const todo = items.filter((item) => !approvedBy[tab][item.key]);
    const ok = await modal.confirm({
      title: todo.length === 1 ? "Approve this change?" : `Approve these ${todo.length} changes?`,
      content: (
        <>
          <ul style={{ paddingLeft: 18, margin: 0 }}>
            {todo.map((item) => (
              <li key={item.key}>{item.label}</li>
            ))}
          </ul>
          <p style={{ margin: "8px 0 0" }}>
            Then the confirmation, written by code in the customer&apos;s language, goes to the customer in this
            request&apos;s email thread. A sent email cannot be taken back.
          </p>
        </>
      ),
      okText: "Approve and send reply",
      cancelText: "Go back",
    });
    if (!ok) return;
    setBusy(true);
    const saved: Approved = {};
    try {
      for (const item of todo) {
        let result: ApprovalResult;
        try {
          result = await item.plan.run(false);
        } catch (error) {
          if (!(error instanceof ApiError && error.code === "confirmation_required")) throw error;
          const go = await modal.confirm({
            title: `Check before approving · ${item.label}`,
            content: error.detail,
            okText: "Approve anyway",
            cancelText: "Stop here",
          });
          if (!go) break;
          result = await item.plan.run(true);
        }
        saved[item.key] = { ...result, label: item.label };
      }
    } catch (error) {
      message.error(errorMessage(error, "Could not approve. The vehicles approved so far are saved."));
    } finally {
      setBusy(false);
      if (Object.keys(saved).length > 0) {
        setApprovedBy((old) => ({ ...old, [tab]: { ...old[tab], ...saved } }));
        setReload((n) => n + 1);
        message.success(Object.keys(saved).length === 1 ? "Approved." : `${Object.keys(saved).length} changes approved.`);
      }
    }
    // Every vehicle approved: one email with each one's confirmation, in the chosen language.
    if (todo.length > 0 && todo.every((item) => saved[item.key])) {
      const all = { ...approvedBy[tab], ...saved };
      const drafts = items.map((item) => all[item.key]?.drafts ?? []);
      const body = confirmationBody(drafts, replyLanguage, detail.greeting_name);
      if (body) {
        setBusy(true);
        await sendConfirmation(drafts, replyLanguage, body);
        setBusy(false);
      }
    }
  };

  const languagePicker = (value: ReplyLanguage, onChange: (language: ReplyLanguage) => void) => (
    <Radio.Group
      aria-label="Reply language"
      optionType="button"
      size="small"
      value={value}
      onChange={(ev) => onChange(ev.target.value as ReplyLanguage)}
      options={[
        { value: "vi", label: "Vietnamese" },
        { value: "en", label: "English" },
      ]}
    />
  );

  /** At the end of the page: each vehicle ready or what it lacks, then the one Approve. */
  const summary = (items: SummaryItem[], button: string) => {
    if (items.length === 0) return null;
    const done = approvedBy[tab];
    const todo = items.filter((item) => !done[item.key]);
    const ready = todo.length > 0 && todo.every((item) => item.plan.missing.length === 0 && !item.plan.blocked);
    // Cancel and Adjust space: the confirmation is shown before approving, as it will be
    // sent, with its language chosen in the box. Vehicles approved already give their saved
    // confirmation.
    const previewDrafts = tab !== "vehicle" ? items.map((item) => done[item.key]?.drafts ?? item.plan.drafts) : null;
    const showPreview = !!previewDrafts && todo.length > 0 && confirmation?.tab !== tab;
    return (
      <section className="sr-summary" aria-label="Summary">
        <h3 className="sr-vehicle-h">Summary</h3>
        <ul className="sr-summary-list">
          {items.map((item) => {
            const saved = done[item.key];
            const { missing, blocked, guide } = item.plan;
            const stopped = !saved && (missing.length > 0 || (!!blocked && blocked !== CHECKING));
            return (
              <li key={item.key}>
                <b>{item.label}</b>
                {" · "}
                {saved ? (
                  <span className="sr-ready">Approved. {saved.text}</span>
                ) : missing.length > 0 ? (
                  <span className="sr-missing-text">{missingText(missing)}</span>
                ) : blocked === CHECKING ? (
                  <span className="sr-note">Checking…</span>
                ) : blocked ? (
                  <span className="sr-missing-text">{blocked}</span>
                ) : (
                  <span className="sr-ready">Every required detail is there.</span>
                )}
                {stopped && guide && <HowToFix guideId={guide} />}
              </li>
            );
          })}
        </ul>
        {showPreview && (
          <section className="sr-reply-preview sr-mt" aria-label="Confirmation preview">
            <div className="sr-reply-preview-head">
              <h3 className="sr-vehicle-h">Confirmation to the customer</h3>
              {languagePicker(replyLanguage, setReplyLanguage)}
            </div>
            {previewDrafts.every((d) => d?.length) ? (
              <div className="sr-reply-preview-body">
                {confirmationBody(previewDrafts as ConfirmationDraft[][], replyLanguage, detail.greeting_name)}
              </div>
            ) : (
              <p className="sr-note">
                {tab === "cancel"
                  ? "The confirmation shows here once every vehicle has its last day of use."
                  : "The confirmation shows here once every vehicle has its new space."}
              </p>
            )}
            <p className="sr-note">Written by code. Approving sends it in this language, as shown.</p>
          </section>
        )}
        {todo.length > 0 && (
          <div className="card-actions sr-mt">
            {!showPreview && (
              <>
                <span className="sr-note">Reply in</span>
                {languagePicker(replyLanguage, setReplyLanguage)}
              </>
            )}
            <Button type="primary" loading={busy} disabled={!ready} onClick={() => void approveAll(items)}>
              {button}
              {todo.length > 1 ? ` (${todo.length} vehicles)` : ""}
            </Button>
          </div>
        )}
        {confirmation?.tab === tab ? (
          confirmation.sent ? (
            <Alert
              className="sr-mt"
              type="success"
              showIcon
              title="The confirmation was sent to the customer. It is in the conversation."
            />
          ) : (
            <div className="sr-mt">
              <Alert type="error" showIcon title="The changes are saved, but the reply was not sent." description={confirmation.error} />
              <div className="sr-mt">
                {languagePicker(confirmation.language, (language) =>
                  // Switching the language writes the confirmation again in it.
                  setConfirmation({ ...confirmation, language, body: confirmationBody(confirmation.drafts, language, detail.greeting_name) }),
                )}
              </div>
              <Input.TextArea
                className="sr-mt"
                aria-label="Confirmation"
                autoSize={{ minRows: 6 }}
                value={confirmation.body}
                onChange={(ev) => setConfirmation({ ...confirmation, body: ev.target.value })}
              />
              <div className="card-actions sr-mt">
                <Button
                  type="primary"
                  loading={resending}
                  disabled={!confirmation.body.trim()}
                  onClick={() => {
                    setResending(true);
                    void sendConfirmation(confirmation.drafts, confirmation.language, confirmation.body).finally(() =>
                      setResending(false),
                    );
                  }}
                >
                  Send reply
                </Button>
              </div>
            </div>
          )
        ) : showPreview ? null : (
          items
            .filter((item) => done[item.key]?.drafts.length)
            .map((item) => (
              <div key={item.key} className="sr-mt">
                <p className="sr-note">
                  Confirmation for {item.label}: it is sent once every vehicle is approved.
                </p>
                <DraftTabs drafts={done[item.key].drafts} language={detail.language} greeting={detail.greeting_name} />
              </div>
            ))
        )}
      </section>
    );
  };

  /** A vehicle's line in the summary: "Vehicle 2 · 59E4-567.89". */
  const itemLabel = (row: Allocation | null, i: number) =>
    `${several ? `Vehicle ${i + 1}` : "Vehicle"}${row ? ` · ${formatPlate(row.plate)}` : ""}`;
  /** Adjust and Cancel: a vehicle's plan, as its panel reports it. */
  const panelItem = (row: Allocation | null, i: number, missing: string): SummaryItem => ({
    key: row?.allocation_id ?? `none-${i}`,
    label: itemLabel(row, i),
    plan: !row
      ? {
          missing: [missing],
          blocked: null,
          guide: NO_VEHICLE_GUIDE[tab],
          run: () => Promise.reject(new Error("No vehicle chosen.")),
        }
      : (plans[row.allocation_id] ?? { missing: [], blocked: CHECKING, run: () => Promise.reject(new Error("Not ready.")) }),
  });

  const vehicleLabel = (a: Allocation) =>
    `${VEHICLE[a.vehicle_type]} · ${formatPlate(a.plate)}${a.brand_model ? ` · ${a.brand_model}` : ""}` +
    ` · ${a.member_name} · space ${a.space_number} (${a.zone_name})` +
    (a.end_date ? ` · ends ${formatDate(a.end_date)}` : "");

  // Which vehicles the change is about: found by code, or asked of the customer.
  const n = found?.rows.length ?? 0;
  const unparkedText = unparked.map((v) => `${formatPlate(v.plate)} (${v.member_name})`).join(", ");
  const vehicleFound =
    allocations && allocations.length > 0 ? (
      found && n > 0 ? (
        <p className="sr-note sr-mb">
          {found.by === "plate"
            ? n === 1
              ? `Found from the plate ${formatPlate(found.rows[0].plate)} in the email.`
              : `Found ${n} vehicles from the plates in the email: ${found.rows.map((r) => formatPlate(r.plate)).join(", ")}.`
            : found.by === "space"
              ? `Found from the space number${n === 1 ? "" : "s"} (${found.rows.map((r) => r.space_number).join(", ")}) in the email.`
              : found.by === "owner"
              ? `Found from the owner's name${n === 1 ? "" : "s"} (${found.rows.map((r) => r.member_name).join(", ")}) in the email.`
              : found.by === "sender"
                ? `The email names no vehicle; ${found.rows[0].member_name ?? "the sender"} has one space, so it is that one.`
                : `${detail.company_name} has one vehicle with a space.`}
        </p>
      ) : unparked.length > 0 ? (
        <Alert
          className="sr-mb"
          type="warning"
          showIcon
          title={`The email names ${unparkedText}, which holds no space`}
          description={
            <>
              {`${unparked.length === 1 ? "This vehicle is" : "These vehicles are"} in Directory but ${unparked.length === 1 ? "has" : "have"} no current allocation, so there is nothing to ${tab === "cancel" ? "cancel" : "adjust"} for ${unparked.length === 1 ? "it" : "them"}. The reply tells the customer and asks for the plate that holds the space. Choose the vehicle if you already know it.`}{" "}
              <HowToFix guideId="warn:no_space_held" />
            </>
          }
        />
      ) : (
        <Alert
          className="sr-mb"
          type="warning"
          showIcon
          title="The email does not say which vehicle"
          description={
            <>
              It names neither the plate parked now nor the vehicle owner, so the reply asks the customer. Choose the vehicle if you already know it.{" "}
              <HowToFix guideId={NO_VEHICLE_GUIDE[tab]} />
            </>
          }
        />
      )
    ) : null;

  // What code found, above the vehicles; or why there is nothing to choose from.
  const vehicleIntro = !detail.company_id ? (
    <p className="sr-missing-text">The sender is not matched to a company, so their allocations are unknown.</p>
  ) : allocations === null ? (
    <Spin size="small" />
  ) : allocations.length === 0 ? (
    <p className="sr-note">{detail.company_name} has no current allocation.</p>
  ) : (
    <div className="sr-mt">{vehicleFound}</div>
  );

  /** One vehicle: its dropdown, then what happens to it. A heading when there are several. */
  const vehicleBlock = (row: Allocation | null, i: number, label: string, body: ReactNode) => (
    <div key={row?.allocation_id ?? `none-${i}`} className={several ? "sr-vehicle-block" : undefined}>
      {several && (
        <div className="sr-vehicle-head">
          <h3 className="sr-vehicle-h">Vehicle {i + 1}</h3>
          <Button size="small" onClick={() => setStaffPicks(picks.filter((_, j) => j !== i))}>
            Remove
          </Button>
        </div>
      )}
      <label className="filter-field sr-mb">
        <span className="sr-note">{label}</span>
        <Select
          aria-label={several ? `${label} ${i + 1}` : label}
          style={{ width: "100%" }}
          placeholder="Choose the vehicle"
          value={row?.allocation_id}
          onChange={(value: string) => setPick(i, value)}
          options={(allocations ?? [])
            .filter((a) => a.allocation_id === row?.allocation_id || !picks.includes(a.allocation_id))
            .map((a) => ({ value: a.allocation_id, label: vehicleLabel(a) }))}
        />
      </label>
      {body}
    </div>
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
            // Change vehicle (US-10), Adjust space (US-11) and Cancel space (US-12) are
            // approved in their own panels; the reply is sent here.
            null
          }
          blockedNote={<>Approve at the end of the page on the left.</>}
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

      <AiReadPanel detail={detail} />

      {tab === "vehicle" && (
        <Section label="Change vehicle" title="Change the vehicle on an allocation">
          <p className="sr-note">The space, card and fee stay the same. Only the plate changes; it is still one allocation.</p>
          {Object.values(doneEarlier).map((d) => (
            <Alert key={d.allocation_id + d.changed_at} className="sr-mb" type="success" showIcon title={doneText(d)} />
          ))}
          {!allDone && vehicleIntro}
          {!allDone &&
            allocations &&
            allocations.length > 0 &&
            pickedRows.map((row, i) => {
              const { plate, model } = newFor(row, i);
              if (plate && doneEarlier[plate.normalized]) return null;
              // Refused: the plate is someone else's, parked on their own space, so show it.
              const plateIsParked = !!plate && parkedPlates.has(plate.normalized) && !refusedRow(row);
              return vehicleBlock(
                row,
                i,
                "Vehicle to replace",
                <dl className="sr-facts">
                  <dt>New plate</dt>
                  <dd>
                    {plate && !plateIsParked ? (
                      formatPlate(plate.normalized)
                    ) : (
                      <span className="sr-missing-text">
                        Missing{plateIsParked ? ` (${formatPlate(plate.normalized)} is a vehicle parked now)` : ""}
                      </span>
                    )}
                  </dd>
                  <dt>New brand and model</dt>
                  {/* Optional (DC-41): the customer is not asked for it. */}
                  <dd>{model ?? <span className="sr-note">Not given</span>}</dd>
                  <dt>Effective from</dt>
                  <dd>{changeStart ? formatDate(changeStart) : <span className="sr-missing-text">Missing</span>}</dd>
                  {row && (
                    <>
                      <dt>Parking card</dt>
                      <dd>
                        <Radio.Group
                          value={cards[row.allocation_id] ?? "keep"}
                          onChange={(ev) => setCards({ ...cards, [row.allocation_id]: ev.target.value })}
                        >
                          <Radio value="keep">
                            Keep{row.card_code ? ` card ${row.card_code}` : " the card"}
                            <span className="sr-note">
                              {row.card_code ? " · moves to the new plate" : " · no card to move"}
                            </span>
                          </Radio>
                          <Radio value="replace" disabled={stock?.inStock === 0 && !later}>
                            Replace with a card from stock
                            <span className="sr-note">
                              {" · "}
                              {later && changeStart
                                ? `${row.card_code ? `card ${row.card_code} is locked and ` : ""}a new card comes from stock on ${formatDate(changeStart)}`
                                : `${row.card_code ? `card ${row.card_code} is locked, ` : ""}${
                                    !stock
                                      ? "checking stock…"
                                      : stock.inStock === 0
                                        ? "no card in stock"
                                        : `new card ${stock.suggested} (${stock.inStock} in stock)`
                                  }`}
                            </span>
                          </Radio>
                        </Radio.Group>
                      </dd>
                    </>
                  )}
                </dl>,
              );
            })}
          <p className="sr-note sr-mt">A change of vehicle type (scooter to car) goes through Adjust space, because the space and fee change.</p>
          {!allDone &&
            allocations &&
            allocations.length > 0 &&
            summary(
              pickedRows.flatMap((row, i) => {
                const { plate, model } = newFor(row, i);
                if (plate && doneEarlier[plate.normalized]) return [];
                return [{ key: row?.allocation_id ?? `none-${i}`, label: itemLabel(row, i), plan: changePlan(row, plate, model) }];
              }),
              "Approve and send reply",
            )}
          {/* Once the request is closed (the refusal went out, or staff closed it another way),
              there is nothing left to refuse: hide the panel so the reply cannot go twice. */}
          {codeSays?.refusal && detail.status_group === "closed" && <CodeReplyNote kind="refuse" detail={detail} />}
          {codeSays?.refusal && detail.status_group !== "closed" && (
            <CodeReplyPanel
              key={checkKey}
              kind="refuse"
              tenantId={tenantId}
              detail={detail}
              reply={codeSays.refusal}
              onChanged={props.onChanged}
            />
          )}
          {/* #97: the plate given is the one on the space now: ask for the new vehicle, once.
              After sending, the request waits for the customer (or is closed): a note instead. */}
          {codeSays?.question && detail.status_group !== "needs_staff" && <CodeReplyNote kind="ask" detail={detail} />}
          {codeSays?.question && detail.status_group === "needs_staff" && (
            <CodeReplyPanel
              key={checkKey}
              kind="ask"
              tenantId={tenantId}
              detail={detail}
              reply={codeSays.question}
              onChanged={props.onChanged}
            />
          )}
        </Section>
      )}

      {tab === "adjust" && (
        <Section label="Adjust space" title="Adjust spaces">
          <p className="sr-note">Add a space, or move to another one. A move ends the old allocation and starts a new one.</p>
          <dl className="sr-facts">
            <dt>Holds now</dt>
            <dd>
              {!detail.company_id
                ? "Unknown: the sender is not matched to a company"
                : lease === null
                  ? "…"
                  : `${spaces(lease.car.held, "car")} · ${spaces(lease.scooter.held, "scooter")}`}
            </dd>
            <dt>Left on lease</dt>
            <dd>
              {lease === null
                ? "…"
                : (["car", "scooter"] as const).map((type, i) => {
                    const { held, limit } = lease[type];
                    const asked = e?.vehicle_type === type;
                    const text =
                      limit === null
                        ? `${VEHICLE[type]}: no limit set`
                        : `${spaces(Math.max(limit - held, 0), type)} (total ${limit} space${limit === 1 ? "" : "s"})`;
                    return (
                      <span key={type}>
                        {i > 0 && " · "}
                        <span className={asked && limit !== null && held >= limit ? "sr-missing-text" : undefined}>
                          {text}
                        </span>
                      </span>
                    );
                  })}
            </dd>
            <dt>Asked</dt>
            <dd>
              {e?.vehicle_type ? VEHICLE[e.vehicle_type] : "Vehicle type missing"}
              {e?.start_date?.value ? ` from ${formatDate(e.start_date.value)}` : ""}
            </dd>
          </dl>
          {vehicleIntro}
          {allocations && allocations.length > 0 &&
            pickedRows.map((row, i) =>
              vehicleBlock(
                row,
                i,
                "Vehicle to adjust",
                row ? (
                  <SpaceSwapPanel
                    key={row.allocation_id}
                    initialAllocationId={row.allocation_id}
                    tenantId={tenantId}
                    requestId={detail.id}
                    allocations={[row]}
                    askedType={e?.vehicle_type ?? null}
                    askedDate={e?.start_date?.value ?? null}
                    suggestedVehicle={suggestedVehicle}
                    refresh={reload}
                    onPlan={reportPlan}
                  />
                ) : null,
              ),
            )}
          {allocations &&
            allocations.length > 0 &&
            summary(
              pickedRows.map((row, i) => panelItem(row, i, "the vehicle to adjust")),
              "Approve and send reply",
            )}
        </Section>
      )}

      {tab === "cancel" && (
        <Section label="Cancel space" title="Cancel a space">
          <p className="sr-note">The allocation gets a last day of use; the space is free after it.</p>
          {vehicleIntro}
          {detail.company_id &&
            allocations &&
            allocations.length > 0 &&
            pickedRows.map((row, i) =>
              vehicleBlock(
                row,
                i,
                "Vehicle whose space ends",
                row ? (
                  <CancelSpacePanel
                    key={row.allocation_id}
                    initialAllocationId={row.allocation_id}
                    tenantId={tenantId}
                    companyId={detail.company_id!}
                    allocations={[row]}
                    askedEnd={e?.end_date?.value ?? null}
                    onPlan={reportPlan}
                  />
                ) : null,
              ),
            )}
          {detail.company_id &&
            allocations &&
            allocations.length > 0 &&
            summary(
              pickedRows.map((row, i) => panelItem(row, i, "the vehicle whose space ends")),
              "Approve and send reply",
            )}
        </Section>
      )}
    </Frame>
  );
}

/**
 * A reply written by code from the proposal, with its reason (#95 a refusal, #97 a question:
 * the plate given is the one on the space now), in both languages.
 */
type CodeReply = { reason: string; drafts: ConfirmationDraft[] };

/** Proposal steps that mean the change cannot be approved as it is. */
const BLOCKING_STEPS = new Set([
  "blocked",
  "not_authorised",
  "owner_unknown",
  "no_allocation",
  "unknown_sender",
]);

const LANGUAGES: Record<string, string> = { vi: "Tiếng Việt", en: "English" };

/** What each kind of code reply says and does. */
const CODE_REPLY = {
  refuse: {
    title: "Refuse",
    note: "This change cannot be approved (see above). Send the customer this reply, written by code from the reason; it never names another person or company.",
    confirmTitle: "Send this refusal to",
    confirmText:
      "It goes out in the request's email thread and closes the request as Sent. Nothing changes in Parking. A sent email cannot be taken back.",
    button: "Refuse and send reply",
    outcome: "sent",
    sent: "Refusal sent: the request is closed as Sent.",
    danger: true,
  },
  ask: {
    title: "Ask the customer",
    note: "The plate in the email is the vehicle on this space now, so there is nothing to change yet. Send this reply, written by code, to ask for the new vehicle; the request then waits for the customer, and their answer is read automatically.",
    confirmTitle: "Send this question to",
    confirmText:
      "It goes out in the request's email thread, and the request waits for the customer's reply. Nothing changes in Parking. A sent email cannot be taken back.",
    button: "Ask and send reply",
    outcome: "waiting_for_reply",
    sent: "Question sent: waiting for the customer's reply.",
    danger: false,
  },
} as const;

type CodeReplyKind = keyof typeof CODE_REPLY;

/**
 * In place of a code reply's box once it went out (or staff moved the request on another
 * way): the status, when, and the last reply staff sent, so nobody sends it again.
 */
function CodeReplyNote({
  kind,
  detail,
}: {
  kind: CodeReplyKind;
  detail: RequestDetail;
}) {
  const reply = [...detail.messages]
    .reverse()
    .find((m) => m.direction === "out" && m.sent_by !== "system");
  const status = STATUS_NAMES[detail.status] ?? detail.status;
  const closed = detail.status_group === "closed";
  const when =
    closed && detail.closed_at ? `, ${formatDateTime(detail.closed_at)}` : "";
  const what =
    kind === "refuse"
      ? "The change was not approved and nothing changed in Parking."
      : "Nothing changed in Parking. The customer was asked for the new vehicle; their answer is read automatically.";
  return (
    <Alert
      className="sr-mt"
      type="info"
      showIcon
      title={`${closed ? "Closed" : "Waiting for the customer"}: ${status}${when}`}
      description={
        reply
          ? `${what} The reply to ${detail.sender_external_id} went out ${formatDateTime(reply.received_at)}${reply.sent_by ? ` (sent by ${reply.sent_by})` : ""}; it is in the conversation.`
          : what
      }
    />
  );
}

/**
 * Send code's reply in one step (#95 refuse, #97 ask for the new vehicle). The reply is
 * code's (`vehicle_refusal.py`), in the customer's language first; staff may edit it. It goes
 * out through the usual staff send (one email per key): a refusal closes the request as Sent,
 * a question waits for the customer. Nothing changes in Parking.
 */
function CodeReplyPanel({
  kind,
  tenantId,
  detail,
  reply,
  onChanged,
}: {
  kind: CodeReplyKind;
  tenantId: string;
  detail: RequestDetail;
  reply: CodeReply;
  onChanged: (next: RequestDetail) => void;
}) {
  const { message, modal } = App.useApp();
  const say = CODE_REPLY[kind];
  const drafts = [
    ...reply.drafts.filter((d) => d.language === detail.language),
    ...reply.drafts.filter((d) => d.language !== detail.language),
  ];
  const [language, setLanguage] = useState(drafts[0]?.language ?? "vi");
  const [texts, setTexts] = useState<Record<string, string>>(() =>
    Object.fromEntries(reply.drafts.map((d) => [d.language, d.body])),
  );
  // One key for the life of the panel: a second send (double click, retry after a timeout)
  // reuses it, so the server sends the reply once.
  const [key] = useState(() => `${kind}-${crypto.randomUUID()}`);
  const [sending, setSending] = useState(false);
  const [sent, setSent] = useState(false);
  const text = texts[language] ?? "";

  const send = () =>
    modal.confirm({
      title: `${say.confirmTitle} ${detail.sender_external_id}?`,
      content: say.confirmText,
      okText: say.button,
      onOk: () => {
        setSending(true);
        return tenantRequest<RequestDetail>(
          tenantId,
          `/v1/requests/${detail.id}/reply`,
          "POST",
          {
            body: text,
            outcome: say.outcome,
            idempotency_key: key,
            draft_id: null,
          },
        )
          .then((next) => {
            setSent(true);
            message.success(say.sent);
            onChanged(next);
          })
          .catch((error) =>
            message.error(errorMessage(error, "The reply was not sent.")),
          )
          .finally(() => setSending(false));
      },
    });

  return (
    <section className="sr-summary sr-mt" aria-label={say.title}>
      <h3 className="sr-vehicle-h">{say.title}</h3>
      <p className="sr-note">{say.note}</p>
      {drafts.length > 1 && (
        <Radio.Group
          value={language}
          onChange={(ev) => setLanguage(ev.target.value)}
          options={drafts.map((d, i) => ({
            value: d.language,
            label: `${LANGUAGES[d.language] ?? d.language}${i === 0 ? " (customer's language)" : ""}`,
          }))}
        />
      )}
      <Input.TextArea
        className="sr-mt"
        aria-label={`${say.title}: reply`}
        autoSize={{ minRows: 6 }}
        value={text}
        onChange={(ev) =>
          setTexts((old) => ({ ...old, [language]: ev.target.value }))
        }
      />
      <div className="card-actions sr-mt">
        <Button
          danger={say.danger}
          type={say.danger ? "default" : "primary"}
          loading={sending}
          disabled={sent || !text.trim()}
          onClick={send}
        >
          {say.button}
        </Button>
      </div>
    </section>
  );
}
