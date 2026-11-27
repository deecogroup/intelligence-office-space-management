"use client";

import { Alert, App, Button, Input, Segmented, Spin } from "antd";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import {
  type Correction,
  type Notice,
  NOTICE_STATUS_NAMES,
  type Recheck,
  formatVnd,
  lineLabel,
} from "@/features/billing/types";
import { tenantRequest, useDevTenant } from "@/features/dev-tenant";
import { ApiError, errorMessage } from "@/lib/api";
import { StatusChip } from "./chips";
import type { RequestDetail } from "./types";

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
};

/** Loads the request, then the notice it quotes, that notice's recheck and any correction. */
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
  if (!notice) return { request, notice: null, recheck: null, correction: null };
  const recheck = await tenantRequest<Recheck>(tenantId, `/v1/billing/notices/${notice.id}/recheck`);
  // 404 means the notice has no correction yet.
  const correction = await tenantRequest<Correction>(
    tenantId,
    `/v1/billing/notices/${notice.id}/correction`,
  ).catch((error) => {
    if (error instanceof ApiError && error.status === 404) return null;
    throw error;
  });
  return { request, notice, recheck, correction };
}

function FeeCheck({ tenantId, requestId }: { tenantId: string; requestId: string }) {
  const { message, modal } = App.useApp();
  const [data, setData] = useState<Loaded | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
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

  const { request, notice, recheck, correction } = data;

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

          {notice && recheck?.outcome === "cannot_tell" && <EscalateCard notice={notice} />}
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
 * 2. Staff send the customer a holding reply (no amount, no judgment, a date for the answer)
 *    and assign the request to accounting, who get an email with the notice number, the
 *    claim and the recheck result.
 * 3. Accounting set the outcome by hand: "Mismatch" continues to the correction (US-14),
 *    "Notice correct" to a reply. They can hand the request back to staff with a note.
 * The assignment, the email to accounting and the manual outcome come with US-15's backend;
 * until then the buttons are disabled and say why (ui-guide principle 6), and the holding
 * reply below can be copied into the reply on the request.
 * Decisions: docs/decisions/DC-56-us-15-escalate-dispute.md. */

/** The holding reply, the same in both languages: no amount and no judgment on the notice. */
function holdingReply(notice: Notice) {
  const month = new Date(Date.UTC(notice.period_year, notice.period_month - 1, 1));
  const en = month.toLocaleDateString("en-GB", { month: "long", year: "numeric", timeZone: "UTC" });
  const number = notice.notice_number ? ` ${notice.notice_number}` : "";
  // CONFIRM(#56, BeBee): "two working days" is the mock's answer time.
  return [
    {
      language: "en",
      label: "English",
      body: `Hello, thank you for telling us. We are checking the ${en} notice${number} with our accounting team and will answer within two working days.`,
    },
    {
      language: "vi",
      label: "Tiếng Việt",
      body: `Xin chào, cảm ơn quý khách đã báo cho chúng tôi. Chúng tôi đang cùng bộ phận kế toán kiểm tra phiếu thông báo phí tháng ${notice.period_month}/${notice.period_year}${number} và sẽ trả lời trong vòng hai ngày làm việc.`,
    },
  ];
}

function EscalateCard({ notice }: { notice: Notice }) {
  const { message } = App.useApp();
  const drafts = holdingReply(notice);
  const [language, setLanguage] = useState("en");
  const draft = drafts.find((d) => d.language === language) ?? drafts[0];
  const later = "Comes with US-15's backend.";
  return (
    <section className="ap-card" aria-label="Ask accounting">
      <h2>Ask accounting</h2>
      <p className="ap-hint">
        The recheck cannot settle this dispute. Send a holding reply: no answer yet, a date for the
        answer. Accounting then set the outcome.
      </p>
      <dl className="ap-dl">
        <dt>Assigned to</dt>
        <dd>Not assigned yet</dd>
        <dt>Accounting are told</dt>
        <dd>Notice {notice.notice_number ?? "without a number"}, what the customer says, the recheck result</dd>
      </dl>

      <Segmented
        className="sr-mt"
        value={draft.language}
        onChange={(value) => setLanguage(String(value))}
        options={drafts.map((d) => ({ value: d.language, label: d.label }))}
      />
      <Input.TextArea aria-label="Holding reply" className="sr-mt" value={draft.body} readOnly autoSize />
      <div className="ap-decide sr-mt">
        <Button type="primary" disabled title={later}>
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

      <h3 className="sr-mt">Accounting&apos;s outcome</h3>
      <div className="ap-decide">
        <Button disabled title={later}>
          Mismatch: propose correction
        </Button>
        <Button disabled title={later}>
          Notice correct
        </Button>
        <Button disabled title={later}>
          Hand back to staff
        </Button>
      </div>
      <p className="sr-note sr-mt">
        Assigning to accounting, their email and the outcome buttons come with US-15&apos;s backend.
        For now copy the holding reply into the reply on the request and tell accounting by email.
      </p>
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
