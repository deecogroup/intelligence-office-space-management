"use client";

import { formatPlate } from "@/lib/plate";
import {
  Alert,
  App,
  Button,
  Checkbox,
  Input,
  Segmented,
  Select,
  Spin,
} from "antd";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import { tenantRequest, useDevTenant } from "@/features/dev-tenant";
import { ApiError, errorMessage } from "@/lib/api";
import { StatusChip } from "./chips";
import {
  type ApprovalCheck,
  type ApprovalProposal,
  type ApprovalResult,
  formatAge,
  type NewVehicleSuggestion,
  type RegisteredPlate,
  formatDate,
} from "./types";

/**
 * Approve allocation (US-07, ui-guide.md). Opened from an AI draft ready New space request
 * on Service requests ("Review and approve"). Code proposes the vehicle, start date, free
 * space, card and confirmation; staff may change any of them and edit the reply. Approving
 * saves the allocation and sends the reply; nothing is allocated before that.
 */

type Choices = {
  vehicle_id?: string;
  /** Car or scooter for the new vehicle, when the email does not say. */
  new_vehicle_type?: "car" | "scooter";
  space_id?: string;
  start_date?: string;
  card_code?: string;
};

const VEHICLE_NAMES = { car: "Car", scooter: "Scooter" } as const;
const FIRST_MONTH = {
  full: "Full month (starts before the 15th)",
  half: "Half month (starts on or after the 15th)",
} as const;
const MARKS: Record<ApprovalCheck["level"], string> = {
  ok: "✓",
  block: "✗",
  confirm: "!",
  note: "i",
};

function newKey() {
  return `approve-${crypto.randomUUID()}`;
}

export function ApproveAllocationPage() {
  const params = useSearchParams();
  const requestId = params.get("request");
  const [tenantId] = useDevTenant();
  if (!requestId) {
    return (
      <main className="ap-page">
        <p>
          No request chosen.{" "}
          <Link href="/requests">Back to Service requests</Link>
        </p>
      </main>
    );
  }
  // A new tenant or request starts a fresh screen (choices, reply, send key).
  return (
    <ApproveAllocation
      key={`${tenantId}:${requestId}`}
      tenantId={tenantId}
      requestId={requestId}
    />
  );
}

function ApproveAllocation({
  tenantId,
  requestId,
}: {
  tenantId: string;
  requestId: string;
}) {
  const { message, modal } = App.useApp();
  const router = useRouter();
  const [choices, setChoices] = useState<Choices>({});
  const [cardText, setCardText] = useState<string | null>(null);
  const [proposal, setProposal] = useState<ApprovalProposal | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  // Staff's own reply text, and the text it was edited from; none until they type.
  const [edit, setEdit] = useState<{ text: string; from: string } | null>(null);
  // Which text fills the reply box; by default the confirmation once code can write it,
  // and the AI draft until then.
  const [source, setSource] = useState<"confirmation" | "draft" | null>(null);
  const [confirmSoon, setConfirmSoon] = useState(false);
  // Staff's brand and model for the new vehicle; the email's until they type.
  const [newModel, setNewModel] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [sendError, setSendError] = useState<string | null>(null);
  const key = useRef(newKey());
  const backHref = `/requests?request=${requestId}`;

  // The typed card code waits until typing pauses, so each key press is not a call.
  useEffect(() => {
    if (cardText === null) return;
    const timer = setTimeout(
      () =>
        setChoices((c) => ({ ...c, card_code: cardText.trim() || undefined })),
      400,
    );
    return () => clearTimeout(timer);
  }, [cardText]);

  const latestCall = useRef(0);
  const load = useCallback(() => {
    const call = ++latestCall.current;
    const query = new URLSearchParams();
    Object.entries(choices).forEach(([k, v]) => v && query.set(k, v));
    return tenantRequest<ApprovalProposal>(
      tenantId,
      `/v1/requests/${requestId}/approval?${query}`,
    )
      .then((next) => {
        if (call !== latestCall.current) return;
        setProposal(next);
        setLoadError(null);
      })
      .catch((error) => {
        if (call === latestCall.current)
          setLoadError(errorMessage(error, "Could not load the approval."));
      });
  }, [tenantId, requestId, choices]);

  useEffect(() => {
    void load();
  }, [load]);

  // The confirmation follows the choices until staff edit it.
  const confirmationBody = proposal?.reply?.body ?? "";
  const draftBody = proposal?.ai_draft?.body ?? "";
  const using =
    source ?? (confirmationBody || !draftBody ? "confirmation" : "draft");
  const replyBody = using === "draft" ? draftBody : confirmationBody;
  const text = edit?.text ?? replyBody;
  const pickText = (next: "confirmation" | "draft") => {
    setSource(next);
    setEdit(null);
  };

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
  const approved = p.approved[0] ?? null;
  const closed = [
    "sent",
    "handled_manually",
    "closed_no_reply",
    "forwarded",
    "closed",
  ].includes(p.status);
  const blocks = p.checks.filter((c) => c.level === "block");
  const needsConfirm = p.checks.some((c) => c.level === "confirm");
  const cardBlocked = p.checks.some(
    (c) => c.key === "card" && c.level === "block",
  );
  const replyChanged =
    using === "confirmation" &&
    edit !== null &&
    replyBody !== "" &&
    edit.from !== replyBody;

  const blockedReason = approved
    ? null
    : blocks.length > 0
      ? `Approve is off: ${blocks[0].text}`
      : !text.trim()
        ? "Approve is off: the reply is empty."
        : needsConfirm && !confirmSoon
          ? "Approve is off until you confirm the short-notice start date."
          : null;

  const submit = () => {
    setBusy(true);
    const adding = !approved && !p.vehicle && p.vehicle_to_create;
    const body = {
      vehicle_id: approved?.vehicle_id ?? p.vehicle?.id ?? null,
      new_vehicle:
        adding && p.vehicle_type
          ? {
              plate: p.vehicle_to_create!.plate,
              vehicle_type: p.vehicle_type,
              brand_model:
                (newModel ?? p.vehicle_to_create!.brand_model ?? "").trim() ||
                null,
              // Staff saw the plate check on the screen before approving.
              plate_confirmed: true,
            }
          : null,
      space_id: p.space_id,
      start_date: approved?.start_date ?? p.start_date,
      card_code: approved?.card_code ?? p.card_code,
      confirm_short_notice: confirmSoon,
      reply_body: text,
      idempotency_key: key.current,
      draft_id: using === "draft" ? (p.ai_draft?.id ?? null) : null,
    };
    return tenantRequest<ApprovalResult>(
      tenantId,
      `/v1/requests/${requestId}/approve`,
      "POST",
      body,
    )
      .then((result) => {
        if (result.sent) {
          message.success(
            `Approved: space ${result.allocation.space_number} from ${formatDate(result.allocation.start_date)}. The confirmation was sent.`,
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
        // The space or card may have been taken meanwhile: show the current state.
        if (error instanceof ApiError && error.status === 409) void load();
      })
      .finally(() => setBusy(false));
  };

  const approve = () =>
    modal.confirm({
      title: approved
        ? `Send the confirmation to ${p.reply?.to ?? p.sender}?`
        : "Approve this allocation?",
      content: approved
        ? "The allocation is already approved. Only the reply is sent."
        : `Space ${p.spaces.find((s) => s.space_id === p.space_id)?.number ?? ""} goes to ${formatPlate(p.vehicle?.plate ?? p.vehicle_to_create?.plate)} from ${formatDate(p.start_date)}, card ${p.card_code} is issued, and the reply is sent to ${p.reply?.to ?? p.sender}. A sent email cannot be taken back.`,
      okText: approved ? "Send reply" : "Approve and send",
      onOk: submit,
    });

  const set = (patch: Choices) => setChoices((c) => ({ ...c, ...patch }));
  const spaceOptions = [
    ...(p.space_taken && p.space_id
      ? [{ value: p.space_id, label: "Taken. Pick another." }]
      : []),
    ...p.spaces.map((s) => ({
      value: s.space_id,
      label: `${s.number} · ${s.zone_name}`,
    })),
  ];

  return (
    <main className="ap-page">
      <p className="ap-crumbs">
        <Link href="/requests">Service requests</Link>{" "}
        <span className="sr-note">/</span>{" "}
        <Link href={backHref}>#{p.request_number}</Link>{" "}
        <span className="sr-note">/</span> Approve allocation
      </p>
      <div className="ap-head">
        <h1>Approve allocation</h1>
        <StatusChip status={p.status} />
      </div>
      <p className="ap-sub">
        {p.company_name ?? "No company"} · {p.sender} · asked{" "}
        {formatAge(p.asked_at)} for a{" "}
        {p.vehicle_type
          ? VEHICLE_NAMES[p.vehicle_type].toLowerCase()
          : "parking"}{" "}
        space
        {p.start_date_source === "requested"
          ? ` from ${formatDate(p.start_date)}`
          : ""}
        .
      </p>

      {approved && closed && (
        <Alert
          className="ap-banner"
          type="success"
          showIcon
          title={`Approved: space ${approved.space_number} for ${formatPlate(approved.plate)} from ${formatDate(approved.start_date)}, card ${approved.card_code ?? "none"}. The confirmation was sent.`}
        />
      )}
      {approved && !closed && (
        <div role="alert" className="ap-banner ap-red">
          <strong>Allocation approved, but the reply was not sent.</strong>{" "}
          {sendError ?? "The last send did not go through."} Space{" "}
          {approved.space_number} is held for {approved.company_name}. Send the
          reply again, or reply by hand from the request.
          <div className="sr-mt">
            <Button
              danger
              loading={busy}
              onClick={approve}
              disabled={!text.trim()}
            >
              Try sending again
            </Button>
          </div>
        </div>
      )}
      {!approved && p.space_taken && (
        <div role="alert" className="ap-banner ap-red">
          <strong>The space you picked was just given to someone else.</strong>{" "}
          Pick another free{" "}
          {p.vehicle_type ? VEHICLE_NAMES[p.vehicle_type].toLowerCase() : ""}{" "}
          space below, then approve.
        </div>
      )}
      {!approved && cardBlocked && (
        <div role="alert" className="ap-banner ap-amber">
          <strong>No parking card in stock.</strong> Type the code the building
          issued below, or add cards in{" "}
          <Link href="/admin/cards">Parking cards</Link> and come back.
        </div>
      )}

      <div className="ap-cols">
        <div className="ap-main">
          <section className="ap-card" aria-label="Proposed space">
            <h2>Proposed space</h2>
            <p className="ap-hint">
              The allocation starts on the start date and runs month by month
              until someone cancels.
            </p>
            {approved ? (
              <dl className="ap-dl">
                <dt>Vehicle</dt>
                <dd>
                  {VEHICLE_NAMES[approved.vehicle_type]} ·{" "}
                  {approved.brand_model ?? ""} · {formatPlate(approved.plate)}
                </dd>
                <dt>Space</dt>
                <dd>
                  {approved.space_number} · {approved.zone_name}
                </dd>
                <dt>Start</dt>
                <dd>{formatDate(approved.start_date)}</dd>
                <dt>First month</dt>
                <dd>
                  {approved.first_month
                    ? FIRST_MONTH[approved.first_month]
                    : ""}
                </dd>
              </dl>
            ) : (
              <div className="ap-table-wrap">
                <table className="ap-table">
                  <thead>
                    <tr>
                      <th>Vehicle</th>
                      <th>Space</th>
                      <th>Start</th>
                      <th>First month</th>
                    </tr>
                  </thead>
                  <tbody>
                    <tr>
                      <td>
                        <Select
                          aria-label="Vehicle"
                          className="ap-select"
                          placeholder={
                            p.plate_text
                              ? `${p.plate_text}: not found, pick one`
                              : "Pick the vehicle"
                          }
                          value={p.vehicle?.id}
                          onChange={(id) =>
                            set({ vehicle_id: id, space_id: undefined })
                          }
                          options={p.vehicles.map((v) => ({
                            value: v.id,
                            disabled: v.has_space,
                            label: `${formatPlate(v.plate)} · ${VEHICLE_NAMES[v.vehicle_type]}${v.brand_model ? ` · ${v.brand_model}` : ""} · ${v.member_name}${v.has_space ? " (has a space)" : ""}`,
                          }))}
                          notFoundContent="No vehicles for this company in Admin."
                        />
                        {p.plate_text && (
                          <span className="sr-note ap-under">
                            The email says {p.plate_text}
                          </span>
                        )}
                        {!p.vehicle && p.vehicle_to_create && (
                          <NewVehicleBox
                            suggestion={p.vehicle_to_create}
                            company={p.company_name}
                            vehicleType={p.vehicle_type}
                            model={
                              newModel ?? p.vehicle_to_create.brand_model ?? ""
                            }
                            onType={(t) => set({ new_vehicle_type: t })}
                            onModel={setNewModel}
                          />
                        )}
                        {p.plate_registered &&
                          (!p.plate_registered.same_company ||
                            p.checks.some(
                              (c) => c.key === "vehicle_model",
                            )) && (
                            <RegisteredBox registered={p.plate_registered} />
                          )}
                      </td>
                      <td>
                        <Select
                          aria-label="Space"
                          className="ap-select-sm"
                          status={p.space_taken ? "error" : undefined}
                          placeholder={
                            p.vehicle_type
                              ? "No free space"
                              : "Pick the vehicle first"
                          }
                          value={p.space_id ?? undefined}
                          onChange={(id) => set({ space_id: id })}
                          options={spaceOptions}
                          disabled={!p.vehicle_type}
                        />
                        <span className="sr-note ap-under">
                          {p.vehicle_type
                            ? `${p.free_count} free from this date`
                            : ""}
                        </span>
                      </td>
                      <td>
                        <input
                          aria-label="Start date"
                          type="date"
                          className="ap-date"
                          value={p.start_date}
                          onChange={(e) =>
                            e.target.value &&
                            set({
                              start_date: e.target.value,
                              space_id: undefined,
                            })
                          }
                        />
                        <span className="sr-note ap-under">
                          {p.start_date_source === "requested"
                            ? "From the email"
                            : p.start_date_source === "earliest"
                              ? "No date in the email: earliest possible"
                              : "Changed here"}
                        </span>
                      </td>
                      <td>{FIRST_MONTH[p.first_month]}</td>
                    </tr>
                  </tbody>
                </table>
              </div>
            )}
          </section>

          <section className="ap-card" aria-label="Parking card">
            <h2>Parking card</h2>
            <p className="ap-hint">
              One card per vehicle, handed out at the front desk. The next card
              in stock is suggested; type the code the building issued if it is
              another one.
            </p>
            {approved ? (
              <p>
                Card {approved.card_code ?? "none"} issued to{" "}
                {formatPlate(approved.plate)}.
              </p>
            ) : (
              <div className="ap-card-row">
                <label className="ap-field">
                  <span>Card code</span>
                  <Input
                    aria-label="Card code"
                    value={cardText ?? p.card_code ?? ""}
                    placeholder="Code on the card"
                    maxLength={40}
                    onChange={(e) => setCardText(e.target.value)}
                  />
                </label>
                <span className="sr-note">
                  {p.cards_in_stock} in stock
                  {p.card_source === "staff" &&
                    " · typed here: taken from stock, or added if new"}
                </span>
              </div>
            )}
          </section>

          <section className="ap-card" aria-label="Checks before approving">
            <h2>Checks before approving</h2>
            <ul className="ap-checks">
              {p.checks.map((c) => (
                <li key={c.key} className={`ap-check-${c.level}`}>
                  <span aria-hidden>{MARKS[c.level]}</span> {c.text}
                  <span className="sr-visually-hidden">
                    {c.level === "ok"
                      ? " (passed)"
                      : c.level === "block"
                        ? " (blocks approval)"
                        : ""}
                  </span>
                </li>
              ))}
            </ul>
            {needsConfirm && !approved && (
              <Checkbox
                className="sr-mt"
                checked={confirmSoon}
                onChange={(e) => setConfirmSoon(e.target.checked)}
              >
                Approve with this start date anyway
              </Checkbox>
            )}
          </section>
        </div>

        <aside className="ap-side">
          <section className="ap-card" aria-label="Reply to customer">
            <h2>Reply to customer</h2>
            <p className="ap-hint">
              {approved
                ? "The confirmation to send."
                : "Sent when you approve. Space, date, card and fee basis are filled in by code; you can edit it first."}
            </p>
            {using === "draft" && p.ai_draft ? (
              <p className="sr-note">
                AI draft · To <b>{p.reply?.to ?? p.sender}</b> ·{" "}
                {p.ai_draft.language === "vi" ? "Vietnamese" : "English"}
                {!p.reply &&
                  ". The confirmation is written once a vehicle, a space and a card are chosen."}
              </p>
            ) : p.reply ? (
              <p className="sr-note">
                Confirmation · To <b>{p.reply.to}</b> · {p.reply.subject} ·{" "}
                {p.reply.language === "vi" ? "Vietnamese" : "English"}
              </p>
            ) : (
              <p className="sr-note">
                The confirmation is written once a vehicle, a space and a card
                are chosen.
              </p>
            )}
            {p.ai_draft && p.reply && !(approved && closed) && (
              <p className="sr-note">
                {using === "draft" ? (
                  <button
                    type="button"
                    className="sr-link"
                    onClick={() => pickText("confirmation")}
                  >
                    Use the confirmation (space, date and card) instead
                  </button>
                ) : (
                  <button
                    type="button"
                    className="sr-link"
                    onClick={() => pickText("draft")}
                  >
                    Use the AI draft instead
                  </button>
                )}
              </p>
            )}
            <Input.TextArea
              aria-label="Reply text"
              value={text}
              onChange={(e) => {
                // Typing keeps the text it started from, even when a confirmation appears.
                setSource(using);
                setEdit({
                  text: e.target.value,
                  from: edit?.from ?? replyBody,
                });
              }}
              autoSize={{ minRows: 10, maxRows: 22 }}
              maxLength={20000}
              disabled={busy || (approved !== null && closed)}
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
            {approved && closed ? (
              <Link href={backHref}>Back to the request</Link>
            ) : (
              <div className="ap-decide">
                <Button
                  type="primary"
                  size="large"
                  loading={busy}
                  disabled={!approved && blockedReason !== null}
                  onClick={approve}
                >
                  {approved ? "Send reply" : "Approve and send reply"}
                </Button>
                <Button
                  size="large"
                  disabled
                  title="The waitlist comes with US-08."
                >
                  Offer waitlist instead
                </Button>
                <Link href={backHref} className="ap-center">
                  Ask customer for more information (reply from the request)
                </Link>
                <Link href={backHref} className="ap-center">
                  Back to the request
                </Link>
                <p className="sr-note">
                  {approved
                    ? "Already approved. Only the reply is left to send."
                    : (blockedReason ??
                      "Approving holds the space, issues the card and sends the reply above.")}
                </p>
                {!approved && (
                  <p className="sr-note">
                    Offer waitlist instead comes with the waitlist (US-08).
                  </p>
                )}
              </div>
            )}
          </section>
        </aside>
      </div>
    </main>
  );
}

/** The plate is new: the vehicle approving adds to the company in Admin, from the email. */
function NewVehicleBox({
  suggestion,
  company,
  vehicleType,
  model,
  onType,
  onModel,
}: {
  suggestion: NewVehicleSuggestion;
  company: string | null;
  vehicleType: "car" | "scooter" | null;
  model: string;
  onType: (type: "car" | "scooter") => void;
  onModel: (model: string) => void;
}) {
  return (
    <div className="ap-newveh" role="group" aria-label="New vehicle">
      <p className="ap-newveh-head">
        <b>New vehicle: {formatPlate(suggestion.plate)}</b>
        {!suggestion.plate_verified && (
          <span className="sr-flag sr-tone-amber">
            Not a Vietnamese plate format: check it
          </span>
        )}
      </p>
      <Segmented
        aria-label="Car or scooter"
        size="small"
        value={vehicleType ?? undefined}
        onChange={(v) => onType(v as "car" | "scooter")}
        options={[
          { label: VEHICLE_NAMES.car, value: "car" },
          { label: VEHICLE_NAMES.scooter, value: "scooter" },
        ]}
      />
      <Input
        aria-label="Brand and model"
        size="small"
        className="ap-newveh-model"
        placeholder="Brand and model"
        value={model}
        maxLength={200}
        onChange={(e) => onModel(e.target.value)}
      />
      <span className="sr-note">
        Approving adds it to {company ?? "the company"} in Admin, for the
        sender.
      </span>
    </div>
  );
}

/** The plate is already in Admin: whose vehicle it is, to compare with the email. */
function RegisteredBox({ registered }: { registered: RegisteredPlate }) {
  return (
    <Alert
      className="ap-under"
      type={registered.same_company ? "info" : "warning"}
      showIcon
      title={
        registered.same_company
          ? `${formatPlate(registered.plate)} is already in Admin`
          : `${formatPlate(registered.plate)} is already registered to another company`
      }
      description={
        <dl className="ap-reg">
          <dt>Owner</dt>
          <dd>
            {registered.member_name} · {registered.company_name}
          </dd>
          <dt>Vehicle</dt>
          <dd>
            {VEHICLE_NAMES[registered.vehicle_type]}
            {registered.brand_model ? ` · ${registered.brand_model}` : ""}
          </dd>
        </dl>
      }
    />
  );
}
