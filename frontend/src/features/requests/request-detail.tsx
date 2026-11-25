"use client";

import { Alert, App, Button, Input, Segmented, Select, Spin } from "antd";
import { type ReactNode, useCallback, useEffect, useState } from "react";
import { tenantRequest } from "@/features/dev-tenant";
import { errorMessage } from "@/lib/api";
import { StatusChip, TypeChip } from "./chips";
import {
  ASK_INSTRUCTIONS,
  AVAILABILITY_TRIGGER_NAMES,
  DRAFT_LANGUAGE_NAMES,
  DRAFT_TRIGGER_NAMES,
  type DateValue,
  type DraftLanguage,
  FIELD_NAMES,
  REQUEST_TYPES,
  type ReplyDraft,
  type RequestDetail,
  type RequestType,
  STATUS_NAMES,
  type StallAction,
  TYPE_NAMES,
  formatAge,
  formatDate,
  formatDateTime,
} from "./types";

/**
 * The selected request, beside the list (ui-guide.md, Service requests > Rest of the
 * screen). Order: heading, sender, why this stopped, what they wrote, what the AI read,
 * free space, draft reply, actions; then relabel, every message and the history.
 */

type Props = {
  tenantId: string;
  requestId: string;
  /** Called after a change, so the list and counts reload. */
  onChanged: () => void;
};

type Changed = (next: RequestDetail) => void;

export function RequestDetailPanel({ tenantId, requestId, onChanged }: Props) {
  const { message } = App.useApp();
  const [detail, setDetail] = useState<RequestDetail | null>(null);

  const load = useCallback(
    () =>
      tenantRequest<RequestDetail>(tenantId, `/v1/requests/${requestId}`)
        .then(setDetail)
        .catch(() => message.error("Could not load the request.")),
    [tenantId, requestId, message],
  );

  // The page remounts this panel per request (`key`), so there is no old detail to clear.
  useEffect(() => {
    void load();
  }, [load]);

  if (!detail) return <Spin />;

  const changed: Changed = (next) => {
    setDetail(next);
    onChanged();
  };
  const latestIn = [...detail.messages].reverse().find((m) => m.direction === "in") ?? null;
  const lastActivity = detail.messages.at(-1)?.received_at ?? detail.created_at;

  return (
    <>
      <div className="sr-dh">
        <h2>#{detail.request_number}</h2>
        <span className="sr-lab">Status</span>
        <StatusChip status={detail.status} />
        <span className="sr-lab">Type</span>
        <TypeChip type={detail.type} />
        {detail.type_source === "staff" && <span className="sr-note">set by staff</span>}
        <span className="sr-grow" />
        <span className="sr-note" title={formatDateTime(lastActivity)}>
          {formatAge(lastActivity)}
        </span>
      </div>
      <p className="sr-sender">
        {detail.company_name ?? "Not matched to a member"} ·{" "}
        {latestIn?.sender_name ? `${latestIn.sender_name} <${detail.sender_external_id}>` : detail.sender_external_id}
      </p>

      {detail.stall && <StallPanel tenantId={tenantId} detail={detail} onChanged={changed} />}

      <Panel label="What the customer wrote" title="What they wrote">
        {latestIn ? (
          <>
            {latestIn.subject && <p className="sr-subject">{latestIn.subject}</p>}
            <p className="sr-body">{latestIn.has_text ? latestIn.body_text : "(No text)"}</p>
            {detail.messages.length > 1 && (
              <p className="sr-note sr-mt">
                Latest of {detail.messages.length} messages in this request; all of them are below.
              </p>
            )}
          </>
        ) : (
          <p className="sr-note">No customer message.</p>
        )}
      </Panel>

      <AiReadPanel detail={detail} />
      {detail.type === "new_space" && (
        <AvailabilityPanel tenantId={tenantId} detail={detail} onChanged={changed} />
      )}
      <DraftPanel tenantId={tenantId} detail={detail} onChanged={changed} />
      <Actions detail={detail} />
      <RelabelPanel tenantId={tenantId} detail={detail} onChanged={changed} />
      <MessagesPanel detail={detail} />
      <HistoryPanel detail={detail} />
    </>
  );
}

function Panel({
  label,
  title,
  extra,
  className,
  children,
}: {
  label: string;
  title: ReactNode;
  extra?: ReactNode;
  className?: string;
  children: ReactNode;
}) {
  return (
    <section className={`sr-panel ${className ?? ""}`} aria-label={label}>
      <div className="sr-panel-head">
        <h3>{title}</h3>
        {extra}
      </div>
      {children}
    </section>
  );
}

/** The fixed stall guide from the backend registry (#38), never AI text. */
function StallPanel({
  tenantId,
  detail,
  onChanged,
}: {
  tenantId: string;
  detail: RequestDetail;
  onChanged: Changed;
}) {
  const { message } = App.useApp();
  const [busy, setBusy] = useState<string | null>(null);
  const stall = detail.stall!;
  const reason = (detail.status_reason && stall.reasons[detail.status_reason]) || null;

  const run = (action: StallAction) => {
    if (action.needs_input) {
      document.getElementById("sr-relabel")?.scrollIntoView({ behavior: "smooth", block: "start" });
      return;
    }
    setBusy(action.key);
    tenantRequest<RequestDetail>(tenantId, `/v1/requests/${detail.id}${action.path}`, action.method)
      .then((next) => {
        onChanged(next);
        if (next.status === detail.status) message.info("Still stopped: the cause is not fixed yet.");
        else message.success(`Continued: now ${STATUS_NAMES[next.status] ?? next.status}.`);
      })
      .catch((error) => message.error(errorMessage(error, "Could not continue the request.")))
      .finally(() => setBusy(null));
  };

  return (
    <Panel label="Why this stopped" title={`Why this stopped: ${stall.title}`} className="sr-stop">
      {reason && <p className="sr-reason">{reason}</p>}
      <p>{stall.guide}</p>
      {stall.actions.length > 0 && (
        <div className="sr-acts">
          {stall.actions.map((action, i) => (
            <Button
              key={action.key}
              type={i === 0 ? "primary" : "default"}
              loading={busy === action.key}
              onClick={() => run(action)}
            >
              {action.label}
            </Button>
          ))}
        </div>
      )}
      {stall.resolved_by.length > 0 && (
        <p className="sr-note sr-mt">When the cause is fixed, the request continues by itself.</p>
      )}
    </Panel>
  );
}

function DateText({ date }: { date: DateValue | null }) {
  if (!date) return <span className="sr-note">Not found</span>;
  if (date.ambiguous) {
    return (
      <>
        &ldquo;{date.text}&rdquo; <span className="sr-flag sr-tone-amber">Check: day and month could be swapped</span>{" "}
        <span className="sr-note">{date.candidates.map(formatDate).join(" or ")}</span>
      </>
    );
  }
  if (!date.value) {
    return (
      <>
        &ldquo;{date.text}&rdquo; <span className="sr-flag sr-tone-grey">Could not read the date</span>
      </>
    );
  }
  return (
    <>
      {formatDate(date.value)} <span className="sr-note">&ldquo;{date.text}&rdquo;</span>
      {date.source === "relative" && (
        <span className="sr-flag sr-tone-blue">Suggested by the AI, check it</span>
      )}
    </>
  );
}

/** Facts the AI read, after the code checks: values not in the email were removed. */
function AiReadPanel({ detail }: { detail: RequestDetail }) {
  const e = detail.extracted;
  const missing = new Set(detail.details_missing);
  const notFound = <span className="sr-note">Not found</span>;
  if (!detail.type && !e) {
    return (
      <Panel label="What the AI read" title="What the AI read">
        <p className="sr-note">
          {detail.stall ? "Nothing yet: the AI reads it once the request continues." : "The AI has not read it yet."}
        </p>
      </Panel>
    );
  }
  return (
    <Panel
      label="What the AI read"
      title={
        <>
          What the AI read <span className="sr-ai">· checked by code</span>
        </>
      }
    >
      {detail.summary_en && <p className="sr-summary">{detail.summary_en}</p>}
      {detail.summary && detail.summary !== detail.summary_en && (
        <p className="sr-note">{detail.summary}</p>
      )}
      {e && (
        <dl className="sr-facts">
          <dt>Request type</dt>
          <dd>
            {detail.type ? TYPE_NAMES[detail.type as RequestType]?.en ?? detail.type : "No type yet"}
            {detail.language && <span className="sr-note"> · written in {detail.language.toUpperCase()}</span>}
          </dd>
          <dt>{FIELD_NAMES.vehicle_owner}</dt>
          <dd>{e.vehicle_owner ?? notFound}</dd>
          <dt>Plate</dt>
          <dd>
            {e.plate ? (
              <>
                {e.plate.normalized} <span className="sr-note">&ldquo;{e.plate.text}&rdquo;</span>
                {!e.plate.verified && (
                  <span className="sr-flag sr-tone-amber">Unverified: not a Vietnamese plate format</span>
                )}
              </>
            ) : (
              notFound
            )}
          </dd>
          <dt>{FIELD_NAMES.vehicle_model}</dt>
          <dd>{e.vehicle_model ?? notFound}</dd>
          <dt>{FIELD_NAMES.vehicle_type}</dt>
          <dd>{e.vehicle_type === "car" ? "Car" : e.vehicle_type === "scooter" ? "Scooter" : notFound}</dd>
          <dt>Start date</dt>
          <dd>
            <DateText date={e.start_date} />
          </dd>
          <dt>End date</dt>
          <dd>
            <DateText date={e.end_date} />
          </dd>
          <dt>Notice number</dt>
          <dd>{e.notice_number ?? notFound}</dd>
        </dl>
      )}
      {detail.details_required.length > 0 && (
        <div className="sr-mt">
          <p className="sr-checkline">
            {missing.size === 0
              ? "Every detail this type needs is here."
              : `Still needed from the customer (${missing.size} of ${detail.details_required.length}):`}
          </p>
          <ul className="sr-checklist">
            {detail.details_required.map((f) => (
              <li key={f} className={missing.has(f) ? "sr-missing" : "sr-found"}>
                <span aria-hidden>{missing.has(f) ? "✗" : "✓"}</span> {FIELD_NAMES[f] ?? f}
                <span className="sr-visually-hidden">{missing.has(f) ? ": missing" : ": found"}</span>
              </li>
            ))}
          </ul>
        </div>
      )}
      {e?.start_date_too_soon && (
        <Alert
          className="sr-mt"
          type="warning"
          showIcon
          title="Start date too soon"
          description="BeBee needs at least a day before the start date to register the card. The date is the customer's; agree a new one with them if needed."
        />
      )}
      {e?.unclear && (
        <Alert className="sr-mt" type="info" showIcon title="The AI could not tell what the customer wants." />
      )}
      {e && e.not_found.length > 0 && (
        <p className="sr-note sr-mt">
          Removed because the email does not contain them:{" "}
          {e.not_found.map((f) => FIELD_NAMES[f] ?? f).join(", ")}.
        </p>
      )}
    </Panel>
  );
}

/** US-05: the free-space snapshot from code; the AI never states availability. */
function AvailabilityPanel({
  tenantId,
  detail,
  onChanged,
}: {
  tenantId: string;
  detail: RequestDetail;
  onChanged: Changed;
}) {
  const { message } = App.useApp();
  const [busy, setBusy] = useState(false);
  const check = detail.availability;
  const canCheck = detail.availability_pending === null && detail.status_group !== "closed";

  const checkAgain = () => {
    setBusy(true);
    tenantRequest<RequestDetail>(tenantId, `/v1/requests/${detail.id}/availability`, "POST")
      .then((next) => {
        onChanged(next);
        message.success("Checked again.");
      })
      .catch((error) => message.error(errorMessage(error, "Could not check for a free space.")))
      .finally(() => setBusy(false));
  };

  return (
    <Panel
      label="Free space"
      title="Free space"
      extra={
        canCheck && (
          <Button size="small" loading={busy} onClick={checkAgain}>
            Check again
          </Button>
        )
      }
    >
      {detail.availability_pending === "vehicle_type" ? (
        <p>
          <span className="sr-flag sr-tone-amber">Waiting for the vehicle type</span> Spaces are
          counted per vehicle type. The draft asks the customer for it; the check runs when they
          answer.
        </p>
      ) : !check ? (
        <p className="sr-note">Not checked yet.</p>
      ) : (
        <>
          <p>
            <span className={`sr-chip ${check.free_count > 0 ? "sr-tone-green" : "sr-tone-red"}`}>
              {check.free_count > 0 ? `Free: ${check.free_count}` : "None free"}
            </span>{" "}
            {check.vehicle_type === "car" ? "Car" : "Scooter"} spaces from {formatDate(check.start_date)}
            {check.start_date_source === "earliest" && (
              <span className="sr-flag sr-tone-amber">No start date read: earliest card date used</span>
            )}
          </p>
          {check.candidates.length > 0 && (
            <p className="sr-mt">
              Candidates: {check.candidates.map((c) => `${c.zone_name} · ${c.number}`).join(", ")}
            </p>
          )}
          <p className="sr-note sr-mt">
            Checked {formatDateTime(check.checked_at)} {AVAILABILITY_TRIGGER_NAMES[check.trigger]}. A
            snapshot: approval checks again.
          </p>
        </>
      )}
    </Panel>
  );
}

/** Statuses in which a reply can be drafted; the stall statuses get no AI draft. */
const DRAFTABLE = ["new", "needs_review", "ai_draft_ready"];

const DRAFT_FAILURES: Record<string, string> = {
  ai_timeout: "The AI did not answer in time.",
  ai_invalid: "The AI wrote a draft that could not be used.",
  request_changed: "The request changed while the AI was writing.",
};

function DraftPanel({
  tenantId,
  detail,
  onChanged,
}: {
  tenantId: string;
  detail: RequestDetail;
  onChanged: Changed;
}) {
  const { message, modal } = App.useApp();
  const [busy, setBusy] = useState(false);
  const current = detail.drafts.find((d) => d.status === "current") ?? null;
  const newest = detail.drafts[0] ?? null;
  const failedLast = newest !== null && newest.status === "failed";
  const earlier = detail.drafts.filter((d) => d.status !== "current");
  const canDraft = detail.type !== null && DRAFTABLE.includes(detail.status);
  const asks = current !== null && ASK_INSTRUCTIONS.includes(current.instruction);
  const canMarkSent = asks && detail.status === "ai_draft_ready";
  const missingNames = detail.details_missing.map((f) => FIELD_NAMES[f] ?? f).join(", ");

  if (!current && !failedLast && !canDraft && earlier.length === 0) return null;

  const run = (path: string, body: unknown, done: string) => {
    setBusy(true);
    tenantRequest<RequestDetail>(tenantId, `/v1/requests/${detail.id}/${path}`, "POST", body)
      .then((next) => {
        onChanged(next);
        if (next.drafts[0]?.status === "failed") message.warning("The AI could not write the draft.");
        else message.success(done);
      })
      .catch((error) => message.error(errorMessage(error, "Could not write the draft.")))
      .finally(() => setBusy(false));
  };

  const switchTo = (language: DraftLanguage) =>
    modal.confirm({
      title: `Write the draft in ${DRAFT_LANGUAGE_NAMES[language]}?`,
      content:
        "The AI writes the draft again in this language. The current text is kept in the draft history.",
      okText: "Switch language",
      onOk: () => run("draft/language", { language }, "Draft written in the new language."),
    });

  const draftAgain = () =>
    modal.confirm({
      title: "Draft the reply again?",
      content:
        "The AI writes a new draft in the language of the customer's latest email. The current text is kept in the draft history.",
      okText: "Draft again",
      onOk: () => run("draft", undefined, "New draft written."),
    });

  // Until the reply editor (US-17) sends it, staff send the question themselves and mark it.
  const markSent = () =>
    modal.confirm({
      title: "Mark the question as sent?",
      content:
        "Send the draft to the customer first. The request then shows Needs info until the customer replies.",
      okText: "Question sent",
      onOk: () =>
        tenantRequest<RequestDetail>(tenantId, `/v1/requests/${detail.id}/details-requested`, "POST")
          .then((next) => {
            onChanged(next);
            message.success("Waiting for the customer's details.");
          })
          .catch((error) => message.error(errorMessage(error, "Could not mark it as sent."))),
    });

  return (
    <Panel
      label="Draft reply"
      title={
        <>
          Draft reply <span className="sr-ai">· written by AI, you decide</span>
        </>
      }
      extra={
        canDraft && (
          <div className="sr-panel-tools">
            {current && (
              <Segmented<DraftLanguage>
                size="small"
                value={current.language}
                disabled={busy}
                onChange={switchTo}
                options={(["vi", "en"] as DraftLanguage[]).map((l) => ({
                  value: l,
                  label: DRAFT_LANGUAGE_NAMES[l],
                }))}
              />
            )}
            <Button size="small" onClick={draftAgain} loading={busy}>
              {current ? "Draft again" : "Draft a reply"}
            </Button>
          </div>
        )
      }
    >
      {failedLast && (
        <Alert
          className="sr-mb"
          type="warning"
          showIcon
          title="The last draft failed"
          description={
            <>
              {DRAFT_FAILURES[newest.reason ?? ""] ?? "The AI could not write the draft."}{" "}
              {current ? "The draft below is still the current one." : "Try again."}
            </>
          }
        />
      )}
      {current?.language_note === "language_not_supported" && (
        <Alert
          className="sr-mb"
          type="info"
          showIcon
          title="The customer wrote in a language other than Vietnamese or English."
          description="The draft is in English. Check the customer can read it before sending."
        />
      )}
      {current ? (
        <>
          <p className="sr-note">
            {DRAFT_LANGUAGE_NAMES[current.language]} · {DRAFT_TRIGGER_NAMES[current.trigger]},{" "}
            {formatDateTime(current.created_at)}
          </p>
          <div className="sr-draft">
            {current.subject && <p className="sr-subject">{current.subject}</p>}
            <p className="sr-body">{current.body}</p>
          </div>
          <p className="sr-note sr-mt">
            Plates, dates and numbers are filled in from the request data, not written by the AI.
          </p>
        </>
      ) : (
        !failedLast && <p className="sr-note">No draft yet.</p>
      )}
      {canMarkSent && (
        <div className="sr-ask sr-mt">
          <p>
            <b>This draft asks the customer for: {missingNames || "details"}.</b> Send it, then mark
            it as sent so the request waits in Needs info.
          </p>
          <Button type="primary" onClick={markSent}>
            Question sent
          </Button>
        </div>
      )}
      {earlier.length > 0 && <DraftHistory drafts={earlier} />}
    </Panel>
  );
}

function DraftHistory({ drafts }: { drafts: ReplyDraft[] }) {
  return (
    <details className="sr-more sr-mt">
      <summary>Earlier drafts ({drafts.length})</summary>
      <ol className="sr-timeline">
        {drafts.map((d) => (
          <li key={d.id}>
            <span className="sr-note">
              {DRAFT_LANGUAGE_NAMES[d.language]} · {DRAFT_TRIGGER_NAMES[d.trigger]} by {d.created_by},{" "}
              {formatDateTime(d.created_at)}
              {d.status === "failed" ? " · failed" : ""}
            </span>
            {d.body && <p className="sr-body sr-faded">{d.body}</p>}
          </li>
        ))}
      </ol>
    </details>
  );
}

/** What staff can do next. Blocked actions say why (principle 6). */
function Actions({ detail }: { detail: RequestDetail }) {
  if (detail.status_group === "waiting_on_customer") {
    return (
      <p className="sr-acts sr-note">
        {detail.status === "needs_info"
          ? `Waiting for the customer to send ${detail.details_missing.map((f) => FIELD_NAMES[f] ?? f).join(", ") || "the details"}. Their reply is read automatically.`
          : "Waiting for the customer to reply. Their reply is read automatically."}
      </p>
    );
  }
  if (detail.status_group === "closed") {
    return (
      <p className="sr-acts sr-note">
        {STATUS_NAMES[detail.status] ?? detail.status}
        {detail.closed_at ? ` on ${formatDateTime(detail.closed_at)}` : ""}. A new customer message
        reopens it.
      </p>
    );
  }
  // A stalled request's next step is in its guide; without a draft there is nothing to send.
  if (detail.stall || !detail.drafts.some((d) => d.status === "current")) return null;
  return (
    <div className="sr-acts">
      <Button type="primary" disabled>
        Send reply
      </Button>
      <span className="sr-note">Sending replies from the app comes with the reply editor (US-17).</span>
    </div>
  );
}

function RelabelPanel({
  tenantId,
  detail,
  onChanged,
}: {
  tenantId: string;
  detail: RequestDetail;
  onChanged: Changed;
}) {
  const { message } = App.useApp();
  const [type, setType] = useState<RequestType | null>(null);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);

  const save = () => {
    if (!type) return;
    setBusy(true);
    tenantRequest<RequestDetail>(tenantId, `/v1/requests/${detail.id}/relabel`, "POST", { type, reason })
      .then((next) => {
        onChanged(next);
        setType(null);
        setReason("");
        message.success("Type changed. The details were read again for the new type.");
      })
      .catch((error) => message.error(errorMessage(error, "Could not change the type.")))
      .finally(() => setBusy(false));
  };

  return (
    <section id="sr-relabel" className="sr-panel" aria-label="Change the request type">
      <div className="sr-panel-head">
        <h3>{detail.type ? "Change the type" : "Set the type"}</h3>
      </div>
      <div className="sr-relabel">
        <Select<RequestType>
          aria-label="New request type"
          placeholder="New type"
          value={type}
          onChange={setType}
          options={REQUEST_TYPES.filter((t) => t !== detail.type).map((t) => ({
            value: t,
            label: `${TYPE_NAMES[t].en} · ${TYPE_NAMES[t].vi}`,
          }))}
        />
        <Input.TextArea
          aria-label="Why the type changes"
          placeholder="Why? For example: the customer asks about a fee, not a new space."
          value={reason}
          onChange={(e) => setReason(e.target.value)}
          maxLength={500}
          autoSize={{ minRows: 2, maxRows: 4 }}
        />
        <div className="sr-acts sr-acts-tight">
          <Button type="primary" onClick={save} loading={busy} disabled={!type || !reason.trim()}>
            Save type
          </Button>
          <span className="sr-note">
            {!type || !reason.trim()
              ? "Pick a type and give a reason first."
              : "The change is logged and added to the AI test set for review."}
          </span>
        </div>
      </div>
      {detail.corrections.length > 0 && (
        <ol className="sr-timeline sr-mt">
          {detail.corrections.map((c) => (
            <li key={c.id}>
              <span className="sr-inline">
                <TypeChip type={c.from_type} /> → <TypeChip type={c.to_type} />
              </span>
              <span>{c.reason}</span>
              <span className="sr-note">
                {c.created_by}, {formatDateTime(c.created_at)}
                {c.from_source === "ai" ? " · corrected the AI" : ""}
              </span>
            </li>
          ))}
        </ol>
      )}
    </section>
  );
}

function MessagesPanel({ detail }: { detail: RequestDetail }) {
  return (
    <Panel label="Messages" title={`Messages (${detail.messages.length})`}>
      <ol className="sr-messages">
        {detail.messages.map((m) => (
          <li key={m.id} className={m.direction === "out" ? "sr-out" : undefined}>
            <span className="sr-note">
              <b>{m.direction === "in" ? "Customer" : "BeBee"}</b> · {m.sender_name ?? m.sender_external_id} ·{" "}
              {formatDateTime(m.received_at)}
            </span>
            {m.subject && <span className="sr-subject">{m.subject}</span>}
            <p className={`sr-body ${m.has_text ? "" : "sr-faded"}`}>{m.has_text ? m.body_text : "(No text)"}</p>
          </li>
        ))}
      </ol>
    </Panel>
  );
}

const AI_TRIGGERS: Record<string, string> = {
  ingest: "On arrival",
  retry: "Retry",
  relabel: "After relabel",
  reply: "Customer replied",
};

function HistoryPanel({ detail }: { detail: RequestDetail }) {
  return (
    <Panel label="History" title="History">
      <details className="sr-more">
        <summary>Status changes ({detail.history.length})</summary>
        <ol className="sr-timeline">
          {detail.history.map((h, i) => (
            <li key={i}>
              <span className="sr-inline">
                {h.from_status && (
                  <>
                    <StatusChip status={h.from_status} /> →{" "}
                  </>
                )}
                <StatusChip status={h.to_status} />
              </span>
              <span className="sr-note">
                {h.reason ? `${h.reason} · ` : ""}
                {h.created_by}, {formatDateTime(h.created_at)}
              </span>
            </li>
          ))}
        </ol>
      </details>
      <details className="sr-more sr-mt">
        <summary>AI runs ({detail.ai_results.length})</summary>
        <ol className="sr-timeline">
          {detail.ai_results.map((r) => (
            <li key={r.id}>
              <span className="sr-inline">
                <span className={`sr-chip ${r.status === "ok" ? "sr-tone-green" : "sr-tone-red"}`}>
                  {r.status === "ok" ? "OK" : (r.reason ?? r.status)}
                </span>
                {AI_TRIGGERS[r.trigger]}
                {r.type && <TypeChip type={r.type} />}
              </span>
              <span className="sr-note">
                {formatDateTime(r.created_at)} · {r.model ?? "no model"} · {r.prompt_version}
              </span>
            </li>
          ))}
        </ol>
      </details>
    </Panel>
  );
}
