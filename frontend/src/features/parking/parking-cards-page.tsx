"use client";

import { formatPlate } from "@/lib/plate";
import { Alert, App, Button, Empty, Form, Input, Modal, Select, Table, Tabs, Typography } from "antd";
import type { TableColumnsType } from "antd";
import { useSearchParams } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import { ListCard, SectionHeader, StatTile } from "@/components/ops";
import { tenantRequest, useDevTenant } from "@/features/dev-tenant";
import { errorMessage } from "@/lib/api";
import { ReplaceCardModal } from "./card-replacement";
import {
  CARD_ACTIONS,
  CARD_STATUSES,
  CARD_STATUS_STYLES,
  REPLACEABLE_STATUSES,
  type CardBulkResult,
  type CardDetail,
  type CardStatus,
  type ParkingCard,
  vehicleTypeName,
  formatDate,
  formatDateTime,
} from "./types";

/** A staff status change offered for a card in its current status (backend CARD_TRANSITIONS). */
type StatusAction = { to: CardStatus; label: string; reasonRequired: boolean; primary?: boolean };

const LOCK: StatusAction = { to: "locked", label: "Lock card", reasonRequired: true, primary: true };
const UNLOCK: StatusAction = { to: "active", label: "Unlock card", reasonRequired: true, primary: true };
const LOST: StatusAction = { to: "lost", label: "Report lost", reasonRequired: false };
const DAMAGED: StatusAction = { to: "damaged", label: "Report damaged", reasonRequired: false };
const RETIRE: StatusAction = { to: "retired", label: "Retire", reasonRequired: false };
const TO_STOCK: StatusAction = { to: "in_stock", label: "Return to stock", reasonRequired: false };

const ACTIONS: Record<CardStatus, StatusAction[]> = {
  in_stock: [RETIRE],
  active: [LOCK, LOST, DAMAGED],
  locked: [UNLOCK, TO_STOCK, RETIRE, LOST, DAMAGED],
  lost: [RETIRE],
  damaged: [RETIRE],
  retired: [],
};

export function CardStatusChip({ status }: { status: CardStatus }) {
  const { label, background, color } = CARD_STATUS_STYLES[status];
  return (
    <span className="card-chip" style={{ background, color }}>
      {label}
    </span>
  );
}

function holder(card: ParkingCard) {
  if (card.company_name) return card.company_name;
  return card.status === "in_stock" ? "In stock" : "Not held";
}

const COLUMNS: TableColumnsType<ParkingCard> = [
  {
    title: "Card no.",
    dataIndex: "code",
    width: 110,
    render: (code: string) => <strong className="card-code">{code}</strong>,
  },
  {
    title: "Type",
    dataIndex: "vehicle_type",
    width: 100,
    render: (type: ParkingCard["vehicle_type"], card) => (type ? vehicleTypeName(type, card.plate) : "—"),
  },
  {
    title: "Held by",
    key: "holder",
    render: (_, card) => (
      <>
        {holder(card)}
        {card.member_name && <div className="ops-note">{card.member_name}</div>}
      </>
    ),
  },
  { title: "Vehicle", dataIndex: "plate", width: 140, render: (plate: string | null) => formatPlate(plate) ?? "None" },
  {
    title: "Status",
    dataIndex: "status",
    width: 110,
    render: (status: CardStatus) => <CardStatusChip status={status} />,
  },
];

function historyLine(event: CardDetail["history"][number]) {
  // The reason already says it, e.g. "Replaced by card 0010 (chip fault)".
  if (event.action === "replace" && event.reason) return event.reason;
  const parts = [CARD_ACTIONS[event.action] ?? event.action];
  if (event.action === "issue" && (event.company_name || event.plate)) {
    parts[0] += ` to ${[event.company_name, formatPlate(event.plate)].filter(Boolean).join(" · ")}`;
  }
  if (event.reason) parts.push(`(${event.reason})`);
  return parts.join(" ");
}

export function ParkingCardsPage() {
  const { message } = App.useApp();
  const [tenantId] = useDevTenant();
  const [status, setStatus] = useState<CardStatus | undefined>();
  // `?card=0001` (links from Parking spaces and usage, US-21) searches for that card and opens it.
  const linked = useSearchParams().get("card");
  const openLinked = useRef(linked);
  const [search, setSearch] = useState(linked ?? "");
  const [cards, setCards] = useState<ParkingCard[]>([]);
  const [counts, setCounts] = useState<Record<CardStatus, number> | null>(null);
  const [loading, setLoading] = useState(true);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [detail, setDetail] = useState<CardDetail | null>(null);
  const [adding, setAdding] = useState(false);
  const [action, setAction] = useState<StatusAction | null>(null);
  // Open replacement modal: the card it starts on (null: staff search for it).
  const [replacing, setReplacing] = useState<{ cardId: string | null } | null>(null);
  // Bumped to reload the open card's detail after a change made elsewhere.
  const [detailVersion, setDetailVersion] = useState(0);

  const fetchData = useCallback(() => {
    const query = new URLSearchParams({ limit: "1000" });
    if (status) query.set("status", status);
    if (search.trim()) query.set("search", search.trim());
    return Promise.all([
      tenantRequest<ParkingCard[]>(tenantId, `/v1/parking/cards?${query}`),
      tenantRequest<{ counts: Record<CardStatus, number> }>(tenantId, "/v1/parking/cards/summary"),
    ])
      .then(([rows, summary]) => {
        setCards(rows);
        setCounts(summary.counts);
        const card = openLinked.current ? rows.find((c) => c.code === openLinked.current) : undefined;
        openLinked.current = null;
        if (card) setSelectedId(card.id);
      })
      .catch(() => message.error("Could not load the card list."))
      .finally(() => setLoading(false));
  }, [tenantId, status, search, message]);

  useEffect(() => {
    void fetchData();
  }, [fetchData]);

  useEffect(() => {
    if (!selectedId) return;
    let current = true;
    tenantRequest<CardDetail>(tenantId, `/v1/parking/cards/${selectedId}`)
      .then((card) => current && setDetail(card))
      .catch(() => current && setDetail(null));
    return () => {
      current = false;
    };
  }, [tenantId, selectedId, detailVersion]);

  function startLoading() {
    setLoading(true);
  }

  function reload() {
    startLoading();
    void fetchData();
  }

  function afterChange(card: CardDetail) {
    setAction(null);
    setDetail(card);
    reload();
  }

  const shown = detail && detail.id === selectedId ? detail : null;

  function afterReplace() {
    // The old and new cards changed: refresh the tiles, the list and the open detail.
    setDetailVersion((v) => v + 1);
    reload();
  }

  return (
    <>
      <SectionHeader
        title="Parking cards"
        lead="Every card the building issues: which vehicle holds it and whether it works."
        addLabel="Add cards to stock"
        onAdd={() => setAdding(true)}
        extra={<Button onClick={() => setReplacing({ cardId: null })}>Replace a card</Button>}
      />

      <div className="stat-tiles card-tiles">
        {CARD_STATUSES.map((s) => (
          <StatTile key={s} label={CARD_STATUS_STYLES[s].label} value={counts?.[s] ?? 0} loading={!counts} />
        ))}
      </div>

      <div className="filter-bar">
        <label className="filter-field">
          <Typography.Text type="secondary">Status</Typography.Text>
          <Select
            aria-label="Status"
            style={{ width: 180 }}
            allowClear
            placeholder="All statuses"
            value={status}
            onChange={(value) => {
              startLoading();
              setStatus(value);
            }}
            options={CARD_STATUSES.map((s) => ({ value: s, label: CARD_STATUS_STYLES[s].label }))}
          />
        </label>
        <label className="filter-field">
          <Typography.Text type="secondary">Search</Typography.Text>
          <Input.Search
            aria-label="Search cards"
            style={{ width: 300 }}
            allowClear
            placeholder="Card code, plate or company"
            defaultValue={linked ?? undefined}
            onSearch={(value) => {
              if (value === search) return;
              startLoading();
              setSearch(value);
            }}
          />
        </label>
        <Button onClick={reload}>Reload</Button>
      </div>

      <div className="cards-layout">
        <ListCard title="Cards" toolbar={<span className="ops-note">{cards.length} shown</span>}>
          <Table<ParkingCard>
            className="cards-table"
            rowKey="id"
            loading={loading}
            dataSource={cards}
            columns={COLUMNS}
            pagination={{ pageSize: 50, hideOnSinglePage: true }}
            scroll={{ x: 620 }}
            locale={{ emptyText: "No cards." }}
            rowClassName={(card) => (card.id === selectedId ? "card-row-selected" : "card-row")}
            onRow={(card) => ({
              onClick: () => setSelectedId(card.id),
              onKeyDown: (e) => {
                if (e.key === "Enter" || e.key === " ") setSelectedId(card.id);
              },
              tabIndex: 0,
              "aria-selected": card.id === selectedId,
            })}
          />
        </ListCard>

        <aside className="panel card-detail" aria-label="Card detail">
          {shown ? (
            <CardPanel card={shown} onAction={setAction} onReplace={() => setReplacing({ cardId: shown.id })} />
          ) : (
            <Empty description={selectedId ? "Loading…" : "Choose a card to see its history."} />
          )}
        </aside>
      </div>

      <ReplaceCardModal
        key={replacing ? `replace:${replacing.cardId ?? "pick"}` : "replace:closed"}
        tenantId={tenantId}
        open={replacing !== null}
        cardId={replacing?.cardId ?? null}
        onClose={() => setReplacing(null)}
        onReplaced={afterReplace}
      />
      <AddCardsModal
        tenantId={tenantId}
        open={adding}
        onClose={() => setAdding(false)}
        onAdded={reload}
      />
      <StatusModal
        key={action ? `${shown?.id}:${action.to}` : "closed"}
        tenantId={tenantId}
        card={shown}
        action={action}
        onClose={() => setAction(null)}
        onSaved={afterChange}
      />
    </>
  );
}

function CardPanel({
  card,
  onAction,
  onReplace,
}: {
  card: CardDetail;
  onAction: (a: StatusAction) => void;
  onReplace: () => void;
}) {
  const replaceable = REPLACEABLE_STATUSES.includes(card.status) && card.allocation_id !== null;
  const summary = [
    card.vehicle_type ? vehicleTypeName(card.vehicle_type, card.plate) : null,
    CARD_STATUS_STYLES[card.status].label,
    holder(card),
  ].filter(Boolean);
  return (
    <>
      <h2>Card {card.code}</h2>
      <p className="card-detail-summary">{summary.join(" · ")}</p>
      {(card.plate || card.issued_on) && (
        <dl className="card-facts">
          {card.plate && (
            <>
              <dt>Vehicle</dt>
              <dd>
                {formatPlate(card.plate)}
                {card.member_name ? ` · ${card.member_name}` : ""}
              </dd>
            </>
          )}
          {card.issued_on && (
            <>
              <dt>Issued</dt>
              <dd>{formatDate(card.issued_on)}</dd>
            </>
          )}
          {card.warranty_ends_on && (
            <>
              <dt>Chip warranty</dt>
              <dd>until {formatDate(card.warranty_ends_on)}</dd>
            </>
          )}
        </dl>
      )}
      <h3>History</h3>
      {card.history.length === 0 ? (
        <p className="ops-note">No recorded changes.</p>
      ) : (
        <ul className="card-history">
          {[...card.history].reverse().map((event) => (
            <li key={event.id}>
              <span className="ops-note">{formatDateTime(event.occurred_at)}</span>
              <span>{historyLine(event)}</span>
              <span className="ops-note">by {event.actor}</span>
            </li>
          ))}
        </ul>
      )}
      {(ACTIONS[card.status].length > 0 || replaceable) && (
        <div className="card-actions">
          {ACTIONS[card.status].map((a) => (
            <Button key={a.to} type={a.primary ? "default" : "text"} className={a.primary ? "card-action-primary" : undefined} onClick={() => onAction(a)}>
              {a.label}
            </Button>
          ))}
          {replaceable && <Button onClick={onReplace}>Replace this card</Button>}
        </div>
      )}
    </>
  );
}

function StatusModal({
  tenantId,
  card,
  action,
  onClose,
  onSaved,
}: {
  tenantId: string;
  card: CardDetail | null;
  action: StatusAction | null;
  onClose: () => void;
  onSaved: (card: CardDetail) => void;
}) {
  const { message } = App.useApp();
  const [form] = Form.useForm<{ reason?: string }>();
  const [saving, setSaving] = useState(false);
  if (!card || !action) return null;

  async function save({ reason }: { reason?: string }) {
    if (!card || !action) return;
    setSaving(true);
    try {
      const updated = await tenantRequest<CardDetail>(
        tenantId,
        `/v1/parking/cards/${card.id}/status`,
        "POST",
        { status: action.to, reason: reason?.trim() || null },
      );
      message.success(`Card ${card.code}: ${CARD_STATUS_STYLES[action.to].label.toLowerCase()}.`);
      form.resetFields();
      onSaved(updated);
    } catch (error) {
      message.error(errorMessage(error, "Could not save. Please try again."));
    } finally {
      setSaving(false);
    }
  }

  return (
    <Modal
      title={`${action.label} · card ${card.code}`}
      open
      okText={action.label}
      cancelText="Cancel"
      confirmLoading={saving}
      onOk={() => form.submit()}
      onCancel={onClose}
      destroyOnHidden
    >
      {action.to === "in_stock" && (
        <Alert
          type="info"
          showIcon
          style={{ marginBottom: 16 }}
          title="The card is unlinked from its vehicle and can be issued again."
        />
      )}
      {action.to === "retired" && (
        <Alert type="warning" showIcon style={{ marginBottom: 16 }} title="A retired card cannot be used again." />
      )}
      <Form form={form} layout="vertical" onFinish={save}>
        <Form.Item
          name="reason"
          label={action.reasonRequired ? "Reason" : "Reason (optional)"}
          rules={
            action.reasonRequired
              ? [{ required: true, whitespace: true, message: "Enter a reason, for example an unpaid notice" }]
              : []
          }
        >
          <Input.TextArea rows={3} maxLength={300} placeholder="For example: unpaid notice" />
        </Form.Item>
      </Form>
    </Modal>
  );
}

function parseCodes(text: string) {
  return text.split(/[\s,;]+/).filter(Boolean);
}

const MAX_CARDS_AT_ONCE = 1000;

/**
 * Codes from `first` to `last` ("BB-0413" to "BB-0450"), the same rule as the backend's
 * `card_range_codes`: both end in a number after the same prefix, and the number keeps the
 * first code's width. Here only to show staff what will be added; the backend decides.
 */
function rangeCodes(first: string, last: string): { codes: string[] } | { error: string } | null {
  const a = first.trim().toUpperCase();
  const b = last.trim().toUpperCase();
  if (!a || !b) return null;
  const start = /^(.*?)(\d+)$/.exec(a);
  const end = /^(.*?)(\d+)$/.exec(b);
  if (!start || !end) return { error: "Both codes must end in a number." };
  if (start[1] !== end[1]) return { error: "Both codes must start the same way before the number." };
  const low = Number(start[2]);
  const high = Number(end[2]);
  if (low > high) return { error: "The first code must come before the last one." };
  if (high - low + 1 > MAX_CARDS_AT_ONCE) return { error: `At most ${MAX_CARDS_AT_ONCE} cards at once.` };
  const width = start[2].length;
  const codes: string[] = [];
  for (let n = low; n <= high; n++) codes.push(start[1] + String(n).padStart(width, "0"));
  return { codes };
}

function AddCardsModal({
  tenantId,
  open,
  onClose,
  onAdded,
}: {
  tenantId: string;
  open: boolean;
  onClose: () => void;
  onAdded: () => void;
}) {
  const { message } = App.useApp();
  const [mode, setMode] = useState<"one" | "list" | "range">("one");
  const [code, setCode] = useState("");
  const [list, setList] = useState("");
  const [first, setFirst] = useState("");
  const [last, setLast] = useState("");
  const [saving, setSaving] = useState(false);
  const [result, setResult] = useState<CardBulkResult | null>(null);

  function close() {
    setCode("");
    setList("");
    setFirst("");
    setLast("");
    setResult(null);
    onClose();
  }

  async function save() {
    setSaving(true);
    try {
      if (mode === "one") {
        const card = await tenantRequest<ParkingCard>(tenantId, "/v1/parking/cards", "POST", { code });
        message.success(`Card ${card.code} added to stock.`);
        setCode("");
        onAdded();
        close();
      } else {
        const outcome =
          mode === "range"
            ? await tenantRequest<CardBulkResult>(tenantId, "/v1/parking/cards/range", "POST", { first, last })
            : await tenantRequest<CardBulkResult>(tenantId, "/v1/parking/cards/bulk", "POST", {
                codes: parseCodes(list),
              });
        setResult(outcome);
        if (outcome.added.length) onAdded();
        if (!outcome.duplicates.length && !outcome.invalid.length) {
          message.success(`${outcome.added.length} cards added to stock.`);
          close();
        }
      }
    } catch (error) {
      message.error(errorMessage(error, "Could not add the cards. Please try again."));
    } finally {
      setSaving(false);
    }
  }

  const range = rangeCodes(first, last);
  const count = mode === "range" ? (range && "codes" in range ? range.codes.length : 0) : parseCodes(list).length;
  const disabled = mode === "one" ? !code.trim() : count === 0;

  return (
    <Modal
      title="Add cards to stock"
      open={open}
      okText={mode === "one" ? "Add card" : count ? `Add ${count} cards` : "Add cards"}
      cancelText={result ? "Close" : "Cancel"}
      okButtonProps={{ disabled }}
      confirmLoading={saving}
      onOk={save}
      onCancel={close}
      destroyOnHidden
    >
      <Tabs
        activeKey={mode}
        onChange={(key) => {
          setMode(key as "one" | "list" | "range");
          setResult(null);
        }}
        items={[
          {
            key: "one",
            label: "One card",
            children: (
              <label className="filter-field">
                <Typography.Text type="secondary">Card code</Typography.Text>
                <Input
                  autoFocus
                  value={code}
                  maxLength={40}
                  placeholder="For example 0413"
                  onChange={(e) => setCode(e.target.value)}
                  onPressEnter={() => !disabled && void save()}
                />
              </label>
            ),
          },
          {
            key: "list",
            label: "A list",
            children: (
              <label className="filter-field">
                <Typography.Text type="secondary">
                  Card codes, one per line (commas and spaces also work)
                </Typography.Text>
                <Input.TextArea
                  rows={8}
                  value={list}
                  placeholder={"0413\n0414\n0415"}
                  onChange={(e) => {
                    setList(e.target.value);
                    setResult(null);
                  }}
                />
              </label>
            ),
          },
          {
            key: "range",
            label: "A range",
            children: (
              <>
                <div style={{ display: "flex", gap: 12, flexWrap: "wrap" }}>
                  <label className="filter-field" style={{ flex: "1 1 160px" }}>
                    <Typography.Text type="secondary">First card code</Typography.Text>
                    <Input
                      value={first}
                      maxLength={40}
                      placeholder="For example 0413"
                      onChange={(e) => {
                        setFirst(e.target.value);
                        setResult(null);
                      }}
                    />
                  </label>
                  <label className="filter-field" style={{ flex: "1 1 160px" }}>
                    <Typography.Text type="secondary">Last card code</Typography.Text>
                    <Input
                      value={last}
                      maxLength={40}
                      placeholder="For example 0450"
                      onChange={(e) => {
                        setLast(e.target.value);
                        setResult(null);
                      }}
                      onPressEnter={() => !disabled && void save()}
                    />
                  </label>
                </div>
                {range && "error" in range && (
                  <Typography.Text type="danger" style={{ display: "block", marginTop: 8 }}>
                    {range.error}
                  </Typography.Text>
                )}
                {range && "codes" in range && (
                  <Typography.Text type="secondary" style={{ display: "block", marginTop: 8 }}>
                    {range.codes.length === 1
                      ? `1 card: ${range.codes[0]}`
                      : `${range.codes.length} cards: ${range.codes[0]} to ${range.codes[range.codes.length - 1]}`}
                  </Typography.Text>
                )}
              </>
            ),
          },
        ]}
      />
      {result && (
        <Alert
          style={{ marginTop: 16 }}
          type={result.duplicates.length || result.invalid.length ? "warning" : "success"}
          showIcon
          title={`${result.added.length} added to stock.`}
          description={
            <>
              {result.duplicates.length > 0 && (
                <div>Skipped, already used or listed twice: {result.duplicates.join(", ")}</div>
              )}
              {result.invalid.length > 0 && (
                <div>Skipped, longer than 40 characters: {result.invalid.join(", ")}</div>
              )}
            </>
          }
        />
      )}
    </Modal>
  );
}
