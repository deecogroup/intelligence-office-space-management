"use client";

import { Alert, App, Button, Checkbox, Input, Select, Spin } from "antd";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import { tenantRequest } from "@/features/dev-tenant";
import { ApiError, errorMessage } from "@/lib/api";
import { formatPlate, normalizePlate } from "@/lib/plate";
import { zoneFreeLabel } from "@/features/parking/types";
import {
  FIRST_MONTH,
  CheckMark,
  NewVehicleBox,
  OwnerLine,
  ownerWarning,
  RegisteredBox,
  VEHICLE_NAMES,
  newKey,
} from "./approve-shared";
import { guideForCheck } from "@/features/help/guides";
import { HowToFix } from "@/features/help/help-panel";
import { StatusChip } from "./chips";
import {
  type ApprovalAll,
  type ApprovalAllResult,
  type ApprovalCheck,
  type ApprovalLine,
  formatAge,
  formatDate,
} from "./types";

/**
 * Approve every vehicle of a request at once (DC-41). One start date; a vehicle, zone and
 * card per vehicle (code takes the zone's first free space, leaving out the spaces other
 * lines take, DC-98); one confirmation listing them all, so the customer gets one email.
 * Code proposes each line like the one-vehicle screen; staff may change any of them.
 * A vehicle the email gave no plate for (the customer named more than they described)
 * can be taken off: it gets no space or card and is left out of the reply.
 * A vehicle with no space it could take now (no type yet, or every free space is on another
 * line) can be left for later: the others are approved, the reply says it is not confirmed
 * yet, and the request stays open. Each vehicle waits on its own waitlist entry (DC-81):
 * a vehicle on a space held from the waitlist is approved here, the others keep their places.
 */

type LineChoice = {
  vehicle_id?: string;
  new_vehicle_type?: "car" | "scooter";
  /** DC-98: the zone to take the space in; none for any zone. */
  zone_id?: string;
  card_code?: string;
};

/** The zone picker's first choice: code takes the first free space in any zone. */
const ANY_ZONE = "__any__";

const CLOSED = [
  "sent",
  "handled_manually",
  "closed_no_reply",
  "forwarded",
  "closed",
];

export function ApproveAll({
  tenantId,
  requestId,
}: {
  tenantId: string;
  requestId: string;
}) {
  const { message, modal } = App.useApp();
  const router = useRouter();
  const [startDate, setStartDate] = useState<string | undefined>();
  const [choices, setChoices] = useState<Record<number, LineChoice>>({});
  const [cardText, setCardText] = useState<Record<number, string>>({});
  const [models, setModels] = useState<Record<number, string>>({});
  const [removed, setRemoved] = useState<number[]>([]);
  const [later, setLater] = useState<number[]>([]);
  const [proposal, setProposal] = useState<ApprovalAll | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [edit, setEdit] = useState<{ text: string; from: string } | null>(null);
  const [source, setSource] = useState<"confirmation" | "draft" | null>(null);
  const [confirmSoon, setConfirmSoon] = useState(false);
  const [busy, setBusy] = useState(false);
  const [sendError, setSendError] = useState<string | null>(null);
  const key = useRef(newKey());
  const backHref = `/requests?request=${requestId}`;

  const latestCall = useRef(0);
  const load = useCallback(() => {
    const call = ++latestCall.current;
    const body = {
      start_date: startDate ?? null,
      lines: Object.entries(choices).map(([index, c]) => ({
        index: Number(index),
        vehicle_id: c.vehicle_id ?? null,
        new_vehicle_type: c.new_vehicle_type ?? null,
        zone_id: c.zone_id ?? null,
        card_code: c.card_code ?? null,
      })),
      removed,
      later,
    };
    return tenantRequest<ApprovalAll>(
      tenantId,
      `/v1/requests/${requestId}/approval-all`,
      "POST",
      body,
    )
      .then((next) => {
        if (call !== latestCall.current) return;
        setProposal(next);
        setLoadError(null);
        // A vehicle left for later that has a space now is put back by the server.
        const kept = next.later.map((v) => v.index);
        setLater((current) =>
          current.length === kept.length ? current : kept,
        );
      })
      .catch((error) => {
        if (call === latestCall.current)
          setLoadError(errorMessage(error, "Could not load the approval."));
      });
  }, [tenantId, requestId, startDate, choices, removed, later]);

  useEffect(() => {
    void load();
  }, [load]);

  // Typed card codes wait until typing pauses, so each key press is not a call.
  useEffect(() => {
    const timer = setTimeout(() => {
      setChoices((current) => {
        let changed = false;
        const next = { ...current };
        for (const [index, value] of Object.entries(cardText)) {
          const code = value.trim() || undefined;
          const i = Number(index);
          if (next[i]?.card_code !== code) {
            next[i] = { ...next[i], card_code: code };
            changed = true;
          }
        }
        return changed ? next : current;
      });
    }, 400);
    return () => clearTimeout(timer);
  }, [cardText]);

  const confirmationBody = proposal?.reply?.body ?? "";
  const draftBody = proposal?.ai_draft?.body ?? "";
  const using =
    source ?? (confirmationBody || !draftBody ? "confirmation" : "draft");
  const replyBody = using === "draft" ? draftBody : confirmationBody;
  const text = edit?.text ?? replyBody;

  if (loadError && !proposal) {
    return (
      <main className="ap-page">
        <Alert type="error" showIcon title={loadError} />
        <p className="sr-mt">
          <Link href={backHref}>Back to the request</Link>
        </p>
      </main>
    );
  }
  if (!proposal) return <Spin />;

  const p = proposal;
  const closed = CLOSED.includes(p.status);
  const open = p.lines.filter((l) => l.already_approved === null);
  const allApproved = open.length === 0;
  const lineChecks = open.flatMap((l) => l.proposal.checks);
  const blocks = [...p.checks, ...lineChecks].filter(
    (c) => c.level === "block",
  );
  const needsConfirm = [...p.checks, ...lineChecks].some(
    (c) => c.level === "confirm",
  );
  const replyChanged =
    using === "confirmation" &&
    edit !== null &&
    replyBody !== "" &&
    edit.from !== replyBody;
  const blockedReason = allApproved
    ? null
    : blocks.length > 0
      ? `Approve is off: ${blocks[0].text}`
      : !text.trim()
        ? "Approve is off: the reply is empty."
        : needsConfirm && !confirmSoon
          ? "Approve is off until you confirm the short-notice start date."
          : null;

  const setLine = (index: number, patch: LineChoice) =>
    setChoices((c) => ({ ...c, [index]: { ...c[index], ...patch } }));

  const asked = p.lines.length + p.removed.length + p.later.length;
  const vehicles = `${p.lines.length} vehicle${p.lines.length === 1 ? "" : "s"}`;
  // Take a line off this approval: its picks are dropped, and it goes on `list`.
  const takeOff =
    (list: (update: (r: number[]) => number[]) => void) => (index: number) => {
      const drop = <T,>(r: Record<number, T>) => {
        const next = { ...r };
        delete next[index];
        return next;
      };
      setChoices(drop);
      setCardText(drop);
      setModels(drop);
      list((r) => [...r, index]);
    };
  const removeLine = takeOff(setRemoved);
  const leaveLine = takeOff(setLater);
  const waitingNote =
    p.later.length === 0
      ? ""
      : ` ${p.later.length === 1 ? "Vehicle" : "Vehicles"} ${p.later.map((v) => v.index + 1).join(", ")} ${p.later.length === 1 ? "is" : "are"} left for later: the reply says ${p.later.length === 1 ? "it is" : "they are"} not confirmed yet, and the request stays open.`;

  // What each line holds, so the other lines cannot pick it too (greyed out).
  const vehicleLine = new Map<string, number>();
  for (const l of p.lines) {
    const vehicleId = l.already_approved?.vehicle_id ?? l.proposal.vehicle?.id;
    if (vehicleId) vehicleLine.set(vehicleId, l.index);
  }
  // The zone of the space code took for each line not yet approved: a zone's free count on
  // one line leaves out the spaces the other lines took there.
  const spaceZone = new Map<number, string>();
  for (const l of p.lines) {
    if (!l.already_approved && l.proposal.space) spaceZone.set(l.index, l.proposal.space.zone_id);
  }

  const submit = () => {
    setBusy(true);
    const lines = p.lines.map((l) => {
      const done = l.already_approved;
      if (done) {
        return {
          index: l.index,
          vehicle_id: done.vehicle_id,
          new_vehicle: null,
          space_id: done.space_id,
          card_code: done.card_code ?? "",
        };
      }
      const q = l.proposal;
      const adding = !q.vehicle && q.vehicle_to_create;
      return {
        index: l.index,
        vehicle_id: q.vehicle?.id ?? null,
        new_vehicle:
          adding && q.vehicle_type
            ? {
                plate: q.vehicle_to_create!.plate,
                vehicle_type: q.vehicle_type,
                brand_model:
                  (
                    models[l.index] ??
                    q.vehicle_to_create!.brand_model ??
                    ""
                  ).trim() || null,
                plate_confirmed: true,
              }
            : null,
        space_id: q.space_id,
        card_code: q.card_code,
      };
    });
    return tenantRequest<ApprovalAllResult>(
      tenantId,
      `/v1/requests/${requestId}/approve-all`,
      "POST",
      {
        start_date: p.start_date,
        lines,
        removed,
        confirm_short_notice: confirmSoon,
        reply_body: text,
        idempotency_key: key.current,
        draft_id: using === "draft" ? (p.ai_draft?.id ?? null) : null,
      },
    )
      .then((result) => {
        if (result.sent) {
          const n = result.allocations.length;
          message.success(
            `Approved ${n} vehicle${n === 1 ? "" : "s"}. One confirmation was sent.`,
          );
          router.push(backHref);
          return;
        }
        setSendError(result.send_error);
        void load();
      })
      .catch((error) => {
        message.error(
          errorMessage(error, "Could not approve. Nothing was saved."),
        );
        if (error instanceof ApiError && error.status === 409) void load();
      })
      .finally(() => setBusy(false));
  };

  const approve = () =>
    modal.confirm({
      title: allApproved
        ? `Send the confirmation to ${p.reply?.to ?? p.sender}?`
        : `Approve ${vehicles}?`,
      content: allApproved
        ? `${p.later.length > 0 ? "The approved vehicles stay as they are." : "Every vehicle is already approved."} Only the reply is sent.${waitingNote}`
        : `Each vehicle gets its space and card from ${formatDate(p.start_date)}, and one reply listing them all goes to ${p.reply?.to ?? p.sender}. All are approved together, or none.${waitingNote} A sent email cannot be taken back.`,
      okText: allApproved
        ? "Send reply"
        : p.later.length > 0
          ? `Approve ${vehicles} and send`
          : "Approve all and send",
      onOk: submit,
    });

  return (
    <main className="ap-page">
      <p className="ap-crumbs">
        <Link href="/requests">Service requests</Link>{" "}
        <span className="sr-note">/</span>{" "}
        <Link href={backHref}>#{p.request_number}</Link>{" "}
        <span className="sr-note">/</span> Approve all vehicles
      </p>
      <div className="ap-head">
        <h1>Approve {vehicles}</h1>
        <StatusChip status={p.status} />
      </div>
      <p className="ap-sub">
        {p.company_name ?? "No company"} · {p.sender} · asked{" "}
        {formatAge(p.asked_at)} for {asked} spaces
        {p.start_date_source === "requested"
          ? ` from ${formatDate(p.start_date)}`
          : ""}
        .
      </p>

      {allApproved && closed && (
        <Alert
          className="ap-banner"
          type="success"
          showIcon
          title="Every vehicle is approved and the confirmation was sent."
        />
      )}
      {p.approved.length > 0 &&
        !closed &&
        (sendError || (allApproved && p.later.length === 0)) && (
        <div role="alert" className="ap-banner ap-red">
          <strong>Approved, but the reply was not sent.</strong>{" "}
          {sendError ?? "The last send did not go through."} The spaces are
          held. Send the reply again, or reply by hand from the request.
        </div>
      )}

      <div className="ap-cols">
        <div className="ap-main">
          <section className="ap-card" aria-label="Start date">
            <h2>Start date</h2>
            <p className="ap-hint">
              Every vehicle starts on this date and runs month by month until
              someone cancels.
            </p>
            <div className="ap-card-row">
              <input
                aria-label="Start date"
                type="date"
                className="ap-date"
                value={p.start_date}
                disabled={allApproved}
                onChange={(e) => {
                  if (!e.target.value) return;
                  // Code takes the free spaces again from the new date, in the zones picked.
                  setStartDate(e.target.value);
                }}
              />
              <span className="sr-note">
                {p.start_date_source === "requested"
                  ? "From the email"
                  : p.start_date_source === "earliest"
                    ? "No clear date in the email: earliest possible"
                    : "Changed here"}{" "}
                · {FIRST_MONTH[p.first_month]}
              </span>
            </div>
          </section>

          <section className="ap-card" aria-label="Vehicles">
            <h2>Vehicles</h2>
            <p className="ap-hint">
              One space and one card per vehicle. Pick a zone or any zone: code
              takes its next free space. Cards in stock are suggested ({p.cards_in_stock} cards in stock).
            </p>
            <div className="ap-table-wrap">
              <table className="ap-table ap-all">
                <thead>
                  <tr>
                    <th>#</th>
                    <th>Vehicle</th>
                    <th>Space</th>
                    <th>Card</th>
                  </tr>
                </thead>
                <tbody>
                  {p.lines.map((l) => (
                    <LineRow
                      key={l.index}
                      line={l}
                      company={p.company_name}
                      cardText={cardText[l.index]}
                      model={models[l.index]}
                      onRemove={
                        l.removable && p.lines.length > 1 && !allApproved
                          ? () => removeLine(l.index)
                          : undefined
                      }
                      onLater={
                        l.can_wait && !allApproved
                          ? () => leaveLine(l.index)
                          : undefined
                      }
                      vehicleLine={vehicleLine}
                      spaceZone={spaceZone}
                      onChoose={(patch) => setLine(l.index, patch)}
                      onCard={(value) =>
                        setCardText((c) => ({ ...c, [l.index]: value }))
                      }
                      onModel={(value) =>
                        setModels((m) => ({ ...m, [l.index]: value }))
                      }
                    />
                  ))}
                </tbody>
              </table>
            </div>
            {p.removed.length > 0 && (
              <ul className="ap-removed sr-mt" aria-label="Vehicles taken off">
                {p.removed.map((v) => (
                  <li key={v.index}>
                    Vehicle {v.index + 1} taken off: the email gave no plate for
                    it. It gets no space and is left out of the reply.{" "}
                    {!allApproved && (
                      <button
                        type="button"
                        className="sr-link"
                        onClick={() =>
                          setRemoved((r) => r.filter((i) => i !== v.index))
                        }
                      >
                        Put it back
                      </button>
                    )}
                  </li>
                ))}
              </ul>
            )}
            {p.later.length > 0 && (
              <ul className="ap-removed sr-mt" aria-label="Vehicles left for later">
                {p.later.map((v) => (
                  <li key={v.index}>
                    Vehicle {v.index + 1}
                    {v.plate_text
                      ? ` (${formatPlate(normalizePlate(v.plate_text))})`
                      : ""}{" "}
                    left for later: no space for it now. It is not approved
                    here, the reply says it is not confirmed yet, and the
                    request stays open.
                    {" It keeps its place on the waitlist, or joins it in this request's place (unless the company's lease is full)."}{" "}
                    {!allApproved && (
                      <button
                        type="button"
                        className="sr-link"
                        onClick={() =>
                          setLater((r) => r.filter((i) => i !== v.index))
                        }
                      >
                        Put it back
                      </button>
                    )}
                  </li>
                ))}
              </ul>
            )}
          </section>

          <section className="ap-card" aria-label="Checks before approving">
            <h2>Checks before approving</h2>
            <CheckList checks={p.checks} />
            {needsConfirm && !allApproved && (
              <div className="ap-confirm">
                <Checkbox
                  checked={confirmSoon}
                  onChange={(e) => setConfirmSoon(e.target.checked)}
                >
                  Approve with this start date anyway
                </Checkbox>
              </div>
            )}
          </section>
        </div>

        <aside className="ap-side">
          <section className="ap-card" aria-label="Reply to customer">
            <h2>Reply to customer</h2>
            <p className="ap-hint">
              One email for all the vehicles. Spaces, cards, date and fee basis
              are filled in by code; you can edit it first.
            </p>
            {p.reply ? (
              <p className="sr-note">
                {using === "draft" ? "AI draft" : "Confirmation"} · To{" "}
                <b>{p.reply.to}</b> · {p.reply.subject} ·{" "}
                {p.reply.language === "vi" ? "Vietnamese" : "English"}
              </p>
            ) : (
              <p className="sr-note">
                The confirmation is written once every vehicle has a vehicle, a
                space and a card.
              </p>
            )}
            {p.ai_draft && p.reply && !(allApproved && closed) && (
              <p className="sr-note">
                <button
                  type="button"
                  className="sr-link"
                  onClick={() => {
                    setSource(using === "draft" ? "confirmation" : "draft");
                    setEdit(null);
                  }}
                >
                  {using === "draft"
                    ? "Use the confirmation instead"
                    : "Use the AI draft instead"}
                </button>
              </p>
            )}
            <Input.TextArea
              aria-label="Reply text"
              value={text}
              onChange={(e) => {
                setSource(using);
                setEdit({
                  text: e.target.value,
                  from: edit?.from ?? replyBody,
                });
              }}
              autoSize={{ minRows: 10, maxRows: 24 }}
              maxLength={20000}
              disabled={busy || (allApproved && closed)}
            />
            {replyChanged && (
              <p className="sr-note sr-mt">
                Your choices changed since you edited the reply.{" "}
                <button
                  type="button"
                  className="sr-link"
                  onClick={() => setEdit(null)}
                >
                  Use the updated confirmation
                </button>
              </p>
            )}
          </section>

          <section className="ap-card" aria-label="Decision">
            <h2>Decision</h2>
            {allApproved && closed ? (
              <Link href={backHref}>Back to the request</Link>
            ) : (
              <div className="ap-decide">
                <Button
                  type="primary"
                  size="large"
                  loading={busy}
                  disabled={!allApproved && blockedReason !== null}
                  onClick={approve}
                >
                  {allApproved
                    ? "Send reply"
                    : `Approve ${vehicles} and send one reply`}
                </Button>
                <Link href={backHref} className="ap-center">
                  Ask customer for more information (reply from the request)
                </Link>
                <Link href={backHref} className="ap-center">
                  Back to the request
                </Link>
                <p className="sr-note">
                  {allApproved
                    ? `Already approved. Only the reply is left to send.${waitingNote}`
                    : (blockedReason ??
                      "Approving holds every space, issues the cards and sends the reply above.")}
                </p>
              </div>
            )}
          </section>
        </aside>
      </div>
    </main>
  );
}

function LineRow({
  line,
  company,
  cardText,
  model,
  onRemove,
  onLater,
  vehicleLine,
  spaceZone,
  onChoose,
  onCard,
  onModel,
}: {
  line: ApprovalLine;
  company: string | null;
  cardText: string | undefined;
  model: string | undefined;
  // Take this line off (only for a vehicle the email gave no plate for).
  onRemove?: () => void;
  // Leave this line for later (only for a vehicle with no space it could take now).
  onLater?: () => void;
  // Vehicle ids picked on a line, with that line's index.
  vehicleLine: Map<string, number>;
  // The zone of the space each line not yet approved took, by line index.
  spaceZone: Map<number, string>;
  onChoose: (patch: LineChoice) => void;
  onCard: (value: string) => void;
  onModel: (value: string) => void;
}) {
  const q = line.proposal;
  const done = line.already_approved;
  const email = [
    line.plate_text ? formatPlate(normalizePlate(line.plate_text)) : "no plate",
    line.vehicle_owner,
    line.vehicle_model,
  ]
    .filter(Boolean)
    .join(" · ");
  // A blocking owner check is the Owner line's warning: not listed twice.
  const checks = q.checks.filter(
    (c) => c.level !== "ok" && !(c.key === "owner" && c.level === "block"),
  );
  // The line number another line picked this for, or undefined when free to pick here.
  const otherLine = (lines: Map<string, number>, id: string) => {
    const index = lines.get(id);
    return index === undefined || index === line.index ? undefined : index + 1;
  };
  const showChecks = !done && checks.length > 0;
  return (
    <>
      <tr>
        <td>{line.index + 1}</td>
        <td>
          <span className="sr-note ap-email-says">The email says {email}</span>
          {line.duplicate_plate && (
            <span className="sr-flag sr-tone-amber">
              Same plate as another vehicle
            </span>
          )}
          {done ? (
            <p>
              ✓ Approved: {formatPlate(done.plate)} · {done.member_name}
            </p>
          ) : (
            <>
              <Select
                aria-label={`Vehicle ${line.index + 1}`}
                className="ap-select"
                placeholder={
                  q.vehicle_to_create
                    ? "New vehicle (below)"
                    : "Pick the vehicle"
                }
                value={q.vehicle?.id}
                onChange={(id) =>
                  onChoose({ vehicle_id: id, zone_id: undefined })
                }
                options={q.vehicles.map((v) => {
                  const other = otherLine(vehicleLine, v.id);
                  return {
                    value: v.id,
                    disabled: v.has_space || other !== undefined,
                    label: `${formatPlate(v.plate)} · ${VEHICLE_NAMES[v.vehicle_type]}${v.brand_model ? ` · ${v.brand_model}` : ""} · ${v.member_name}${v.has_space ? " (has a space)" : other !== undefined ? ` (vehicle ${other})` : ""}`,
                  };
                })}
                notFoundContent="No vehicles for this company in Ops Hub."
              />
              {!q.vehicle && q.vehicle_to_create && (
                <NewVehicleBox
                  suggestion={q.vehicle_to_create}
                  company={company}
                  vehicleType={q.vehicle_type}
                  model={model ?? q.vehicle_to_create.brand_model ?? ""}
                  onType={(t) => onChoose({ new_vehicle_type: t })}
                  onModel={onModel}
                />
              )}
              {q.plate_registered && !q.plate_registered.same_company && (
                <RegisteredBox registered={q.plate_registered} />
              )}
            </>
          )}
        </td>
        <td>
          {done ? (
            <>
              {done.space_number} · {done.zone_name}
            </>
          ) : (
            <>
              <Select
                aria-label={`Zone for vehicle ${line.index + 1}`}
                className="ap-select-sm"
                status={
                  q.checks.some((c) => c.key === "zone_full")
                    ? "error"
                    : undefined
                }
                placeholder="Pick the vehicle first"
                value={q.vehicle_type ? (q.zone_id ?? ANY_ZONE) : undefined}
                onChange={(id: string) =>
                  onChoose({ zone_id: id === ANY_ZONE ? undefined : id })
                }
                options={[
                  { value: ANY_ZONE, label: "Any zone" },
                  ...q.zones.map((z) => {
                    let taken = 0;
                    for (const [i, zoneId] of spaceZone) {
                      if (i !== line.index && zoneId === z.zone_id) taken += 1;
                    }
                    return {
                      value: z.zone_id,
                      label: zoneFreeLabel({ ...z, free_count: Math.max(0, z.free_count - taken) }),
                    };
                  }),
                ]}
                disabled={!q.vehicle_type}
              />
              <span className="sr-note ap-under">
                {q.vehicle_type
                  ? `${q.space ? `Space ${q.space.number}` : "No free space"} · ${q.free_count} free from this date`
                  : ""}
              </span>
            </>
          )}
        </td>
        <td>
          {done ? (
            (done.card_code ?? "none")
          ) : (
            <Input
              aria-label={`Card code for vehicle ${line.index + 1}`}
              className="ap-card-code"
              value={cardText ?? q.card_code ?? ""}
              placeholder="Code on the card"
              maxLength={40}
              onChange={(e) => onCard(e.target.value)}
            />
          )}
        </td>
      </tr>
      {(done || q.vehicle || q.vehicle_to_create) && (
        // Whose the vehicle is, across the row under it.
        <tr className="ap-line-owner">
          <td />
          <td colSpan={3}>
            <OwnerLine
              name={q.owner_name}
              email={q.owner_email}
              warning={ownerWarning(q.checks)}
            />
          </td>
        </tr>
      )}
      {(showChecks || onRemove || onLater) && (
        // The line's checks under it: across the whole row, or beside the Remove and
        // Leave for later buttons (bottom-right) on a line that can be taken off.
        <tr className="ap-line-more">
          <td />
          <td colSpan={onRemove || onLater ? 2 : 3}>
            {showChecks && <CheckList checks={checks} />}
          </td>
          {(onRemove || onLater) && (
            <td className="ap-remove-cell">
              {onLater && (
                <Button
                  size="small"
                  title="No space for this vehicle now: approve the others first"
                  onClick={onLater}
                >
                  Leave for later
                </Button>
              )}
              {onRemove && (
                <Button
                  size="small"
                  danger
                  title="The email gave no plate for this vehicle"
                  onClick={onRemove}
                >
                  Remove this vehicle
                </Button>
              )}
            </td>
          )}
        </tr>
      )}
    </>
  );
}

function CheckList({ checks }: { checks: ApprovalCheck[] }) {
  return (
    <ul className="ap-checks">
      {checks.map((c, i) => (
        <li key={`${c.key}-${i}`} className={`ap-check-${c.level}`}>
          <CheckMark level={c.level} />
          <span>
            {c.text}
            <span className="sr-visually-hidden">
              {c.level === "ok"
                ? " (passed)"
                : c.level === "block"
                  ? " (blocks approval)"
                  : ""}
            </span>
            {c.level !== "ok" && <HowToFix guide={guideForCheck(c.key, c.level)} />}
          </span>
        </li>
      ))}
    </ul>
  );
}
