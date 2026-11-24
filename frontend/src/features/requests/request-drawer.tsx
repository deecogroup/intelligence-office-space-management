"use client";

import {
  Alert,
  App,
  Button,
  Card,
  Descriptions,
  Drawer,
  Empty,
  Input,
  Segmented,
  Select,
  Space,
  Spin,
  Tag,
  Timeline,
  Typography,
} from "antd";
import { useCallback, useEffect, useState } from "react";
import { tenantRequest } from "@/features/dev-tenant";
import { errorMessage } from "@/lib/api";
import {
  ASK_INSTRUCTIONS,
  AVAILABILITY_TRIGGER_NAMES,
  DRAFT_LANGUAGE_NAMES,
  DRAFT_TRIGGER_NAMES,
  type DateValue,
  type DraftLanguage,
  type Extracted,
  FIELD_NAMES,
  GROUP_COLORS,
  REASON_NAMES,
  type ReplyDraft,
  type RequestDetail,
  type RequestType,
  STATUS_NAMES,
  TYPE_COLORS,
  TYPE_NAMES,
  formatDate,
  formatDateTime,
  typeName,
} from "./types";

type Props = {
  tenantId: string;
  requestId: string | null;
  onClose: () => void;
  /** Called after a change, so the list can reload. */
  onChanged: () => void;
};

export function RequestDrawer({ tenantId, requestId, onClose, onChanged }: Props) {
  const { message } = App.useApp();
  const [detail, setDetail] = useState<RequestDetail | null>(null);
  const [loading, setLoading] = useState(requestId !== null);

  const load = useCallback(
    (id: string) =>
      tenantRequest<RequestDetail>(tenantId, `/v1/requests/${id}`)
        .then(setDetail)
        .catch(() => message.error("Could not load the request."))
        .finally(() => setLoading(false)),
    [tenantId, message],
  );

  // The page remounts the drawer per request (`key`), so there is no old detail to clear.
  useEffect(() => {
    if (requestId) void load(requestId);
  }, [requestId, load]);

  const changed = (next: RequestDetail) => {
    setDetail(next);
    onChanged();
  };

  return (
    <Drawer
      open={requestId !== null}
      onClose={onClose}
      size={760}
      destroyOnHidden
      title={
        detail ? (
          <Space wrap>
            <span>Request #{detail.request_number}</span>
            <Tag color={GROUP_COLORS[detail.status_group]}>
              {STATUS_NAMES[detail.status] ?? detail.status}
            </Tag>
          </Space>
        ) : (
          "Request"
        )
      }
    >
      {loading && !detail ? (
        <Spin />
      ) : detail ? (
        <Space orientation="vertical" size="large" style={{ width: "100%" }}>
          {detail.status === "not_labelled" && (
            <NotLabelled tenantId={tenantId} detail={detail} onChanged={changed} />
          )}
          <LabelCard detail={detail} />
          <DetailsCard detail={detail} />
          {detail.type === "new_space" && (
            <AvailabilityCard tenantId={tenantId} detail={detail} onChanged={changed} />
          )}
          <DraftCard tenantId={tenantId} detail={detail} onChanged={changed} />
          <RelabelCard tenantId={tenantId} detail={detail} onChanged={changed} />
          <MessagesCard detail={detail} />
          <HistoryCard detail={detail} />
        </Space>
      ) : null}
    </Drawer>
  );
}

function NotLabelled({
  tenantId,
  detail,
  onChanged,
}: {
  tenantId: string;
  detail: RequestDetail;
  onChanged: (next: RequestDetail) => void;
}) {
  const { message } = App.useApp();
  const [busy, setBusy] = useState(false);
  const retry = () => {
    setBusy(true);
    tenantRequest<RequestDetail>(tenantId, `/v1/requests/${detail.id}/retry-label`, "POST")
      .then((next) => {
        onChanged(next);
        if (next.status === "not_labelled") message.warning("The AI still could not label it.");
        else message.success("Labelled.");
      })
      .catch((error) => message.error(errorMessage(error, "Could not retry.")))
      .finally(() => setBusy(false));
  };
  return (
    <Alert
      type="warning"
      showIcon
      title="Not labelled"
      description={
        <>
          {REASON_NAMES[detail.status_reason ?? ""] ?? "The AI could not label this request."}{" "}
          Retry, or set the type below. Nothing else happens until the request has a type.
        </>
      }
      action={
        <Button size="small" onClick={retry} loading={busy}>
          Retry
        </Button>
      }
    />
  );
}

function TypeTag({ type }: { type: string | null }) {
  if (!type) return <Tag>Not labelled</Tag>;
  return <Tag color={TYPE_COLORS[type as RequestType] ?? "default"}>{typeName(type)}</Tag>;
}

function LabelCard({ detail }: { detail: RequestDetail }) {
  const vi = detail.type ? TYPE_NAMES[detail.type as RequestType]?.vi : null;
  return (
    <Card size="small" title="What the customer wants">
      <Space orientation="vertical" style={{ width: "100%" }}>
        <Space wrap>
          <TypeTag type={detail.type} />
          {vi && <Typography.Text type="secondary">{vi}</Typography.Text>}
          {detail.type_source && (
            <Tag variant="filled">{detail.type_source === "staff" ? "Set by staff" : "AI"}</Tag>
          )}
          {detail.language && (
            <Tag variant="filled">Language: {detail.language.toUpperCase()}</Tag>
          )}
        </Space>
        {detail.summary_en && <Typography.Text strong>{detail.summary_en}</Typography.Text>}
        {detail.summary && detail.summary !== detail.summary_en && (
          <Typography.Text type="secondary">{detail.summary}</Typography.Text>
        )}
        {!detail.summary && !detail.type && (
          <Typography.Text type="secondary">No AI result yet.</Typography.Text>
        )}
      </Space>
    </Card>
  );
}

function DateText({ date }: { date: DateValue | null }) {
  if (!date) return <Typography.Text type="secondary">Not found</Typography.Text>;
  if (date.ambiguous) {
    return (
      <Space wrap size="small">
        <span>&ldquo;{date.text}&rdquo;</span>
        <Tag color="orange">Check: day and month could be swapped</Tag>
        <Typography.Text type="secondary">
          {date.candidates.map(formatDate).join(" or ")}
        </Typography.Text>
      </Space>
    );
  }
  if (!date.value) {
    return (
      <Space size="small">
        <span>&ldquo;{date.text}&rdquo;</span>
        <Tag>Could not read the date</Tag>
      </Space>
    );
  }
  return (
    <Space wrap size="small">
      <span>{formatDate(date.value)}</span>
      <Typography.Text type="secondary">&ldquo;{date.text}&rdquo;</Typography.Text>
      {date.source === "relative" && <Tag color="blue">Suggested by the AI, check it</Tag>}
    </Space>
  );
}

/** US-06: each template detail the type needs, found or still to ask for. */
function DetailsChecklist({ detail }: { detail: RequestDetail }) {
  if (detail.details_required.length === 0) return null;
  const missing = new Set(detail.details_missing);
  return (
    <Space orientation="vertical" size={4} style={{ width: "100%" }}>
      <Typography.Text>
        {missing.size === 0
          ? "Every detail this type needs is here."
          : `Still needed from the customer (${missing.size} of ${detail.details_required.length}):`}
      </Typography.Text>
      <Space wrap size="small">
        {detail.details_required.map((f) =>
          missing.has(f) ? (
            <Tag key={f} color="red">
              ✗ {FIELD_NAMES[f] ?? f}
            </Tag>
          ) : (
            <Tag key={f} color="green">
              ✓ {FIELD_NAMES[f] ?? f}
            </Tag>
          ),
        )}
      </Space>
    </Space>
  );
}

function DetailsCard({ detail }: { detail: RequestDetail }) {
  const extracted: Extracted | null = detail.extracted;
  const notFound = <Typography.Text type="secondary">Not found</Typography.Text>;
  const quoted = (value: string | null) => (value ? <span>{value}</span> : notFound);
  return (
    <Card size="small" title="Details found in the email">
      {!extracted ? (
        <Space orientation="vertical" style={{ width: "100%" }}>
          <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="No details yet." />
          <DetailsChecklist detail={detail} />
        </Space>
      ) : (
        <Space orientation="vertical" style={{ width: "100%" }}>
          <DetailsChecklist detail={detail} />
          {extracted.start_date_too_soon && (
            <Alert
              type="warning"
              showIcon
              title="Start date too soon"
              description="BeBee needs at least a day before the start date to register the card. The date is the customer's; agree a new one with them if needed."
            />
          )}
          <Descriptions size="small" column={1} bordered>
            <Descriptions.Item label={FIELD_NAMES.vehicle_owner}>
              {quoted(extracted.vehicle_owner)}
            </Descriptions.Item>
            <Descriptions.Item label="Plate">
              {extracted.plate ? (
                <Space wrap size="small">
                  <span>{extracted.plate.normalized}</span>
                  <Typography.Text type="secondary">
                    &ldquo;{extracted.plate.text}&rdquo;
                  </Typography.Text>
                  {!extracted.plate.verified && (
                    <Tag color="orange">Unverified: not a Vietnamese plate format</Tag>
                  )}
                </Space>
              ) : (
                notFound
              )}
            </Descriptions.Item>
            <Descriptions.Item label={FIELD_NAMES.vehicle_model}>
              {quoted(extracted.vehicle_model)}
            </Descriptions.Item>
            <Descriptions.Item label={FIELD_NAMES.vehicle_type}>
              {extracted.vehicle_type === "car"
                ? "Car"
                : extracted.vehicle_type === "scooter"
                  ? "Scooter"
                  : notFound}
            </Descriptions.Item>
            <Descriptions.Item label="Start date">
              <DateText date={extracted.start_date} />
            </Descriptions.Item>
            <Descriptions.Item label="End date">
              <DateText date={extracted.end_date} />
            </Descriptions.Item>
            <Descriptions.Item label="Notice number">
              {extracted.notice_number ?? notFound}
            </Descriptions.Item>
          </Descriptions>
          {extracted.unclear && (
            <Alert type="info" showIcon title="The AI could not tell what the customer wants." />
          )}
          {extracted.not_found.length > 0 && (
            <Typography.Text type="secondary">
              Removed because the email does not contain them:{" "}
              {extracted.not_found.map((f) => FIELD_NAMES[f] ?? f).join(", ")}.
            </Typography.Text>
          )}
        </Space>
      )}
    </Card>
  );
}

const CLOSED_GROUP = "closed";

function AvailabilityCard({
  tenantId,
  detail,
  onChanged,
}: {
  tenantId: string;
  detail: RequestDetail;
  onChanged: (next: RequestDetail) => void;
}) {
  const { message } = App.useApp();
  const [busy, setBusy] = useState(false);
  const check = detail.availability;
  const canCheck = detail.availability_pending === null && detail.status_group !== CLOSED_GROUP;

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
    <Card
      size="small"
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
        <Alert
          type="warning"
          showIcon
          title="Waiting for the vehicle type"
          description="Spaces are counted per vehicle type (car or scooter). The draft asks the customer for it; the check runs when they answer."
        />
      ) : !check ? (
        <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="Not checked yet." />
      ) : (
        <Space orientation="vertical" style={{ width: "100%" }}>
          <Space wrap>
            {check.free_count > 0 ? (
              <Tag color="green">Free: {check.free_count}</Tag>
            ) : (
              <Tag color="red">None free</Tag>
            )}
            <Typography.Text>
              {check.vehicle_type === "car" ? "Car" : "Scooter"} spaces from{" "}
              {formatDate(check.start_date)}
            </Typography.Text>
            {check.start_date_source === "earliest" && (
              <Tag color="orange">No start date read: earliest card date used</Tag>
            )}
          </Space>
          {check.candidates.length > 0 && (
            <Space wrap size="small">
              <Typography.Text>Candidates:</Typography.Text>
              {check.candidates.map((c) => (
                <Tag key={c.space_id}>
                  {c.zone_name} · {c.number}
                </Tag>
              ))}
            </Space>
          )}
          <Typography.Text type="secondary">
            Checked {formatDateTime(check.checked_at)} {AVAILABILITY_TRIGGER_NAMES[check.trigger]}.
            A snapshot: approval checks again.
          </Typography.Text>
        </Space>
      )}
    </Card>
  );
}

function RelabelCard({
  tenantId,
  detail,
  onChanged,
}: {
  tenantId: string;
  detail: RequestDetail;
  onChanged: (next: RequestDetail) => void;
}) {
  const { message } = App.useApp();
  const [type, setType] = useState<RequestType | null>(null);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);

  const save = () => {
    if (!type) return;
    setBusy(true);
    tenantRequest<RequestDetail>(tenantId, `/v1/requests/${detail.id}/relabel`, "POST", {
      type,
      reason,
    })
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
    <Card size="small" title={detail.type ? "Change the type" : "Set the type"}>
      <Space orientation="vertical" style={{ width: "100%" }}>
        <Select<RequestType>
          placeholder="New type"
          value={type}
          onChange={setType}
          style={{ width: "100%" }}
          options={(Object.keys(TYPE_NAMES) as RequestType[])
            .filter((t) => t !== detail.type)
            .map((t) => ({ value: t, label: `${TYPE_NAMES[t].en} · ${TYPE_NAMES[t].vi}` }))}
        />
        <Input.TextArea
          placeholder="Why? For example: the customer asks about a fee, not a new space."
          value={reason}
          onChange={(e) => setReason(e.target.value)}
          maxLength={500}
          autoSize={{ minRows: 2, maxRows: 4 }}
        />
        <Space>
          <Button type="primary" onClick={save} loading={busy} disabled={!type || !reason.trim()}>
            Save
          </Button>
          <Typography.Text type="secondary">
            The change is logged and added to the AI test set for review.
          </Typography.Text>
        </Space>
        {detail.corrections.length > 0 && (
          <Timeline
            style={{ marginTop: 12 }}
            items={detail.corrections.map((c) => ({
              content: (
                <Space orientation="vertical" size={0}>
                  <Space wrap size="small">
                    <TypeTag type={c.from_type} />→<TypeTag type={c.to_type} />
                  </Space>
                  <Typography.Text>{c.reason}</Typography.Text>
                  <Typography.Text type="secondary">
                    {c.created_by}, {formatDateTime(c.created_at)}
                    {c.from_source === "ai" ? " · corrected the AI" : ""}
                  </Typography.Text>
                </Space>
              ),
            }))}
          />
        )}
      </Space>
    </Card>
  );
}

function MessagesCard({ detail }: { detail: RequestDetail }) {
  return (
    <Card size="small" title={`Messages (${detail.messages.length})`}>
      <Space orientation="vertical" style={{ width: "100%" }} size="middle">
        {detail.messages.map((m) => (
          <div key={m.id}>
            <Space wrap size="small">
              <Tag>{m.direction === "in" ? "Customer" : "BeBee"}</Tag>
              <Typography.Text strong>{m.sender_name ?? m.sender_external_id}</Typography.Text>
              <Typography.Text type="secondary">{formatDateTime(m.received_at)}</Typography.Text>
            </Space>
            {m.subject && <div>{m.subject}</div>}
            <Typography.Paragraph
              style={{ whiteSpace: "pre-wrap", marginBottom: 0 }}
              type={m.has_text ? undefined : "secondary"}
              ellipsis={{ rows: 8, expandable: true, symbol: "more" }}
            >
              {m.has_text ? m.body_text : "(No text)"}
            </Typography.Paragraph>
          </div>
        ))}
      </Space>
    </Card>
  );
}

function HistoryCard({ detail }: { detail: RequestDetail }) {
  return (
    <Card size="small" title="AI runs">
      {detail.ai_results.length === 0 ? (
        <Typography.Text type="secondary">None.</Typography.Text>
      ) : (
        <Space orientation="vertical" style={{ width: "100%" }}>
          {detail.ai_results.map((r) => (
            <Space key={r.id} wrap size="small">
              <Tag color={r.status === "ok" ? "green" : "red"}>
                {r.status === "ok" ? "OK" : (r.reason ?? r.status)}
              </Tag>
              <span>
                {
                  {
                    ingest: "On arrival",
                    retry: "Retry",
                    relabel: "After relabel",
                    reply: "Customer replied",
                  }[r.trigger]
                }
              </span>
              {r.type && <TypeTag type={r.type} />}
              <Typography.Text type="secondary">
                {formatDateTime(r.created_at)} · {r.model ?? "no model"} · {r.prompt_version}
              </Typography.Text>
            </Space>
          ))}
        </Space>
      )}
    </Card>
  );
}

/** Statuses in which a reply can be drafted; the stall statuses get no AI draft. */
const DRAFTABLE = ["new", "needs_review", "ai_draft_ready"];

const DRAFT_FAILURES: Record<string, string> = {
  ai_timeout: "The AI did not answer in time.",
  ai_invalid: "The AI wrote a draft that could not be used.",
  request_changed: "The request changed while the AI was writing.",
};

function DraftCard({
  tenantId,
  detail,
  onChanged,
}: {
  tenantId: string;
  detail: RequestDetail;
  onChanged: (next: RequestDetail) => void;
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

  const switchTo = (language: DraftLanguage) => {
    modal.confirm({
      title: `Write the draft in ${DRAFT_LANGUAGE_NAMES[language]}?`,
      content:
        "The AI writes the draft again in this language. The current text is kept in the draft history.",
      okText: "Switch language",
      onOk: () => run("draft/language", { language }, "Draft written in the new language."),
    });
  };

  // Until the reply editor (US-17) sends it, staff send the question themselves and mark it.
  const markSent = () => {
    modal.confirm({
      title: "Mark the question as sent?",
      content:
        "Send the draft to the customer first. The request then shows Needs info until the customer replies.",
      okText: "Question sent",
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
          .catch((error) => message.error(errorMessage(error, "Could not mark it as sent."))),
    });
  };

  const draftAgain = () => {
    modal.confirm({
      title: "Draft the reply again?",
      content:
        "The AI writes a new draft in the language of the customer's latest email. The current text is kept in the draft history.",
      okText: "Draft again",
      onOk: () => run("draft", undefined, "New draft written."),
    });
  };

  return (
    <Card
      size="small"
      title="Reply draft"
      extra={
        canDraft && (
          <Space wrap>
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
          </Space>
        )
      }
    >
      <Space orientation="vertical" style={{ width: "100%" }}>
        {failedLast && (
          <Alert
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
        {detail.status === "needs_info" && (
          <Alert
            type="info"
            showIcon
            title="Needs info: waiting for the customer"
            description={
              missingNames
                ? `Asked for: ${missingNames}. Their reply is read automatically and the next draft is written.`
                : "Their reply is read automatically and the next draft is written."
            }
          />
        )}
        {canMarkSent && (
          <Alert
            type="warning"
            showIcon
            title={`This draft asks the customer for: ${missingNames || "details"}`}
            description="Check it, send it, then mark it as sent so the request waits in Needs info."
            action={
              <Button size="small" type="primary" onClick={markSent}>
                Question sent
              </Button>
            }
          />
        )}
        {current?.language_note === "language_not_supported" && (
          <Alert
            type="info"
            showIcon
            title="The customer wrote in a language other than Vietnamese or English."
            description="The draft is in English. Check the customer can read it before sending."
          />
        )}
        {current ? (
          <DraftText draft={current} />
        ) : (
          !failedLast && (
            <Typography.Text type="secondary">
              {canDraft
                ? "No draft yet."
                : "No AI draft: the request needs a type and must be with staff."}
            </Typography.Text>
          )
        )}
        {current && (
          <Typography.Text type="secondary">
            Plates, dates and numbers are filled in from the request data, not written by the
            AI. Sending comes with the reply editor (US-17).
          </Typography.Text>
        )}
        {earlier.length > 0 && <DraftHistory drafts={earlier} />}
      </Space>
    </Card>
  );
}

function DraftText({ draft }: { draft: ReplyDraft }) {
  return (
    <div>
      <Space wrap size="small">
        <Tag color="blue">{DRAFT_LANGUAGE_NAMES[draft.language]}</Tag>
        <Typography.Text type="secondary">
          {DRAFT_TRIGGER_NAMES[draft.trigger]}, {formatDateTime(draft.created_at)}
        </Typography.Text>
      </Space>
      {draft.subject && <div style={{ marginTop: 8 }}>{draft.subject}</div>}
      <Typography.Paragraph style={{ whiteSpace: "pre-wrap", marginBottom: 0, marginTop: 8 }}>
        {draft.body}
      </Typography.Paragraph>
    </div>
  );
}

function DraftHistory({ drafts }: { drafts: ReplyDraft[] }) {
  return (
    <Timeline
      style={{ marginTop: 12 }}
      items={drafts.map((d) => ({
        color: d.status === "failed" ? "red" : "gray",
        content: (
          <Space orientation="vertical" size={0} style={{ width: "100%" }}>
            <Space wrap size="small">
              <Tag>{DRAFT_LANGUAGE_NAMES[d.language]}</Tag>
              <Typography.Text type="secondary">
                {DRAFT_TRIGGER_NAMES[d.trigger]} by {d.created_by},{" "}
                {formatDateTime(d.created_at)}
                {d.status === "failed" ? " · failed" : ""}
              </Typography.Text>
            </Space>
            {d.body && (
              <Typography.Paragraph
                type="secondary"
                style={{ whiteSpace: "pre-wrap", marginBottom: 0 }}
                ellipsis={{ rows: 3, expandable: true, symbol: "more" }}
              >
                {d.body}
              </Typography.Paragraph>
            )}
          </Space>
        ),
      }))}
    />
  );
}
