"use client";

import { formatPlate, normalizePlate } from "@/lib/plate";
import {
  Alert,
  App,
  Button,
  Input,
  Modal,
  Radio,
  Segmented,
  Select,
  Spin,
} from "antd";
import Link from "next/link";
import { useRouter } from "next/navigation";
import {
  type ReactNode,
  useCallback,
  useEffect,
  useRef,
  useState,
} from "react";
import { tenantRequest } from "@/features/dev-tenant";
import { MemberModal } from "@/features/directory/directory-page";
import { VehicleChangeCard } from "@/features/parking/vehicle-change";
import { errorMessage } from "@/lib/api";
import {
  AI_PENDING_TEXT,
  AccountingChip,
  AiCheckingChip,
  OverdueChip,
  StatusChip,
  TypeChip,
} from "./chips";
import {
  ASK_INSTRUCTIONS,
  type Attachment,
  AVAILABILITY_TRIGGER_NAMES,
  DRAFT_LANGUAGE_NAMES,
  DRAFT_TRIGGER_NAMES,
  type DateValue,
  type DraftLanguage,
  FIELD_NAMES,
  REASON_NAMES,
  REQUEST_TYPES,
  type ReplyDraft,
  type RequestDetail,
  type RequestType,
  STATUS_NAMES,
  type StallAction,
  TYPE_NAMES,
  type VehicleDetails,
  formatAge,
  formatDate,
  formatDateTime,
} from "./types";
import { guideForMissing } from "@/features/help/guides";
import { HowToFix } from "@/features/help/help-panel";
import { RichText } from "./rich-text";

/**
 * The selected request, beside the list (ui-guide.md, Service requests > Rest of the
 * screen): heading, sender, why this stopped, the conversation, the AI draft and the
 * actions (as SR-1044 in the mockup). "Review" opens the review screen for the request type
 * (Approve allocation, Review change). The AI's reading, free space, relabel and history
 * are under "More about this request".
 */

type Props = {
  tenantId: string;
  requestId: string;
  /**
   * What the list last saw of this request (status, messages, AI); the request loads again
   * when it changes, so a new email or a reply sent automatically shows by itself (DC-74).
   */
  version?: string | null;
  /** Called after a change, so the list and counts reload. */
  onChanged: () => void;
  /** Open the review screen for this request. */
  onReview: () => void;
};

type Changed = (next: RequestDetail) => void;

/** The review screen each request type opens, and its button (ui-guide.md, actions). */
export const REVIEWS: Partial<Record<RequestType, string>> = {
  change_vehicle: "Review change",
  adjust_space: "Review change",
  cancel_space: "Review change",
};

type Composer = null | "draft" | "scratch";

/** How often an open request is checked again while the AI works on it. */
const AI_POLL_MS = 5000;
/**
 * How many more checks once the AI is done: its reply is sent automatically just after the
 * draft is saved (DC-41), so the request is checked again until it leaves "new".
 */
const AFTER_AI_CHECKS = 4;

export function RequestDetailPanel({
  tenantId,
  requestId,
  version,
  onChanged,
  onReview,
}: Props) {
  const { message } = App.useApp();
  const [detail, setDetail] = useState<RequestDetail | null>(null);
  const [composer, setComposer] = useState<Composer>(null);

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

  // The list saw this request change (a new email, a reply sent, a new status): load it again.
  const seenVersion = useRef(version);
  useEffect(() => {
    const before = seenVersion.current;
    if (version === before) return;
    seenVersion.current = version;
    // Not when the list first arrives: the request has just loaded.
    if (before && version) void load();
  }, [version, load]);

  // While the AI works on the request, check back until it is done, then refresh the queue.
  // Once it is done, a few more checks catch the reply sent automatically (DC-41).
  const pending = detail?.ai_pending ?? null;
  const wasPending = useRef(false);
  const afterAi = useRef(0);
  useEffect(() => {
    if (!detail) return;
    if (!pending) {
      if (wasPending.current) {
        onChanged();
        afterAi.current = AFTER_AI_CHECKS;
      }
      wasPending.current = false;
      if (afterAi.current <= 0 || detail.status !== "new") {
        afterAi.current = 0;
        return;
      }
      afterAi.current -= 1;
    } else {
      wasPending.current = true;
    }
    const timer = setTimeout(() => void load(), AI_POLL_MS);
    return () => clearTimeout(timer);
  }, [pending, detail, load, onChanged]);

  if (!detail) return <Spin />;

  const changed: Changed = (next) => {
    setDetail(next);
    onChanged();
  };
  const latestIn =
    [...detail.messages].reverse().find((m) => m.direction === "in") ?? null;
  const lastActivity = detail.messages.at(-1)?.received_at ?? detail.created_at;
  const current = detail.drafts.find((d) => d.status === "current") ?? null;

  return (
    <>
      <div className="sr-dh">
        <h2>#{detail.request_number}</h2>
        <span className="sr-lab">Status</span>
        <StatusChip status={detail.status} />
        {detail.overdue && (
          <span
            title={
              detail.waiting_on_staff_since
                ? `No staff action since ${formatDateTime(detail.waiting_on_staff_since)}; two reminders sent`
                : "Two reminders sent"
            }
          >
            <OverdueChip />
          </span>
        )}
        {detail.ai_pending && <AiCheckingChip pending={detail.ai_pending} />}
        {detail.assigned_group === "accounting" && (
          <span
            title={
              detail.assigned_at
                ? `Assigned to accounting ${formatDateTime(detail.assigned_at)}`
                : "Assigned to accounting"
            }
          >
            <AccountingChip />
          </span>
        )}
        <span className="sr-lab">Type</span>
        <TypeChip type={detail.type} />
        {detail.type_source === "staff" && (
          <span className="sr-note">set by staff</span>
        )}
        <span className="sr-grow" />
        <span className="sr-note" title={formatDateTime(lastActivity)}>
          {formatAge(lastActivity)}
        </span>
      </div>
      <p className="sr-sender">
        {detail.company_name ?? "Not matched to a member"} ·{" "}
        {latestIn?.sender_name
          ? `${latestIn.sender_name} <${detail.sender_external_id}>`
          : detail.sender_external_id}
      </p>

      {detail.ai_pending && (
        <div className="sr-ai-busy" role="status">
          <Spin size="small" />
          <span>
            <b>The AI is checking this request.</b>{" "}
            {AI_PENDING_TEXT[detail.ai_pending]} This page updates by itself.
          </span>
        </div>
      )}
      {detail.stall && (
        <StallPanel tenantId={tenantId} detail={detail} onChanged={changed} />
      )}
      {detail.assigned_group === "accounting" && (
        <div className="ap-banner ap-amber" role="status">
          With accounting: the holding reply was sent and accounting were
          emailed. They set the outcome on the{" "}
          <Link href={`/requests/fee-check?request=${detail.id}`}>
            Fee check
          </Link>
          .
        </div>
      )}
      {!detail.assigned_group && detail.handback_note && (
        <div className="ap-banner" role="status">
          <b>Back from accounting.</b> {detail.handback_note}
        </div>
      )}
      <ApprovedPanel detail={detail} />
      <WaitlistPanel detail={detail} />
      <WithdrawnPanel tenantId={tenantId} detail={detail} onChanged={changed} />
      <HoldPanel tenantId={tenantId} detail={detail} onChanged={changed} />
      <AttachmentsBanner detail={detail} />

      <Conversation detail={detail} />

      <AiReadPanel detail={detail} />

      {composer ? (
        <ReplyPanel
          key={composer}
          tenantId={tenantId}
          detail={detail}
          onChanged={changed}
          scratch={composer === "scratch"}
          onClose={() => setComposer(null)}
        />
      ) : (
        current && <DraftPreview draft={current} />
      )}

      <ActionBar
        tenantId={tenantId}
        detail={detail}
        hasDraft={current !== null}
        composerOpen={composer !== null}
        onCompose={setComposer}
        onReview={onReview}
        onChanged={changed}
      />

      <details className="sr-more-request">
        <summary>More about this request: free space, type and history</summary>
        {detail.type === "new_space" && (
          <AvailabilityPanel
            tenantId={tenantId}
            detail={detail}
            onChanged={changed}
          />
        )}
        {detail.type === "change_vehicle" && (
          <VehicleChangeCard
            tenantId={tenantId}
            requestId={detail.id}
            messages={detail.messages}
            extracted={detail.extracted}
          />
        )}
        <RelabelPanel tenantId={tenantId} detail={detail} onChanged={changed} />
        <HistoryPanel detail={detail} />
      </details>
    </>
  );
}

/**
 * Every message of the request as a chat: the customer on the left, BeBee on the right, in a
 * box of fixed height that scrolls; it opens at the newest message.
 */
function Conversation({ detail }: { detail: RequestDetail }) {
  const box = useRef<HTMLOListElement>(null);
  const newest = detail.messages.at(-1)?.id;

  // Scroll to the newest message when the request opens or a message is added (a reply sent).
  useEffect(() => {
    if (box.current) box.current.scrollTop = box.current.scrollHeight;
  }, [newest]);

  return (
    <section className="sr-panel" aria-label="Conversation">
      <div className="sr-panel-head">
        <h3>Conversation ({detail.messages.length})</h3>
        <span className="sr-note">
          Customer on the left, BeBee on the right
        </span>
      </div>
      <ol ref={box} className="sr-chat" aria-live="polite">
        {detail.messages.map((m) => {
          const out = m.direction === "out";
          return (
            <li
              key={m.id}
              className={
                out ? "sr-bubble sr-bubble-out" : "sr-bubble sr-bubble-in"
              }
            >
              <span className="sr-bubble-meta">
                <b>
                  {out
                    ? m.sent_by === "system"
                      ? "BeBee · sent automatically"
                      : m.sent_by
                        ? `BeBee · ${m.sent_by}`
                      : "BeBee"
                    : (m.sender_name ?? m.sender_external_id)}
                </b>{" "}
                · {formatDateTime(m.received_at)}
              </span>
              {m.subject && (
                <span className="sr-bubble-subject">{m.subject}</span>
              )}
              <MessageText message={m} />
              <AttachmentList files={m.attachments ?? []} />
              {out && (
                <span className="sr-bubble-status">
                  {m.sent_by === "system"
                    ? m.reply_draft_id === null
                      ? "✓ Sent automatically"
                      : "✓ Sent automatically · the AI draft"
                    : m.sent_by
                      ? "✓ Sent from the app"
                      : "✓ Sent from Gmail"}
                  {m.sent_by &&
                    m.sent_by !== "system" &&
                    (m.reply_draft_id === null
                      ? " · written by staff"
                      : m.edited_from_draft
                        ? " · edited from the AI draft"
                        : " · the AI draft unchanged")}
                </span>
              )}
            </li>
          );
        })}
      </ol>
    </section>
  );
}

/**
 * The customer sent files. PNG, JPEG, CSV, Excel and PDF files are read for the vehicle
 * details (US-32), and code puts the rows in the request's details without a staff step.
 * Every other file, and a file that could not be read, keeps its name only: staff open it
 * in Gmail.
 */
function AttachmentsBanner({ detail }: { detail: RequestDetail }) {
  const read = new Set(
    (detail.attachment_scans ?? [])
      .filter((s) => s.status === "found" || s.status === "pending")
      .map((s) => `${s.message_id}:${s.attachment_index}`),
  );
  const others = detail.messages
    .filter((m) => m.direction === "in")
    .flatMap((m) =>
      (m.attachments ?? []).filter((_, i) => !read.has(`${m.id}:${i}`)),
    );
  if (others.length === 0) return null;
  return (
    <div className="ap-banner ap-amber" role="status">
      The customer sent {others.length}{" "}
      {others.length === 1 ? "other file" : "other files"} (
      {others.map((f) => f.name).join(", ")}). Please open the email in Gmail to
      see the details of the file(s).
    </div>
  );
}

function AttachmentList({ files }: { files: Attachment[] }) {
  if (files.length === 0) return null;
  return (
    <ul className="sr-files" aria-label="Attachments">
      {files.map((f, i) => (
        <li key={`${f.name}-${i}`}>
          <span aria-hidden>📎</span> {f.name}{" "}
          <span className="sr-note">· {formatSize(f.size)}</span>
        </li>
      ))}
    </ul>
  );
}

function formatSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${Math.round(bytes / 1024)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

/**
 * A message's own text. A reply's quoted earlier emails ("On ... wrote:", `>` lines) are
 * left out: they are already in the conversation above.
 */
function MessageText({
  message,
}: {
  message: RequestDetail["messages"][number];
}) {
  if (!message.has_text) return <p className="sr-faded">(No text)</p>;
  const text = message.body_new ?? message.body_text ?? "";
  // Our own emails carry bold and italic marks (DC-71); customer text is shown as written.
  return <p>{message.direction === "out" ? <RichText text={text} /> : text}</p>;
}

/** The current AI draft, read-only until staff press "Edit draft". */
function DraftPreview({ draft }: { draft: ReplyDraft }) {
  return (
    <section className="sr-panel" aria-label="Draft reply">
      <div className="sr-panel-head">
        <h3>
          Draft reply <span className="sr-ai">· written by AI, you decide</span>
        </h3>
        <span className="sr-note">
          {DRAFT_LANGUAGE_NAMES[draft.language]} ·{" "}
          {formatDateTime(draft.created_at)}
        </span>
      </div>
      <div className="sr-draft">
        <p className="sr-body">
          <RichText text={draft.body ?? ""} />
        </p>
      </div>
    </section>
  );
}

/** The actions for the request (SR-1044 in the mockup). Blocked actions say why. */
function ActionBar({
  tenantId,
  detail,
  hasDraft,
  composerOpen,
  onCompose,
  onReview,
  onChanged,
}: {
  tenantId: string;
  detail: RequestDetail;
  hasDraft: boolean;
  composerOpen: boolean;
  onCompose: (mode: Composer) => void;
  onReview: () => void;
  onChanged: Changed;
}) {
  const review = detail.type ? REVIEWS[detail.type as RequestType] : undefined;
  const closed = detail.status_group === "closed";
  return (
    <div className="sr-actionbar">
      <ReviewAndApprove detail={detail} />
      {review && !detail.stall && (
        <Button type="primary" onClick={onReview}>
          {review}
        </Button>
      )}
      {detail.type === "fee_dispute" && (
        <Link href={`/requests/fee-check?request=${detail.id}`}>
          <Button type="primary">Open fee check</Button>
        </Link>
      )}
      {hasDraft && !composerOpen && (
        <Button className="sr-btn-s" onClick={() => onCompose("draft")}>
          Edit draft
        </Button>
      )}
      {!composerOpen && (
        <Button onClick={() => onCompose("scratch")}>Reply by hand</Button>
      )}
      <Button disabled title="Forwarding a request is not built yet.">
        Forward
      </Button>
      {!closed && (
        <HandleManually
          tenantId={tenantId}
          detail={detail}
          onChanged={onChanged}
        />
      )}
      <p className="sr-note sr-actionnote">
        {closed ? (
          <>
            {STATUS_NAMES[detail.status] ?? detail.status}
            {detail.closed_at ? ` on ${formatDateTime(detail.closed_at)}` : ""}.
            {detail.status_reason === "customer_withdrew" &&
              " The customer withdrew it and was told how to ask again."}
            {/* DC-41 (one reply): approving closes the request without an email. */}
            {detail.status_reason === "approved" &&
              " Approved by staff; no email was sent (the first reply told the customer)."}{" "}
            A new customer message reopens it.
            {detail.handled_note && (
              <>
                {" "}
                <b>How it was handled:</b> {detail.handled_note}
              </>
            )}
          </>
        ) : detail.status_reason === "customer_told_before" ? (
          // DC-41 (one reply): the customer already had the reply that confirmed the
          // request, so no second automatic reply went out.
          "The customer wrote again after the confirmation. No automatic reply was sent: read their message and reply by hand if needed."
        ) : detail.status === "needs_info" ? (
          `Waiting for the customer to send ${detail.details_missing.map((f) => FIELD_NAMES[f] ?? f).join(", ") || "the details"}. Their reply is read automatically.`
        ) : detail.status === "waiting_for_reply" ? (
          "Waiting for the customer to reply. Their reply is read automatically."
        ) : detail.type === "fee_dispute" ? (
          "Open the fee check to recheck the notice and, on a mismatch, propose a correction."
        ) : (
          "Forward is not built yet."
        )}
      </p>
    </div>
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
  const { message, modal } = App.useApp();
  const [busy, setBusy] = useState<string | null>(null);
  const [addMember, setAddMember] = useState<StallAction | null>(null);
  const [blockSender, setBlockSender] = useState(false);
  const stall = detail.stall!;
  const reason =
    (detail.status_reason && stall.reasons[detail.status_reason]) || null;
  // The From name of the sender's own email (not someone else replying in the thread).
  const senderName =
    detail.messages.find(
      (m) =>
        m.direction === "in" &&
        m.sender_external_id === detail.sender_external_id &&
        m.sender_name?.trim(),
    )?.sender_name?.trim() ?? undefined;
  const deactivated = detail.deactivated_sender;
  // A deactivated company is reactivated in Directory, not from a request.
  const actions = stall.actions.filter(
    (a) =>
      a.key !== "reactivate_member" ||
      (deactivated && !deactivated.company_deactivated),
  );

  const run = (action: StallAction) => {
    if (action.key === "add_member") {
      setAddMember(action);
      return;
    }
    if (action.key === "block_sender") {
      setBlockSender(true);
      return;
    }
    if (action.key === "reactivate_member" && deactivated) {
      modal.confirm({
        title: `Reactivate ${deactivated.full_name}?`,
        content: `${deactivated.full_name} at ${deactivated.company_name} becomes an active member again, so emails from this address are recognised.`,
        okText: "Reactivate",
        cancelText: "Cancel",
        onOk: () =>
          tenantRequest(
            tenantId,
            `/v1/directory/members/${deactivated.member_id}/reactivate`,
            "POST",
          )
            .then(() => send(action))
            .catch((error) =>
              message.error(
                errorMessage(error, "Could not reactivate the member."),
              ),
            ),
      });
      return;
    }
    send(action);
  };

  const send = (action: StallAction) => {
    if (action.key === "relabel") {
      document
        .getElementById("sr-relabel")
        ?.scrollIntoView({ behavior: "smooth", block: "start" });
      return;
    }
    setBusy(action.key);
    tenantRequest<RequestDetail>(
      tenantId,
      `/v1/requests/${detail.id}${action.path}`,
      action.method,
    )
      .then((next) => {
        onChanged(next);
        if (next.status === detail.status)
          message.info("Still stopped: the cause is not fixed yet.");
        else
          message.success(
            `Continued: now ${STATUS_NAMES[next.status] ?? next.status}.`,
          );
      })
      .catch((error) =>
        message.error(errorMessage(error, "Could not continue the request.")),
      )
      .finally(() => setBusy(null));
  };

  return (
    <Panel
      label="Why this stopped"
      title={`Why this stopped: ${stall.title}`}
      className="sr-stop"
    >
      {reason && <p className="sr-reason">{reason}</p>}
      <p>{stall.guide}</p>
      {deactivated?.company_deactivated && (
        <p className="sr-note">
          This address belongs to {deactivated.full_name}, but their company{" "}
          {deactivated.company_name} is deactivated. Reactivate the company in{" "}
          <Link href="/admin/companies">Customer companies</Link> first if it
          is a customer again.
        </p>
      )}
      {actions.length > 0 && (
        <div className="sr-acts">
          {actions.map((action, i) => (
            <Button
              key={action.key}
              type={i === 0 ? "primary" : "default"}
              danger={action.key === "block_sender"}
              loading={busy === action.key}
              onClick={() => run(action)}
            >
              {action.label}
            </Button>
          ))}
        </div>
      )}
      {stall.resolved_by.length > 0 && (
        <p className="sr-note sr-mt">
          When the cause is fixed, the request continues by itself.
        </p>
      )}
      {/* Unknown sender: the Directory's Add member form with the sender filled in. Once
          saved, check the sender so the request continues straight away. */}
      <MemberModal
        tenantId={tenantId}
        open={addMember !== null}
        member={null}
        initial={{ full_name: senderName, email: detail.sender_external_id }}
        onClose={() => setAddMember(null)}
        onSaved={() => {
          if (addMember) send(addMember);
        }}
      />
      <BlockSenderModal
        tenantId={tenantId}
        detail={detail}
        open={blockSender}
        onClose={() => setBlockSender(false)}
        onChanged={onChanged}
      />
    </Panel>
  );
}

/** "Block sender" on an unknown sender (DC-82): the address or its whole domain goes on
 * the blocked list and the request closes. Nothing is sent to the sender. */
function BlockSenderModal({
  tenantId,
  detail,
  open,
  onClose,
  onChanged,
}: {
  tenantId: string;
  detail: RequestDetail;
  open: boolean;
  onClose: () => void;
  onChanged: Changed;
}) {
  const { message } = App.useApp();
  const [scope, setScope] = useState<"address" | "domain">("address");
  const [note, setNote] = useState("");
  const [saving, setSaving] = useState(false);
  const address = detail.sender_external_id.trim().toLowerCase();
  const domain = address.split("@").pop() ?? "";

  const submit = () => {
    setSaving(true);
    tenantRequest<RequestDetail>(
      tenantId,
      `/v1/requests/${detail.id}/block-sender`,
      "POST",
      { scope, note: note.trim() || null },
    )
      .then((next) => {
        onChanged(next);
        message.success(
          scope === "domain"
            ? `Blocked @${domain}. Its open requests are closed.`
            : `Blocked ${address}. Its open requests are closed.`,
        );
        onClose();
      })
      .catch((error) =>
        message.error(errorMessage(error, "Could not block the sender.")),
      )
      .finally(() => setSaving(false));
  };

  return (
    <Modal
      title="Block this sender?"
      open={open}
      okText="Block sender"
      okButtonProps={{ danger: true }}
      cancelText="Cancel"
      confirmLoading={saving}
      onOk={submit}
      onCancel={onClose}
      destroyOnHidden
    >
      <p>
        Later emails from the sender are ignored: no request, no AI reply and
        no staff email. This request and the other open requests from the
        address (or the domain) are closed as handled manually. Nothing is
        sent to the sender. Unblocking in{" "}
        <Link href="/admin/blocked-senders">Settings &gt; Blocked senders</Link>{" "}
        puts the ones from the past 30 days back in Unknown sender.
      </p>
      <Radio.Group
        value={scope}
        onChange={(e) => setScope(e.target.value)}
        style={{ display: "flex", flexDirection: "column", gap: 8 }}
      >
        <Radio value="address">
          This address only: <strong>{address}</strong>
        </Radio>
        <Radio value="domain">
          The whole domain: <strong>@{domain}</strong>
        </Radio>
      </Radio.Group>
      <Input.TextArea
        style={{ marginTop: 12 }}
        rows={2}
        maxLength={500}
        placeholder="Note (optional), for example: newsletter"
        value={note}
        onChange={(e) => setNote(e.target.value)}
      />
    </Modal>
  );
}

function DateText({ date }: { date: DateValue | null }) {
  if (!date) return <span className="sr-note">Not found</span>;
  if (date.ambiguous) {
    return (
      <>
        &ldquo;{date.text}&rdquo;{" "}
        <span className="sr-flag sr-tone-amber">
          Check: day and month could be swapped
        </span>{" "}
        <span className="sr-note">
          {date.candidates.map(formatDate).join(" or ")}
        </span>
      </>
    );
  }
  if (!date.value) {
    return (
      <>
        &ldquo;{date.text}&rdquo;{" "}
        <span className="sr-flag sr-tone-grey">Could not read the date</span>
      </>
    );
  }
  return (
    <>
      {formatDate(date.value)}{" "}
      <span className="sr-note">&ldquo;{date.text}&rdquo;</span>
      {date.source === "relative" && (
        <span className="sr-flag sr-tone-blue">
          Suggested by the AI, check it
        </span>
      )}
      {date.source === "period" && (
        <span className="sr-flag sr-tone-blue">
          Read from a part of the month: the draft asks the customer to confirm
        </span>
      )}
    </>
  );
}

/**
 * Facts the AI read, after the code checks: values not in the email were removed. Starts
 * collapsed to the summary in the customer's language; "Show all" opens the full box.
 */
export function AiReadPanel({ detail }: { detail: RequestDetail }) {
  const [open, setOpen] = useState(false);
  if (!detail.type && !detail.extracted) {
    return (
      <Panel label="What the AI read" title="What the AI read">
        <p className="sr-note">
          {detail.stall
            ? "Nothing yet: the AI reads it once the request continues."
            : "The AI has not read it yet."}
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
      extra={
        <Button
          type="link"
          size="small"
          aria-expanded={open}
          onClick={() => setOpen((o) => !o)}
        >
          {open ? "Show less" : "Show all"}
        </Button>
      }
    >
      {open ? (
        <AiReadDetails detail={detail} />
      ) : (
        <p className="sr-summary">
          {detail.summary ?? detail.summary_en ?? "No summary."}
        </p>
      )}
    </Panel>
  );
}

/** A request for several vehicles: one row each, with what it still lacks. */
function VehicleTable({
  vehicles,
  duplicates,
}: {
  vehicles: VehicleDetails[];
  duplicates: string[];
}) {
  const missing = <span className="sr-missing">✗ missing</span>;
  return (
    <table className="sr-vehicles">
      <thead>
        <tr>
          <th>#</th>
          <th>{FIELD_NAMES.vehicle_owner}</th>
          <th>Plate</th>
          <th>{FIELD_NAMES.vehicle_model}</th>
          <th>Type</th>
        </tr>
      </thead>
      <tbody>
        {vehicles.map((v, i) => (
          <tr key={i}>
            <td>{i + 1}</td>
            <td>
              {v.vehicle_owner ?? (v.owner_is_sender ? "The sender" : missing)}
            </td>
            <td>
              {v.plate ? (
                <>
                  {formatPlate(v.plate.normalized)}
                  {duplicates.includes(v.plate.normalized) && (
                    <span className="sr-flag sr-tone-amber">
                      Same plate as another vehicle
                    </span>
                  )}
                  {!v.plate.verified && (
                    <span className="sr-flag sr-tone-amber">Unverified</span>
                  )}
                </>
              ) : v.bicycle ? (
                "None (bicycle)"
              ) : (
                missing
              )}
            </td>
            <td>{v.vehicle_model ?? missing}</td>
            <td>
              {v.bicycle
                ? "Bicycle"
                : v.vehicle_type === "car"
                ? "Car"
                : v.vehicle_type === "scooter"
                  ? "Scooter"
                  : missing}
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

/** The full "What the AI read" box: summaries, facts, checklist and warnings. */
function AiReadDetails({ detail }: { detail: RequestDetail }) {
  const e = detail.extracted;
  const vehicles = e?.vehicles ?? [];
  const missing = new Set(detail.details_missing);
  const notFound = <span className="sr-note">Not found</span>;
  return (
    <>
      {detail.summary_en && <p className="sr-summary">{detail.summary_en}</p>}
      {detail.summary && detail.summary !== detail.summary_en && (
        <p className="sr-note">{detail.summary}</p>
      )}
      {e && (
        <dl className="sr-facts">
          <dt>Request type</dt>
          <dd>
            {detail.type
              ? (TYPE_NAMES[detail.type as RequestType]?.en ?? detail.type)
              : "No type yet"}
            {detail.language && (
              <span className="sr-note">
                {" "}
                · written in {detail.language.toUpperCase()}
              </span>
            )}
          </dd>
          {vehicles.length > 0 ? (
            <>
              <dt>Vehicles</dt>
              <dd>
                <VehicleTable
                  vehicles={vehicles}
                  duplicates={e.duplicate_plates ?? []}
                />
              </dd>
            </>
          ) : (
            <>
              <dt>{FIELD_NAMES.vehicle_owner}</dt>
              <dd>
                {e.vehicle_owner ??
                  (e.owner_is_sender ? "The sender" : notFound)}
              </dd>
              <dt>Plate</dt>
              <dd>
                {e.plate ? (
                  <>
                    {formatPlate(e.plate.normalized)}{" "}
                    {!e.bicycle && (
                      <span className="sr-note">
                        &ldquo;{e.plate.text}&rdquo;
                      </span>
                    )}
                    {!e.plate.verified && (
                      <span className="sr-flag sr-tone-amber">
                        Unverified: not a Vietnamese plate format
                      </span>
                    )}
                  </>
                ) : e.bicycle ? (
                  "None (bicycle)"
                ) : (
                  notFound
                )}
              </dd>
              <dt>{FIELD_NAMES.vehicle_model}</dt>
              <dd>{e.vehicle_model ?? notFound}</dd>
              <dt>{FIELD_NAMES.vehicle_type}</dt>
              <dd>
                {e.bicycle
                  ? "Bicycle"
                  : e.vehicle_type === "car"
                  ? "Car"
                  : e.vehicle_type === "scooter"
                    ? "Scooter"
                    : notFound}
              </dd>
            </>
          )}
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
              <li
                key={f}
                className={missing.has(f) ? "sr-missing" : "sr-found"}
              >
                <span aria-hidden>{missing.has(f) ? "✗" : "✓"}</span>{" "}
                {FIELD_NAMES[f] ?? f}
                <span className="sr-visually-hidden">
                  {missing.has(f) ? ": missing" : ": found"}
                </span>
                {missing.has(f) && <HowToFix guide={guideForMissing(f)} />}
              </li>
            ))}
          </ul>
        </div>
      )}
      {(e?.duplicate_plates ?? []).length > 0 && (
        <Alert
          className="sr-mt"
          type="warning"
          showIcon
          title="The same plate is written for two vehicles"
          description={
            <>
              The draft asks the customer to check each vehicle&apos;s plate. Approval waits until the plates are corrected.{" "}
              <HowToFix guideId="warn:duplicate_plates" />
            </>
          }
        />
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
        <Alert
          className="sr-mt"
          type="info"
          showIcon
          title="The AI could not tell what the customer wants."
        />
      )}
      {e && e.not_found.length > 0 && (
        <p className="sr-note sr-mt">
          Removed because the email does not contain them:{" "}
          {e.not_found.map((f) => FIELD_NAMES[f] ?? f).join(", ")}.
        </p>
      )}
    </>
  );
}

/** US-05: the free-space snapshot from code; the AI never states availability. */
export function AvailabilityPanel({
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
  // One line per requested vehicle type ("3 scooters and 2 cars" has two).
  const perType =
    detail.availability_checks?.length > 0
      ? detail.availability_checks
      : check
        ? [check]
        : [];
  const canCheck =
    detail.availability_pending === null && detail.status_group !== "closed";

  const checkAgain = () => {
    setBusy(true);
    tenantRequest<RequestDetail>(
      tenantId,
      `/v1/requests/${detail.id}/availability`,
      "POST",
    )
      .then((next) => {
        onChanged(next);
        message.success("Checked again.");
      })
      .catch((error) =>
        message.error(errorMessage(error, "Could not check for a free space.")),
      )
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
          <span className="sr-flag sr-tone-amber">
            Waiting for the vehicle type
          </span>{" "}
          Spaces are counted per vehicle type. The draft asks the customer for
          it; the check runs when they answer.
        </p>
      ) : !check ? (
        <p className="sr-note">Not checked yet.</p>
      ) : (
        <>
          {perType.map((c) => {
            const wanted = c.requested_count ?? 1;
            const tone =
              c.free_count >= wanted
                ? "sr-tone-green"
                : c.free_count > 0
                  ? "sr-tone-amber"
                  : "sr-tone-red";
            return (
              <div key={c.id} className="sr-mb">
                <p>
                  <span className={`sr-chip ${tone}`}>
                    {c.free_count > 0 ? `Free: ${c.free_count}` : "None free"}
                  </span>{" "}
                  {c.vehicle_type === "car" ? "Car" : "Scooter"} spaces from{" "}
                  {formatDate(c.start_date)}
                  {wanted > 1 && (
                    <>
                      {" "}
                      · asked for {wanted}
                      {c.free_count < wanted && " (not enough)"}
                    </>
                  )}
                  {c.start_date_source === "earliest" && (
                    <span className="sr-flag sr-tone-amber">
                      No start date read: earliest card date used
                    </span>
                  )}
                </p>
                {c.space_limit !== null && c.space_used !== null && (
                  <p className="sr-mt">
                    {c.space_used >= c.space_limit ? (
                      <span className="sr-chip sr-tone-red">Lease full</span>
                    ) : (
                      <span className="sr-chip sr-tone-green">Lease OK</span>
                    )}{" "}
                    {detail.company_name ?? "The company"} uses {c.space_used}{" "}
                    of {c.space_limit}{" "}
                    {c.vehicle_type === "car" ? "car" : "scooter"} spaces its
                    lease allows
                    {c.space_used >= c.space_limit &&
                      ": no space can be approved."}
                  </p>
                )}
                {c.candidates.length > 0 && (
                  <p className="sr-mt">
                    Candidates:{" "}
                    {c.candidates
                      .map((x) => `${x.zone_name} · ${x.number}`)
                      .join(", ")}
                  </p>
                )}
              </div>
            );
          })}
          <p className="sr-note sr-mt">
            Checked {formatDateTime(check.checked_at)}{" "}
            {AVAILABILITY_TRIGGER_NAMES[check.trigger]}. A snapshot: approval
            checks again.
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
  hold_failed:
    "A space was taken while the AI was writing, so the spaces could not be held.",
};

type Outcome = "waiting_for_reply" | "sent";

/** A fresh idempotency key: one per editor, so a double click or a retry sends one email. */
const newKey = () => crypto.randomUUID();

/**
 * US-17: the reply. Starts from the AI draft (US-04, US-06); staff edit it or write their own,
 * choose whether it expects an answer, and send it from the parking mailbox in the same thread.
 */
export function ReplyPanel({
  tenantId,
  detail,
  onChanged,
  scratch = false,
  onClose,
}: {
  tenantId: string;
  detail: RequestDetail;
  onChanged: Changed;
  /** Open with an empty editor ("Reply by hand") instead of the AI draft. */
  scratch?: boolean;
  /** Show a Close button; also called after a reply is sent. */
  onClose?: () => void;
}) {
  const { message, modal } = App.useApp();
  const [busy, setBusy] = useState(false);
  const current = detail.drafts.find((d) => d.status === "current") ?? null;
  const newest = detail.drafts[0] ?? null;
  const failedLast = newest !== null && newest.status === "failed";
  const earlier = detail.drafts.filter((d) => d.status !== "current");
  const canDraft = detail.type !== null && DRAFTABLE.includes(detail.status);
  const latestIn =
    [...detail.messages].reverse().find((m) => m.direction === "in") ?? null;
  if (!latestIn) return null;

  const run = (path: string, body: unknown, done: string) => {
    setBusy(true);
    tenantRequest<RequestDetail>(
      tenantId,
      `/v1/requests/${detail.id}/${path}`,
      "POST",
      body,
    )
      .then((next) => {
        onChanged(next);
        if (next.drafts[0]?.status === "failed")
          message.warning("The AI could not write the draft.");
        else message.success(done);
      })
      .catch((error) =>
        message.error(errorMessage(error, "Could not write the draft.")),
      )
      .finally(() => setBusy(false));
  };

  const switchTo = (language: DraftLanguage) =>
    modal.confirm({
      title: `Write the draft in ${DRAFT_LANGUAGE_NAMES[language]}?`,
      content:
        "The AI writes the draft again in this language. Your edits are replaced; the current text is kept in the draft history.",
      okText: "Switch language",
      onOk: () =>
        run(
          "draft/language",
          { language },
          "Draft written in the new language.",
        ),
    });

  const draftAgain = () =>
    modal.confirm({
      title: "Draft the reply again?",
      content:
        "The AI writes a new draft in the language of the customer's latest email. Your edits are replaced; the current text is kept in the draft history.",
      okText: "Draft again",
      onOk: () => run("draft", undefined, "New draft written."),
    });

  return (
    <Panel
      label="Reply"
      title={
        <>
          Reply{" "}
          {current && (
            <span className="sr-ai">
              · starts from the AI draft, you decide
            </span>
          )}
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
              {DRAFT_FAILURES[newest.reason ?? ""] ??
                "The AI could not write the draft."}{" "}
              {current
                ? "The draft below is still the current one."
                : "Write the reply yourself or try again."}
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
      {/* A new AI draft (drafted again, another language, a customer reply) starts a new editor. */}
      <ReplyEditor
        key={current?.id ?? "scratch"}
        tenantId={tenantId}
        detail={detail}
        draft={current}
        scratch={scratch}
        to={latestIn.sender_external_id}
        subject={latestIn.subject}
        onChanged={onChanged}
        onClose={onClose}
      />
      {earlier.length > 0 && <DraftHistory drafts={earlier} />}
    </Panel>
  );
}

function ReplyEditor({
  tenantId,
  detail,
  draft,
  scratch,
  to,
  subject,
  onChanged,
  onClose,
}: {
  tenantId: string;
  detail: RequestDetail;
  draft: ReplyDraft | null;
  scratch: boolean;
  to: string;
  subject: string | null;
  onChanged: Changed;
  onClose?: () => void;
}) {
  const { message, modal } = App.useApp();
  const [text, setText] = useState(scratch ? "" : (draft?.body ?? ""));
  const [fromDraft, setFromDraft] = useState(!scratch && draft !== null);
  const [outcome, setOutcome] = useState<Outcome>("waiting_for_reply");
  const [sending, setSending] = useState(false);
  const key = useRef(newKey());
  const asks =
    fromDraft && draft !== null && ASK_INSTRUCTIONS.includes(draft.instruction);
  const edited =
    fromDraft && draft !== null && text.trim() !== (draft.body ?? "").trim();
  const missingNames = detail.details_missing
    .map((f) => FIELD_NAMES[f] ?? f)
    .join(", ");
  const blocked = !text.trim() ? "Write the reply first." : null;
  const cleanSubject = (subject ?? "").replace(/^\s*(re|tl|aw)\s*:\s*/i, "");

  const send = () =>
    modal.confirm({
      title: `Send this reply to ${to}?`,
      content:
        "It goes out from the parking mailbox, in the same email thread as the customer's email. A sent email cannot be taken back.",
      okText: "Send reply",
      // Returning the call keeps the dialog busy until it ends, so it cannot be sent twice.
      onOk: () => {
        setSending(true);
        return tenantRequest<RequestDetail>(
          tenantId,
          `/v1/requests/${detail.id}/reply`,
          "POST",
          {
            body: text,
            outcome,
            idempotency_key: key.current,
            draft_id: fromDraft && draft ? draft.id : null,
          },
        )
          .then((next) => {
            key.current = newKey();
            onChanged(next);
            onClose?.();
            message.success(
              `Reply sent: it is in the conversation. The request is now ${STATUS_NAMES[next.status] ?? next.status}.`,
            );
          })
          .catch((error) =>
            message.error(errorMessage(error, "The reply was not sent.")),
          )
          .finally(() => setSending(false));
      },
    });

  // When a mailbox cannot send from the app, staff may send the question themselves (US-06).
  const markSentOutside = () =>
    modal.confirm({
      title: "Did you send this question outside the app?",
      content: "The request then shows Needs info until the customer replies.",
      okText: "Yes, it was sent",
      onOk: () =>
        tenantRequest<RequestDetail>(
          tenantId,
          `/v1/requests/${detail.id}/details-requested`,
          "POST",
        )
          .then((next) => {
            onChanged(next);
            message.success("Waiting for the customer's details.");
          })
          .catch((error) =>
            message.error(errorMessage(error, "Could not mark it as sent.")),
          ),
    });

  return (
    <div className="sr-editor">
      <p className="sr-note">
        To <b>{to}</b> · Re: {cleanSubject}
        {draft && fromDraft && (
          <>
            {" "}
            · {DRAFT_LANGUAGE_NAMES[draft.language]} draft,{" "}
            {DRAFT_TRIGGER_NAMES[draft.trigger].toLowerCase()}{" "}
            {formatDateTime(draft.created_at)}
          </>
        )}
      </p>
      <Input.TextArea
        aria-label="Reply text"
        value={text}
        onChange={(e) => setText(e.target.value)}
        autoSize={{ minRows: 6, maxRows: 18 }}
        maxLength={20000}
        placeholder="Write the reply to the customer."
        disabled={sending}
      />
      <p className="sr-note sr-mt">
        {draft && fromDraft
          ? edited
            ? "Edited from the AI draft. Check any plates, dates and amounts you changed."
            : "The AI draft as written: plates, dates and numbers come from the request data."
          : "Written by you."}{" "}
        {draft && fromDraft ? (
          <button
            type="button"
            className="sr-link"
            onClick={() => {
              setText("");
              setFromDraft(false);
            }}
          >
            Write from scratch instead
          </button>
        ) : (
          draft && (
            <button
              type="button"
              className="sr-link"
              onClick={() => {
                setText(draft.body ?? "");
                setFromDraft(true);
              }}
            >
              Start from the AI draft again
            </button>
          )
        )}
      </p>
      <fieldset className="sr-outcome">
        <legend>After sending</legend>
        <Radio.Group
          value={outcome}
          onChange={(e) => setOutcome(e.target.value)}
          options={[
            {
              value: "waiting_for_reply",
              label: asks
                ? `It asks for details: wait in Needs info${missingNames ? ` (${missingNames})` : ""}`
                : "It expects an answer: wait for the customer's reply",
            },
            { value: "sent", label: "It is final: close the request as Sent" },
          ]}
        />
      </fieldset>
      <div className="sr-acts sr-acts-tight sr-mt">
        <Button
          type="primary"
          onClick={send}
          loading={sending}
          disabled={blocked !== null}
        >
          Send reply
        </Button>
        {onClose && (
          <Button onClick={onClose} disabled={sending}>
            Close
          </Button>
        )}
        {blocked && <span className="sr-note">{blocked}</span>}
        {asks && detail.status === "ai_draft_ready" && (
          <button type="button" className="sr-link" onClick={markSentOutside}>
            I sent this question outside the app
          </button>
        )}
      </div>
    </div>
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
              {DRAFT_LANGUAGE_NAMES[d.language]} ·{" "}
              {DRAFT_TRIGGER_NAMES[d.trigger]} by {d.created_by},{" "}
              {formatDateTime(d.created_at)}
              {d.status === "failed"
                ? " · failed"
                : d.status === "sent"
                  ? " · sent"
                  : ""}
            </span>
            {d.body && <p className="sr-body sr-faded">{d.body}</p>}
          </li>
        ))}
      </ol>
    </details>
  );
}

/**
 * US-07: an AI draft ready New space request is approved on its own screen, which proposes
 * the space and card (DC-41: approving sends no email). Shown on every open New space request; when it cannot be
 * approved yet the line beside it says why (principle 6).
 */
function ReviewAndApprove({ detail }: { detail: RequestDetail }) {
  const router = useRouter();
  if (
    detail.type !== "new_space" ||
    detail.stall ||
    detail.allocations.length > 0
  )
    return null;
  // US-24: spaces held before DC-41 are approved once the customer confirms; holds placed
  // since are confirmed by code at once (one reply), so approval is open.
  const heldUnconfirmed = detail.hold !== null && !detail.hold.confirmed;
  const ready =
    !heldUnconfirmed &&
    (detail.status === "ai_draft_ready" || detail.hold?.confirmed === true) &&
    detail.details_missing.length === 0;
  const why =
    detail.details_missing.length > 0
      ? "Details are still missing: ask the customer first (reply above)."
      : heldUnconfirmed
        ? "Spaces are held: approval opens once the customer confirms."
        : detail.hold?.confirmed
          ? null
          : detail.status !== "ai_draft_ready"
        ? "The AI draft is not ready yet; you can still review the approval."
        : detail.availability?.free_count === 0
          ? "The last check found no free space; the approval checks again."
          : null;
  return (
    <>
      <Button
        type={ready ? "primary" : "default"}
        onClick={() => router.push(`/requests/approve?request=${detail.id}`)}
      >
        Review and approve
      </Button>
      {why && <span className="sr-note">{why}</span>}
    </>
  );
}

const HOLD_ANSWERS: Record<string, string> = {
  confirm: "Customer confirmed",
  decline: "Customer said no",
  unclear: "Reply does not clearly confirm",
};

/** US-31: the customer no longer wants the request. Staff confirm; code sends the
 * closing email (with the mailbox address), releases held spaces and leaves the waitlist. */
function WithdrawnPanel({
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
  if (!detail.withdrawn) return null;
  const queued = detail.waitlist.some((e) => e.position !== null);

  const close = async () => {
    // The email as it will be sent (greeting with the sender's name), read before closing.
    setBusy(true);
    let email: { subject: string; body: string } | null = null;
    try {
      email = await tenantRequest<{ subject: string; body: string }>(
        tenantId,
        `/v1/requests/${detail.id}/withdraw`,
      );
    } catch {
      email = null; // the dialog still describes it
    } finally {
      setBusy(false);
    }
    modal.confirm({
      title: "Close as withdrawn?",
      width: 640,
      content: (
        <>
          {email ? (
            <>
              <p>The customer gets this email:</p>
              <div className="sr-draft">
                {email.subject && (
                  <p>
                    <b>Subject:</b> {email.subject}
                  </p>
                )}
                <p className="sr-body">
                  <RichText text={email.body} />
                </p>
              </div>
            </>
          ) : (
            <p>
              The customer gets an email in their language: thank you for the
              request, it is now closed, and to ask again they can email the
              parking mailbox.
            </p>
          )}
          {detail.hold && (
            <p>
              The {detail.hold.spaces.length === 1 ? "space" : "spaces"} held
              for this request (
              {detail.hold.spaces.map((h) => h.space_number).join(", ")}) will
              be released.
            </p>
          )}
          {queued && <p>The request leaves the waitlist.</p>}
        </>
      ),
      okText: "Send and close",
      onOk: () => {
        setBusy(true);
        return tenantRequest<RequestDetail>(
          tenantId,
          `/v1/requests/${detail.id}/withdraw`,
          "POST",
        )
          .then((next) => {
            onChanged(next);
            message.success("Request closed. The customer was told.");
          })
          .catch((error) =>
            message.error(errorMessage(error, "Could not close the request.")),
          )
          .finally(() => setBusy(false));
      },
    });
  };

  return (
    <div className="ap-banner ap-amber" role="status">
      <b>The customer withdrew this request.</b>{" "}
      {detail.hold?.answer === "decline"
        ? "They declined the spaces held for them."
        : "The AI read their latest email as no longer wanting it."}{" "}
      No reply was sent. Check the email, then close it: the customer is
      thanked and told how to ask again.
      <div className="sr-mt">
        <Button type="primary" loading={busy} onClick={() => void close()}>
          Close as withdrawn
        </Button>
      </div>
    </div>
  );
}

/**
 * US-24 (#70): the spaces held for the request. DC-41 (one reply): code confirms a new hold
 * at once and it waits for staff, for 2 working days (DC-100): then the spaces are released
 * and staff are told. A hold from before DC-41 may still wait for the customer
 * to confirm: staff can mark a confirmation given another way. Staff can release the spaces
 * either way.
 */
function HoldPanel({
  tenantId,
  detail,
  onChanged,
}: {
  tenantId: string;
  detail: RequestDetail;
  onChanged: Changed;
}) {
  const { message, modal } = App.useApp();
  const router = useRouter();
  const [busy, setBusy] = useState<null | "confirm" | "release">(null);
  const [releasing, setReleasing] = useState(false);
  const [reason, setReason] = useState("");
  const hold = detail.hold;
  if (!hold) return null;

  const post = (
    action: "confirm" | "release",
    body: object | undefined,
    done: string,
    after?: () => void,
  ) => {
    setBusy(action);
    tenantRequest<RequestDetail>(
      tenantId,
      `/v1/requests/${detail.id}/hold/${action}`,
      "POST",
      body,
    )
      .then((next) => {
        onChanged(next);
        setReleasing(false);
        setReason("");
        message.success(done);
        after?.();
      })
      .catch((error) =>
        message.error(errorMessage(error, "Could not change the held spaces.")),
      )
      .finally(() => setBusy(null));
  };
  const confirm = () =>
    modal.confirm({
      title: "Mark the customer's confirmation?",
      content:
        "Use this when the customer confirmed another way, for example by phone. The spaces stay held and Approve allocation opens.",
      okText: "Customer confirmed",
      // Confirmed: approving is the next step, so go straight to it.
      onOk: () =>
        post("confirm", undefined, "Confirmation saved.", () =>
          router.push(`/requests/approve?request=${detail.id}`),
        ),
    });

  const spaces = hold.spaces
    .map(
      (h) =>
        `${h.vehicle_type === "car" ? "Car" : "Scooter"} ${h.zone_name} · ${h.space_number}`,
    )
    .join(", ");
  // Confirmed by code when the hold was placed (DC-41): no customer answer to show.
  const bySystem = hold.answered_by === "system";
  const answer = hold.answer && !bySystem ? HOLD_ANSWERS[hold.answer] : null;
  const by =
    hold.answered_by === "ai" ? "read by the AI" : "marked by staff";

  return (
    <section
      className={`sr-panel ${hold.confirmed ? "" : "sr-stop"}`}
      aria-label="Spaces held"
    >
      <div className="sr-panel-head">
        <h3>
          {!hold.confirmed
            ? "Spaces held until the customer confirms"
            : bySystem
              ? "Spaces held for this request"
              : "Spaces held: customer confirmed"}
        </h3>
      </div>
      <ul className="sr-checklist">
        <li>{spaces}</li>
        {hold.confirmed && bySystem ? (
          <>
            {hold.card_ready_at && (
              <li>
                Card ready at the staff room after{" "}
                {formatDateTime(hold.card_ready_at)}, as the reply told the
                customer.
              </li>
            )}
            <li>
              Held until {formatDateTime(hold.expires_at)} (2 working days).
              Approve the allocation before then; approving sends no email.
            </li>
            <li>
              Not approved by then: the spaces are released and staff get an
              email. The customer is not told. Staff are reminded at{" "}
              {formatDateTime(hold.reminder_at)}.
            </li>
          </>
        ) : hold.confirmed ? (
          <li>The hold no longer ends. Approve the allocation when ready.</li>
        ) : (
          <>
            <li>
              Released at {formatDateTime(hold.expires_at)} unless the customer
              confirms (1 working day).
            </li>
            <li>
              Friendly reminder to the customer at{" "}
              {formatDateTime(hold.reminder_at)}.
            </li>
          </>
        )}
        {answer && (
          <li>
            <span
              className={`sr-chip ${
                hold.answer === "confirm"
                  ? "sr-tone-green"
                  : hold.answer === "decline"
                    ? "sr-tone-red"
                    : "sr-tone-amber"
              }`}
            >
              {answer}
            </span>{" "}
            {by}
            {hold.answered_at && `, ${formatDateTime(hold.answered_at)}`}
          </li>
        )}
      </ul>
      {/* "Customer confirmed" only for a hold from before DC-41 still waiting for the
          customer; releasing stays open while staff review. */}
      <div className="sr-acts">
        {!hold.confirmed && (
          <Button loading={busy === "confirm"} onClick={confirm}>
            Customer confirmed
          </Button>
        )}
        <Button danger onClick={() => setReleasing(true)}>
          Release spaces
        </Button>
      </div>
      <Modal
        open={releasing}
        title="Release the held spaces"
        okText="Release spaces"
        okButtonProps={{ danger: true, disabled: !reason.trim() }}
        confirmLoading={busy === "release"}
        onOk={() =>
          post("release", { reason: reason.trim() }, "Spaces released.")
        }
        onCancel={() => setReleasing(false)}
      >
        <p>
          The spaces go to the waitlist or become free. Nothing is sent to the
          customer: tell them yourself.
        </p>
        <Input.TextArea
          aria-label="Why the spaces are released"
          placeholder="Why? For example: the customer said they no longer need them."
          value={reason}
          onChange={(e) => setReason(e.target.value)}
          autoSize={{ minRows: 2, maxRows: 5 }}
          maxLength={500}
        />
      </Modal>
    </section>
  );
}

/** The vehicles of a request for several that no allocation from it holds yet (left for
 * later on the approve screen): by plate, as the approve screen marks them approved. */
function vehiclesWaiting(detail: RequestDetail) {
  const held = new Set(detail.allocations.map((a) => normalizePlate(a.plate)));
  return (detail.extracted?.vehicles ?? [])
    .map((v, index) => ({ ...v, index }))
    .filter((v) => !v.plate || !held.has(normalizePlate(v.plate.text)));
}

/** The place in the queue of the request's entry for this plate (a vehicle left for
 * later), or null. */
function queued(detail: RequestDetail, plate: string | undefined) {
  if (!plate) return null;
  const entry = detail.waitlist.find(
    (e) => e.position != null && e.plate === normalizePlate(plate),
  );
  return entry?.position ?? null;
}

const QUEUE_NAMES = { car: "car", scooter: "scooter" } as const;

/** US-08 (DC-81): each of the request's vehicles still on the waitlist, with its place in
 * the queue of its type. */
function WaitlistPanel({ detail }: { detail: RequestDetail }) {
  const waiting = detail.waitlist.filter((e) => e.position != null);
  if (waiting.length === 0) return null;
  return (
    <section className="sr-panel" aria-label="On the waitlist">
      <div className="sr-panel-head">
        <h3>
          {waiting.length === 1
            ? "On the waitlist"
            : `${waiting.length} vehicles on the waitlist`}
        </h3>
      </div>
      <ul className="sr-checklist">
        {waiting.map((e) => (
          <li key={e.id}>
            {QUEUE_NAMES[e.vehicle_type]}{" "}
            {e.plate ? formatPlate(e.plate) : "(plate not given yet)"} · number{" "}
            {e.position} in the {QUEUE_NAMES[e.vehicle_type]} queue
            {e.request_id && e.request_id !== detail.id
              ? " · already waiting from another request"
              : ""}
          </li>
        ))}
      </ul>
      <p className="sr-note">
        A freed space is held for the first in each queue, and the customer is emailed.
      </p>
    </section>
  );
}

/** US-07: what was approved from this request. DC-41 (one reply): approving sends no
 * email; the request closes once every vehicle is approved. A request for several vehicles
 * may have some left for later: they are listed, with the way back to the approve screen. */
function ApprovedPanel({ detail }: { detail: RequestDetail }) {
  if (detail.allocations.length === 0) return null;
  const waiting = vehiclesWaiting(detail);
  // Every vehicle approved but the request still open: an approval from before DC-41
  // whose confirmation did not go through. Only closing it is left.
  const leftOpen = detail.status_group !== "closed" && waiting.length === 0;
  const total = detail.allocations.length + waiting.length;
  const approved =
    waiting.length > 0
      ? `${detail.allocations.length} of ${total} vehicles approved`
      : "Allocation approved";
  return (
    <section
      className={`sr-panel ${leftOpen ? "sr-stop" : ""}`}
      aria-label="Approved allocation"
    >
      <div className="sr-panel-head">
        <h3>{leftOpen ? `${approved}, request still open` : approved}</h3>
      </div>
      <ul className="sr-checklist">
        {detail.allocations.map((a) => (
          <li key={a.allocation_id}>
            {formatPlate(a.plate)} · space {a.space_number} ({a.zone_name}) from{" "}
            {formatDate(a.start_date)} · card {a.card_code ?? "none"}
          </li>
        ))}
      </ul>
      <p className="sr-note">No email is sent when staff approve.</p>
      {waiting.length > 0 && (
        <>
          <p className="sr-note sr-mt">Left for later, not approved yet:</p>
          <ul className="sr-checklist" aria-label="Vehicles left for later">
            {waiting.map((v) => (
              <li key={v.index}>
                Vehicle {v.index + 1} ·{" "}
                {v.plate ? formatPlate(normalizePlate(v.plate.text)) : "no plate"}
                {v.vehicle_owner ? ` · ${v.vehicle_owner}` : ""}
                {queued(detail, v.plate?.text) != null
                  ? ` · on the waitlist, number ${queued(detail, v.plate?.text)}`
                  : ""}
              </li>
            ))}
          </ul>
          <div className="sr-acts">
            <Link href={`/requests/approve?request=${detail.id}`}>
              Approve the rest
            </Link>
            <span className="sr-note">
              When a space is offered from the waitlist, or the customer sends
              what is missing.
            </span>
          </div>
        </>
      )}
      {leftOpen && (
        <div className="sr-acts">
          <Link href={`/requests/approve?request=${detail.id}`}>
            Close the request
          </Link>
          <span className="sr-note">
            The space is saved. Only closing the request is left; nothing is
            sent.
          </span>
        </div>
      )}
    </section>
  );
}

export function HandleManually({
  tenantId,
  detail,
  onChanged,
}: {
  tenantId: string;
  detail: RequestDetail;
  onChanged: Changed;
}) {
  const { message } = App.useApp();
  const [open, setOpen] = useState(false);
  const [note, setNote] = useState("");
  const [saving, setSaving] = useState(false);

  const save = () => {
    setSaving(true);
    tenantRequest<RequestDetail>(
      tenantId,
      `/v1/requests/${detail.id}/handle-manually`,
      "POST",
      {
        note: note.trim(),
      },
    )
      .then((next) => {
        onChanged(next);
        setOpen(false);
        setNote("");
        message.success("Request closed: handled manually.");
      })
      .catch((error) =>
        message.error(errorMessage(error, "Could not close the request.")),
      )
      .finally(() => setSaving(false));
  };

  return (
    <>
      <Button onClick={() => setOpen(true)}>Close request</Button>
      <Modal
        open={open}
        title="Close request"
        okText="Close request"
        onOk={save}
        confirmLoading={saving}
        okButtonProps={{ disabled: !note.trim() }}
        onCancel={() => setOpen(false)}
      >
        <p>
          For a request dealt with outside the app. Nothing is sent to the
          customer.
        </p>
        {detail.hold && (
          <p>
            The {detail.hold.spaces.length === 1 ? "space" : "spaces"} held for
            this request ({detail.hold.spaces.map((h) => h.space_number).join(", ")})
            will be released.
          </p>
        )}
        <Input.TextArea
          aria-label="How it was handled"
          placeholder="How was it handled? For example: called the customer, space confirmed by phone."
          value={note}
          onChange={(e) => setNote(e.target.value)}
          autoSize={{ minRows: 3, maxRows: 6 }}
          maxLength={1000}
        />
        {!note.trim() && <p className="sr-note sr-mt">A note is required.</p>}
      </Modal>
    </>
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
    tenantRequest<RequestDetail>(
      tenantId,
      `/v1/requests/${detail.id}/relabel`,
      "POST",
      { type, reason },
    )
      .then((next) => {
        onChanged(next);
        setType(null);
        setReason("");
        message.success(
          "Type changed. The details were read again for the new type.",
        );
      })
      .catch((error) =>
        message.error(errorMessage(error, "Could not change the type.")),
      )
      .finally(() => setBusy(false));
  };

  return (
    <section
      id="sr-relabel"
      className="sr-panel"
      aria-label="Change the request type"
    >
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
          <Button
            type="primary"
            onClick={save}
            loading={busy}
            disabled={!type || !reason.trim()}
          >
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
                {h.reason ? `${REASON_NAMES[h.reason] ?? h.reason} · ` : ""}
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
                <span
                  className={`sr-chip ${r.status === "ok" ? "sr-tone-green" : "sr-tone-red"}`}
                >
                  {r.status === "ok" ? "OK" : (r.reason ?? r.status)}
                </span>
                {AI_TRIGGERS[r.trigger]}
                {r.type && <TypeChip type={r.type} />}
              </span>
              <span className="sr-note">
                {formatDateTime(r.created_at)} · {r.model ?? "no model"} ·{" "}
                {r.prompt_version}
              </span>
            </li>
          ))}
        </ol>
      </details>
    </Panel>
  );
}
