"use client";

import { Alert, App, Button, Input, Segmented, Spin } from "antd";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import {
  type Correction,
  ESCALATION_STATUS_NAMES,
  type Escalation,
  type EscalationOutcome,
  type HoldingReply,
  type Notice,
  NOTICE_STATUS_NAMES,
  type Recheck,
  formatVnd,
  lineLabel,
} from "@/features/billing/types";
import { tenantRequest, useDevTenant } from "@/features/dev-tenant";
import { ApiError, errorMessage } from "@/lib/api";
import { AccountingChip, StatusChip } from "./chips";
import { type RequestDetail, formatDateTime } from "./types";

/**
 * Fee check (US-13 recheck, US-14 correction; ui-guide.md "Fee dispute" and the "Fee
 * dispute recheck and correction" mock). Opened from a Fee dispute request ("Open fee
 * check"). The notice the customer quotes is rechecked by code. On a mismatch staff propose
 * a corrected notice; only accounting approves it, and only then can it be sent. The reply
 * to the customer is drafted in code from the same amounts and sent from the request.
 */

export function FeeCheckPage() {
  const params = useSearchParams();
  const requestId = params.get("request");
  const [tenantId] = useDevTenant();
  if (!requestId) {
    return (
      <main className="ap-page">
        <p>
          No request chosen. <Link href="/requests">Back to Service requests</Link>
        </p>
      </main>
    );
  }
  // A new tenant or request starts a fresh screen.
  return <FeeCheck key={`${tenantId}:${requestId}`} tenantId={tenantId} requestId={requestId} />;
}

type Loaded = {
  request: RequestDetail;
  // The notice the customer quotes, its recheck and its correction; null when not found.
  notice: Notice | null;
  recheck: Recheck | null;
  correction: Correction | null;
  // US-15: the notice's latest escalation to accounting, and the holding reply.
  escalation: Escalation | null;
  holding: HoldingReply | null;
};

/** 404 means "none yet": null. */
const orNull = <T,>(promise: Promise<T>) =>
  promise.catch((error) => {
    if (error instanceof ApiError && error.status === 404) return null;
    throw error;
  });

/** Loads the request, then the notice it quotes, that notice's recheck and any correction,
 * and for a recheck that cannot tell, the escalation and the holding reply. */
async function fetchFeeCheck(tenantId: string, requestId: string): Promise<Loaded> {
  const request = await tenantRequest<RequestDetail>(tenantId, `/v1/requests/${requestId}`);
  const number = request.extracted?.notice_number;
  const notices = number
    ? await tenantRequest<Notice[]>(
        tenantId,
        `/v1/billing/notices?${new URLSearchParams({ notice_number: number })}`,
      )
    : [];
  const notice = notices[0] ?? null;
  if (!notice) {
    return { request, notice: null, recheck: null, correction: null, escalation: null, holding: null };
  }
  const base = `/v1/billing/notices/${notice.id}`;
  const [recheck, correction, escalation] = await Promise.all([
    tenantRequest<Recheck>(tenantId, `${base}/recheck`),
    orNull(tenantRequest<Correction>(tenantId, `${base}/correction`)),
    orNull(tenantRequest<Escalation>(tenantId, `${base}/escalation`)),
  ]);
  const holding =
    recheck.outcome === "cannot_tell"
      ? await tenantRequest<HoldingReply>(
          tenantId,
          `${base}/holding-reply?${new URLSearchParams({ request_id: requestId })}`,
        )
      : null;
  return { request, notice, recheck, correction, escalation, holding };
}

function FeeCheck({ tenantId, requestId }: { tenantId: string; requestId: string }) {
  const { message, modal } = App.useApp();
  const [data, setData] = useState<Loaded | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  // US-15: one key per screen, so a double click or a retry sends one holding reply.
  const [escalateKey] = useState(() => `escalate-${crypto.randomUUID()}`);
  const backHref = `/requests?request=${requestId}`;

  // State is only set once the data has arrived (as on the approve screen).
  const load = useCallback(
    () =>
      fetchFeeCheck(tenantId, requestId)
        .then((next) => {
          setData(next);
          setLoadError(null);
        })
        .catch((error) => setLoadError(errorMessage(error, "Could not load the fee check."))),
    [tenantId, requestId],
  );

  useEffect(() => {
    void load();
  }, [load]);

  if (loadError && !data) {
    return (
      <main className="ap-page">
        <Alert type="error" showIcon title={loadError} />
        <p className="sr-mt">
          <Link href={backHref}>Back to the request</Link>
        </p>
      </main>
    );
  }
  if (!data) return <Spin />;

  const { request, notice, recheck, correction, escalation, holding } = data;

  // Runs one action, shows the server's reason when it is refused, then reloads.
  const run = (action: () => Promise<unknown>, done: string) => {
    setBusy(true);
    return action()
      .then(() => {
        message.success(done);
        return load();
      })
      .catch((error) => message.error(errorMessage(error, "Could not save. Please try again.")))
      .finally(() => setBusy(false));
  };

  const propose = () =>
    run(
      () => tenantRequest(tenantId, `/v1/billing/notices/${notice!.id}/corrections`, "POST"),
      "Corrected notice proposed. Accounting approves it before it is sent.",
    );

  const approve = (c: Correction) =>
    modal.confirm({
      title: `Approve corrected notice ${c.correction.notice_number}?`,
      content: `It replaces ${c.original.notice_number} (${formatVnd(c.old_total)}) with ${formatVnd(c.new_total)}. The old notice is kept and marked as replaced.`,
      okText: "Approve correction",
      onOk: () =>
        run(
          () => tenantRequest(tenantId, `/v1/billing/corrections/${c.correction.id}/approve`, "POST"),
          "Correction approved.",
        ),
    });

  const send = (c: Correction) =>
    modal.confirm({
      title: `Send corrected notice ${c.correction.notice_number}?`,
      content: `It goes to ${c.correction.email_to ?? "the company"}. A sent email cannot be taken back.`,
      okText: "Send corrected notice",
      onOk: () =>
        run(
          () => tenantRequest(tenantId, `/v1/billing/notices/${c.correction.id}/send`, "POST"),
          "Corrected notice sent.",
        ),
    });

  const escalate = (reply: string) =>
    modal.confirm({
      title: "Send the holding reply and ask accounting?",
      content: `The customer gets: "${reply}" Then the request is assigned to accounting and they are emailed. A sent email cannot be taken back.`,
      okText: "Send and ask accounting",
      onOk: () =>
        run(
          () =>
            tenantRequest(tenantId, `/v1/billing/notices/${notice!.id}/escalation`, "POST", {
              request_id: requestId,
              idempotency_key: escalateKey,
            }),
          "Holding reply sent. The request is with accounting.",
        ),
    });

  const OUTCOME_DONE: Record<EscalationOutcome, string> = {
    mismatch: "Marked as a mismatch. The request is back with staff to propose a correction.",
    notice_correct: "Marked as correct. The request is back with staff to reply.",
    handed_back: "Handed back to staff.",
  };
  const setOutcome = (e: Escalation, outcome: EscalationOutcome, note: string) =>
    run(
      () =>
        tenantRequest(tenantId, `/v1/billing/escalations/${e.id}/outcome`, "POST", {
          outcome,
          note: note.trim() || null,
        }),
      OUTCOME_DONE[outcome],
    );

  const said =
    request.summary_en ?? request.summary ?? request.messages[0]?.body_text ?? "No text.";

  return (
    <main className="ap-page">
      <p className="ap-crumbs">
        <Link href="/requests">Service requests</Link> <span className="sr-note">/</span>{" "}
        <Link href={backHref}>#{request.request_number}</Link> <span className="sr-note">/</span>{" "}
        Fee check
      </p>
      <div className="ap-head">
        <h1>Fee check</h1>
        <StatusChip status={request.status} />
        {request.assigned_group === "accounting" && <AccountingChip />}
      </div>
      <p className="ap-sub">
        {request.company_name ?? "No company"} · {request.sender_external_id}
        {notice ? ` · ${notice.period_month}/${notice.period_year} notice ${notice.notice_number}` : ""}
      </p>

      {!notice ? (
        <div className="ap-banner ap-amber" role="alert">
          {request.extracted?.notice_number
            ? `No notice ${request.extracted.notice_number} was found. Check the number with the customer.`
            : "The email gives no notice number: ask the customer which notice they mean."}
        </div>
      ) : null}

      <div className="ap-cols">
        <div className="ap-main">
          <section className="ap-card" aria-label="What they say">
            <h2>What they say</h2>
            <p>{said}</p>
          </section>

          {notice && recheck && <RecheckCard notice={notice} recheck={recheck} />}

          {notice && recheck && (
            <CorrectionCard
              notice={notice}
              recheck={recheck}
              correction={correction}
              busy={busy}
              onPropose={propose}
              onApprove={approve}
              onSend={send}
            />
          )}

          {notice && (recheck?.outcome === "cannot_tell" || escalation) && (
            <EscalateCard
              notice={notice}
              holding={holding}
              escalation={escalation}
              busy={busy}
              onEscalate={escalate}
              onOutcome={setOutcome}
            />
          )}
        </div>

        <div className="ap-side">
          <ReplyCard correction={correction} />
          <p>
            <Link href={backHref}>Back to the request</Link>
          </p>
        </div>
      </div>
    </main>
  );
}

/** The notice as sent, line by line, next to what code recomputes from its snapshot. */
function RecheckCard({ notice, recheck }: { notice: Notice; recheck: Recheck }) {
  const sent = recheck.lines.reduce((sum, l) => sum + Number(l.stored_total), 0);
  const computed = recheck.lines.reduce((sum, l) => sum + Number(l.computed_total), 0);
  const outcome = {
    correct: { type: "success", title: "The notice is correct" },
    mismatch: { type: "error", title: "The notice does not match its snapshot" },
    cannot_tell: { type: "warning", title: "Cannot tell" },
  } as const;
  return (
    <section className="ap-card" aria-label="Recheck result">
      <h2>Recheck result</h2>
      <p className="ap-hint">
        Notice {notice.notice_number} ({NOTICE_STATUS_NAMES[notice.status]}) is recomputed by code
        from the rates saved when it was made.
      </p>
      <div className="ap-table-wrap">
        <table className="ap-table">
          <thead>
            <tr>
              <th>Line</th>
              <th>Notice as sent</th>
              <th>Recomputed</th>
              <th>Check</th>
            </tr>
          </thead>
          <tbody>
            {recheck.lines.map((l) => (
              <tr key={l.line_id}>
                <td>{lineLabel(l)}</td>
                <td>{formatVnd(l.stored_total)}</td>
                <td>{formatVnd(l.computed_total)}</td>
                <td>{l.matches ? "✓ Same" : "✗ Differs"}</td>
              </tr>
            ))}
            <tr>
              <td>
                <strong>Total with VAT</strong>
              </td>
              <td>
                <strong>{formatVnd(sent)}</strong>
              </td>
              <td>
                <strong>{formatVnd(computed)}</strong>
              </td>
              <td />
            </tr>
          </tbody>
        </table>
      </div>
      <Alert
        className="sr-mt"
        type={outcome[recheck.outcome].type}
        showIcon
        title={outcome[recheck.outcome].title}
        description={recheck.cannot_tell_reason ?? undefined}
      />
    </section>
  );
}

/** US-14: propose, approve and send the corrected notice. Blocked actions say why. */
function CorrectionCard({
  notice,
  recheck,
  correction,
  busy,
  onPropose,
  onApprove,
  onSend,
}: {
  notice: Notice;
  recheck: Recheck;
  correction: Correction | null;
  busy: boolean;
  onPropose: () => void;
  onApprove: (c: Correction) => void;
  onSend: (c: Correction) => void;
}) {
  const status = correction?.correction.status;
  return (
    <section className="ap-card" aria-label="Correction">
      <h2>Correction</h2>
      <p className="ap-hint">Staff cannot change a sent notice. Accounting approves the corrected notice.</p>
      {!correction ? (
        <div className="ap-decide">
          <Button
            type="primary"
            disabled={recheck.outcome !== "mismatch" || busy}
            loading={busy}
            onClick={onPropose}
          >
            Propose corrected notice
          </Button>
          {recheck.outcome !== "mismatch" && (
            <span className="sr-note">
              {recheck.outcome === "correct"
                ? "The notice is correct: nothing to correct."
                : "The recheck cannot tell: ask accounting below."}
            </span>
          )}
        </div>
      ) : (
        <>
          <dl className="ap-dl">
            <dt>Was</dt>
            <dd>
              {formatVnd(correction.old_total)} · notice {correction.original.notice_number}
              {notice.replaced_by_notice_number
                ? ` · Replaced by ${notice.replaced_by_notice_number}`
                : ""}
            </dd>
            <dt>Should be</dt>
            <dd>
              {formatVnd(correction.new_total)} · notice {correction.correction.notice_number}
            </dd>
            <dt>Difference</dt>
            <dd>{formatVnd(correction.difference, true)}</dd>
            <dt>Accounting</dt>
            <dd>
              {status === "proposed"
                ? `Waiting for approval${correction.needs_second_approver ? " by a second accounting user" : ""}`
                : `Approved by ${correction.correction.approved_by}`}
            </dd>
            <dt>Corrected notice</dt>
            <dd>{NOTICE_STATUS_NAMES[correction.correction.status]}</dd>
          </dl>
          <div className="ap-decide sr-mt">
            {status === "proposed" && (
              <>
                <Button type="primary" loading={busy} onClick={() => onApprove(correction)}>
                  Approve correction (accounting)
                </Button>
                <span className="sr-note">
                  Sending is off until accounting approves the corrected notice.
                </span>
              </>
            )}
            {(status === "approved" || status === "failed") && (
              <Button type="primary" loading={busy} onClick={() => onSend(correction)}>
                Send corrected notice
              </Button>
            )}
            {status === "failed" && (
              <span className="sr-note">{correction.correction.failed_reason}</span>
            )}
          </div>
        </>
      )}
    </section>
  );
}

/* US-15 (#56): a dispute the recheck cannot settle goes to accounting.
 *
 * Workflow on this card:
 * 1. The recheck says "Cannot tell" (for example, no snapshot was saved with the notice).
 * 2. "Send holding reply and ask accounting" sends the customer the holding reply (built by
 *    the backend: no amount, no judgment, an answer within two working days), assigns the
 *    request to accounting and emails them the notice number, the claim and the recheck
 *    result, in one step. A retry sends nothing twice (one key per screen).
 * 3. Accounting set the outcome by hand: "Mismatch" (staff propose a corrected notice),
 *    "Notice correct" (staff reply), or "Hand back to staff" with a note. Each one hands the
 *    request back to staff with a note. Only accounting may set it; the backend refuses
 *    anyone else and the reason is shown.
 * Decisions: docs/decisions/DC-56-us-15-escalate-dispute.md. */

const LANGUAGE_LABELS: Record<string, string> = { en: "English", vi: "Tiếng Việt" };

function EscalateCard({
  notice,
  holding,
  escalation,
  busy,
  onEscalate,
  onOutcome,
}: {
  notice: Notice;
  holding: HoldingReply | null;
  escalation: Escalation | null;
  busy: boolean;
  onEscalate: (reply: string) => void;
  onOutcome: (escalation: Escalation, outcome: EscalationOutcome, note: string) => void;
}) {
  const { message } = App.useApp();
  const drafts = holding?.reply_drafts ?? [];
  const [language, setLanguage] = useState<string | null>(null);
  const [note, setNote] = useState("");
  const draft = drafts.find((d) => d.language === language) ?? drafts[0];
  const open = escalation?.status === "open";
  const done = escalation && !open;
  const noAccounting = holding !== null && !holding.accounting_configured;

  return (
    <section className="ap-card" aria-label="Ask accounting">
      <h2>Ask accounting</h2>
      <p className="ap-hint">
        The recheck cannot settle this dispute. Send a holding reply: no answer yet, a date for the
        answer. Accounting then set the outcome.
      </p>
      <dl className="ap-dl">
        <dt>Assigned to</dt>
        <dd>
          {open
            ? `Accounting, since ${formatDateTime(escalation.created_at)}`
            : done
              ? "Staff (accounting handed it back)"
              : "Not assigned yet"}
        </dd>
        <dt>Accounting are told</dt>
        <dd>
          Notice {notice.notice_number ?? "without a number"}, what the customer says, the recheck
          result
        </dd>
        {escalation && (
          <>
            <dt>Outcome</dt>
            <dd>
              {ESCALATION_STATUS_NAMES[escalation.status]}
              {escalation.resolved_by ? ` · by ${escalation.resolved_by}` : ""}
              {escalation.outcome_note ? ` · "${escalation.outcome_note}"` : ""}
            </dd>
          </>
        )}
      </dl>

      {!escalation && draft && (
        <>
          <Segmented
            className="sr-mt"
            value={draft.language}
            onChange={(value) => setLanguage(String(value))}
            options={drafts.map((d) => ({
              value: d.language,
              label: LANGUAGE_LABELS[d.language] ?? d.language,
            }))}
          />
          <Input.TextArea
            aria-label="Holding reply"
            className="sr-mt"
            value={draft.body}
            readOnly
            autoSize
          />
          <div className="ap-decide sr-mt">
            <Button
              type="primary"
              loading={busy}
              disabled={busy || noAccounting}
              title={noAccounting ? "No accounting email is set up." : undefined}
              onClick={() => onEscalate(draft.body)}
            >
              Send holding reply and ask accounting
            </Button>
            <Button
              onClick={() =>
                void navigator.clipboard
                  .writeText(draft.body)
                  .then(() => message.success("Holding reply copied."))
                  .catch(() => message.error("Could not copy. Select the text instead."))
              }
            >
              Copy holding reply
            </Button>
          </div>
          <p className="sr-note sr-mt">
            {noAccounting
              ? "No accounting email is set up (BILLING_ACCOUNTING_EMAILS), so accounting cannot be asked yet."
              : `The reply is sent in ${LANGUAGE_LABELS[drafts[0].language] ?? drafts[0].language}, the customer's language.`}
          </p>
        </>
      )}

      {open && (
        <>
          <h3 className="sr-mt">Accounting&apos;s outcome</h3>
          <Input.TextArea
            aria-label="Note for staff"
            placeholder="Note for staff (required to hand back)"
            maxLength={1000}
            value={note}
            onChange={(e) => setNote(e.target.value)}
            autoSize={{ minRows: 2 }}
          />
          <div className="ap-decide sr-mt">
            <Button loading={busy} onClick={() => onOutcome(escalation, "mismatch", note)}>
              Mismatch: propose correction
            </Button>
            <Button loading={busy} onClick={() => onOutcome(escalation, "notice_correct", note)}>
              Notice correct
            </Button>
            <Button
              loading={busy}
              disabled={!note.trim()}
              title={!note.trim() ? "Write a note for staff first." : undefined}
              onClick={() => onOutcome(escalation, "handed_back", note)}
            >
              Hand back to staff
            </Button>
          </div>
          <p className="sr-note sr-mt">
            Only accounting set the outcome. Each one sends the request back to staff with the note.
          </p>
        </>
      )}
    </section>
  );
}

/** The dispute reply drafted in code, the customer's language first; staff send it from
 * the request (Reply), and may do so before approval: it says a correction is coming. */
function ReplyCard({ correction }: { correction: Correction | null }) {
  const { message } = App.useApp();
  const drafts = correction?.reply_drafts ?? [];
  const [language, setLanguage] = useState<string | null>(null);
  const draft = drafts.find((d) => d.language === language) ?? drafts[0];
  return (
    <section className="ap-card" aria-label="Reply to customer">
      <h2>Reply to customer</h2>
      {!draft ? (
        <p className="ap-hint">A reply with the corrected amount is drafted once a correction is proposed.</p>
      ) : (
        <>
          <p className="ap-hint">
            Says we found a mistake and gives the corrected amount. Copy it into the reply on the
            request.
          </p>
          {drafts.length > 1 && (
            <Segmented
              value={draft.language}
              onChange={(value) => setLanguage(String(value))}
              options={drafts.map((d, i) => ({
                value: d.language,
                label: `${d.language === "vi" ? "Tiếng Việt" : "English"}${i === 0 ? " (customer)" : ""}`,
              }))}
            />
          )}
          <Input aria-label="Subject" className="sr-mt" value={draft.subject} readOnly />
          <Input.TextArea
            aria-label="Reply text"
            className="sr-mt"
            autoSize={{ minRows: 8 }}
            value={draft.body}
            readOnly
          />
          <Button
            className="sr-mt"
            onClick={() =>
              navigator.clipboard
                .writeText(`${draft.subject}\n\n${draft.body}`)
                .then(() => message.success("Reply copied."))
                .catch(() => message.error("Could not copy the reply."))
            }
          >
            Copy reply
          </Button>
        </>
      )}
    </section>
  );
}
