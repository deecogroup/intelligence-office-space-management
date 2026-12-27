"use client";

import { formatPlate } from "@/lib/plate";
import { Alert, App, Button, Empty, Input, Modal, Radio, Select, Spin, Tabs, Typography } from "antd";
import { useEffect, useMemo, useRef, useState } from "react";
import { tenantRequest } from "@/features/dev-tenant";
import { errorMessage } from "@/lib/api";
import { personalDrafts } from "@/lib/greeting";
import {
  CARD_STATUS_STYLES,
  type CardReplacement,
  type ConfirmationDraft,
  type FeeLine,
  type ParkingCard,
  REPLACEABLE_STATUSES,
  REPLACEMENT_REASONS,
  type ReplacementPreview,
  type ReplacementReason,
  vehicleTypeName,
  formatDate,
  formatMonth,
  formatVnd,
  localToday,
  monthsBetween,
} from "./types";

const REASON_LABELS = Object.fromEntries(REPLACEMENT_REASONS.map((r) => [r.value, r.label])) as Record<
  ReplacementReason,
  string
>;

/**
 * "Replace a card" modal of the Parking cards page (US-23): pick the card when the email did
 * not name it, then reason, fee preview, new card from stock, and the confirmation draft.
 * Opened from the page header (no card yet) or from a card's detail ("Replace this card").
 */
export function ReplaceCardModal({
  tenantId,
  open,
  cardId,
  onClose,
  onReplaced,
}: {
  tenantId: string;
  open: boolean;
  /** The card to replace, or null to let staff search for it. */
  cardId: string | null;
  onClose: () => void;
  onReplaced: () => void;
}) {
  const [pickedId, setPickedId] = useState<string | null>(cardId);
  const [result, setResult] = useState<CardReplacement | null>(null);

  return (
    <Modal
      title="Replace a card"
      open={open}
      width={720}
      footer={null}
      onCancel={onClose}
      destroyOnHidden
      maskClosable={false}
    >
      <div className="replace-main">
        {result ? (
          <ReplacementDone
            result={result}
            onClose={onClose}
            onAnother={() => {
              setResult(null);
              setPickedId(null);
            }}
          />
        ) : pickedId ? (
          <ReplaceForm
            key={pickedId}
            tenantId={tenantId}
            cardId={pickedId}
            onChangeCard={() => setPickedId(null)}
            onCancel={onClose}
            onDone={(done) => {
              setResult(done);
              onReplaced();
            }}
          />
        ) : (
          <CardPicker tenantId={tenantId} onPick={setPickedId} onCancel={onClose} />
        )}
        {!result && (
          <details className="replace-rules">
            <summary>Rules</summary>
            <ul>
              <li>Replacement fee: 120,000 VND per card, plus VAT.</li>
              <li>Chip fault within 6 months of issue, with no physical damage: free.</li>
              <li>The fee is added to this month&apos;s payment notice of the company.</li>
              <li>Only one active card per vehicle; the old card is locked at once.</li>
              <li>No card in stock: nothing changes. Tell the customer when a card is available.</li>
            </ul>
          </details>
        )}
      </div>
    </Modal>
  );
}

/** When the email did not say which card, staff find it by card code, plate or company. */
function CardPicker({
  tenantId,
  onPick,
  onCancel,
}: {
  tenantId: string;
  onPick: (id: string) => void;
  onCancel: () => void;
}) {
  const { message } = App.useApp();
  const [cards, setCards] = useState<ParkingCard[] | null>(null);

  useEffect(() => {
    let current = true;
    tenantRequest<ParkingCard[]>(tenantId, "/v1/parking/cards?limit=1000")
      .then((rows) => current && setCards(rows.filter((c) => REPLACEABLE_STATUSES.includes(c.status) && c.plate)))
      .catch(() => current && message.error("Could not load the card list."));
    return () => {
      current = false;
    };
  }, [tenantId, message]);

  return (
    <>
      <p className="ops-note">
        Choose the card the customer wrote about. If the email does not name it, search by plate or company.
      </p>
      <label className="filter-field replace-field-wide">
        <Typography.Text type="secondary">Card or vehicle</Typography.Text>
        <Select
          aria-label="Card or vehicle"
          showSearch={{ optionFilterProp: "search" }}
          loading={!cards}
          placeholder="Card code, plate or company"
          onChange={(id: string) => onPick(id)}
          options={(cards ?? []).map((c) => ({
            value: c.id,
            search: [c.code, c.plate, c.company_name, c.member_name].filter(Boolean).join(" "),
            label: `${c.code} · ${formatPlate(c.plate)} · ${c.company_name ?? ""} · ${CARD_STATUS_STYLES[c.status].label}`,
          }))}
        />
      </label>
      <div className="card-actions replace-buttons">
        <Button onClick={onCancel}>Cancel</Button>
      </div>
    </>
  );
}

function ReplaceForm({
  tenantId,
  cardId,
  onChangeCard,
  onCancel,
  onDone,
}: {
  tenantId: string;
  cardId: string;
  onChangeCard: () => void;
  onCancel: () => void;
  onDone: (result: CardReplacement) => void;
}) {
  const { message } = App.useApp();
  const [reason, setReason] = useState<ReplacementReason>("lost");
  const [preview, setPreview] = useState<ReplacementPreview | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [newCardId, setNewCardId] = useState<string | undefined>();
  const [note, setNote] = useState("");
  const [saving, setSaving] = useState(false);
  // Set synchronously, so a double click sends one request (the server also dedupes).
  const submitting = useRef(false);

  useEffect(() => {
    let current = true;
    tenantRequest<ReplacementPreview>(tenantId, `/v1/parking/cards/${cardId}/replacement?reason=${reason}`)
      .then((shown) => {
        if (!current) return;
        setPreview(shown);
        setError(null);
      })
      .catch((e) => current && setError(errorMessage(e, "Could not load the card.")));
    return () => {
      current = false;
    };
  }, [tenantId, cardId, reason]);

  if (error) return <Alert type="error" showIcon title={error} />;
  if (!preview) return <Spin />;

  const { card, fee } = preview;
  const pickedId = newCardId ?? preview.suggested_card?.id;
  const blocked = preview.blocked_reason;

  async function save() {
    if (submitting.current) return;
    submitting.current = true;
    setSaving(true);
    try {
      const done = await tenantRequest<CardReplacement>(tenantId, `/v1/parking/cards/${cardId}/replace`, "POST", {
        reason,
        new_card_id: pickedId ?? null,
        note: note.trim() || null,
      });
      message.success(`Card ${done.old_card.code} replaced by ${done.new_card.code}.`);
      onDone(done);
    } catch (e) {
      message.error(errorMessage(e, "Could not replace the card. Please try again."));
      submitting.current = false;
    } finally {
      setSaving(false);
    }
  }

  const issued = card.issued_on
    ? `issued ${formatDate(card.issued_on)} (${ago(monthsBetween(card.issued_on, localToday()))})`
    : null;

  return (
    <>
      <div className="replace-head">
        <h2>Replace card {card.code}</h2>
        <Button type="link" size="small" onClick={onChangeCard}>
          Choose another card
        </Button>
      </div>
      <p className="ops-note replace-lead">
        {[
          card.company_name,
          [card.vehicle_type ? vehicleTypeName(card.vehicle_type, card.plate).toLowerCase() : null, formatPlate(card.plate)]
            .filter(Boolean)
            .join(" "),
          card.member_name,
          issued,
          CARD_STATUS_STYLES[card.status].label,
        ]
          .filter(Boolean)
          .join(" · ")}
      </p>

      <fieldset className="replace-reasons">
        <legend>Why is it being replaced?</legend>
        <Radio.Group value={reason} onChange={(e) => setReason(e.target.value)}>
          {REPLACEMENT_REASONS.map((r) => (
            <Radio key={r.value} value={r.value}>
              {r.label}
              <span className="ops-note"> · {r.hint}</span>
            </Radio>
          ))}
        </Radio.Group>
      </fieldset>

      <FeeBox fee={fee} card={card} reason={reason} />

      {preview.recent_replacements.length > 0 && (
        <Alert
          type="warning"
          showIcon
          className="replace-alert"
          title={`Replaced before within ${preview.repeat_window_days} days`}
          description={preview.recent_replacements
            .map(
              (r) =>
                `${formatDate(r.replaced_on)}: card ${r.old_card_code} → ${r.new_card_code} (${REASON_LABELS[r.reason].toLowerCase()})`,
            )
            .join("; ")}
        />
      )}

      {blocked ? (
        <Alert type="error" showIcon className="replace-alert" title={blocked} />
      ) : (
        <>
          <label className="filter-field replace-field">
            <Typography.Text type="secondary">New card from stock ({preview.in_stock} in stock)</Typography.Text>
            <Select
              aria-label="New card from stock"
              showSearch={{ optionFilterProp: "label" }}
              value={pickedId}
              onChange={setNewCardId}
              options={preview.stock_cards.map((c) => ({ value: c.id, label: `${c.code} · in stock` }))}
            />
          </label>
          <label className="filter-field replace-field-wide">
            <Typography.Text type="secondary">Note (optional)</Typography.Text>
            <Input
              value={note}
              maxLength={300}
              placeholder="For example: lost in the lift, reported by email"
              onChange={(e) => setNote(e.target.value)}
            />
          </label>
          <p className="replace-lead">The old card is locked at once so it cannot open the gate.</p>
        </>
      )}

      <div className="card-actions replace-buttons">
        <Button onClick={onCancel}>Cancel</Button>
        <Button type="primary" loading={saving} disabled={!!blocked || !pickedId} onClick={save}>
          Replace card
        </Button>
      </div>
    </>
  );
}

function ago(months: number) {
  if (months <= 0) return "this month";
  return months === 1 ? "1 month ago" : `${months} months ago`;
}

function FeeBox({ fee, card, reason }: { fee: FeeLine; card: ParkingCard; reason: ReplacementReason }) {
  if (fee.under_warranty) {
    return (
      <div className="replace-fee replace-fee-free" role="status">
        <strong>Free: chip fault in the first 6 months</strong>
        <div>
          The card&apos;s warranty runs until {card.warranty_ends_on ? formatDate(card.warranty_ends_on) : "—"}, so
          it covers the chip. No fee.
        </div>
      </div>
    );
  }
  const why =
    reason === "chip_fault"
      ? card.warranty_ends_on
        ? `The chip warranty ended on ${formatDate(card.warranty_ends_on)}. `
        : "The card has no recorded issue date, so no warranty applies. "
      : "";
  return (
    <div className="replace-fee replace-fee-charge" role="status">
      <strong>
        Fee: {formatVnd(fee.fee_amount)} + VAT {fee.vat_rate_percent}% = {formatVnd(fee.total_amount)}
      </strong>
      <div>
        {why}Added to the {formatMonth(fee.billing_month)} payment notice
        {card.company_name ? ` for ${card.company_name}` : ""}.
      </div>
    </div>
  );
}

function ReplacementDone({
  result,
  onAnother,
  onClose,
}: {
  result: CardReplacement;
  onAnother: () => void;
  onClose: () => void;
}) {
  const { fee } = result;
  return (
    <>
      <Alert
        type={result.already_saved ? "info" : "success"}
        showIcon
        className="replace-alert"
        title={
          result.already_saved
            ? `Card ${result.old_card.code} was already replaced by ${result.new_card.code}. Nothing was changed again.`
            : `Card ${result.old_card.code} replaced by ${result.new_card.code}.`
        }
      />
      <dl className="card-facts replace-facts">
        <dt>Vehicle</dt>
        <dd>
          {formatPlate(result.new_card.plate)} · {result.new_card.company_name}
        </dd>
        <dt>Old card</dt>
        <dd>
          {result.old_card.code} · {CARD_STATUS_STYLES[result.old_card.status].label} ({REASON_LABELS[result.reason].toLowerCase()})
        </dd>
        <dt>New card</dt>
        <dd>
          {result.new_card.code} · {CARD_STATUS_STYLES[result.new_card.status].label}
          {result.new_card.warranty_ends_on ? ` · chip warranty until ${formatDate(result.new_card.warranty_ends_on)}` : ""}
        </dd>
        <dt>Fee</dt>
        <dd>
          {fee.total_amount
            ? `${formatVnd(fee.total_amount)} on the ${formatMonth(fee.billing_month)} notice`
            : "None (chip warranty)"}
        </dd>
      </dl>
      {result.recent_replacements.length > 0 && (
        <Alert
          type="warning"
          showIcon
          className="replace-alert"
          title="This vehicle had another card replaced recently"
          description={result.recent_replacements
            .map((r) => `${formatDate(r.replaced_on)}: ${r.old_card_code} → ${r.new_card_code}`)
            .join("; ")}
        />
      )}
      <h3 className="replace-subhead">Confirmation draft</h3>
      <p className="ops-note">Check the reply, then send it to the customer from the request.</p>
      <DraftTabs drafts={result.drafts} />
      <div className="card-actions replace-buttons">
        <Button onClick={onAnother}>Replace another card</Button>
        <Button type="primary" onClick={onClose}>
          Done
        </Button>
      </div>
    </>
  );
}

const LANGUAGE_NAMES = { vi: "Tiếng Việt", en: "English" } as const;

/**
 * The confirmation drafts, one tab each; the first is the customer's language. Parking puts
 * the Directory language first; `language` (the request's email, DC-84) wins when given, so
 * a customer who wrote in English gets the English tab first. With `onChange` (DC-94) the
 * drafts are the reply to send: the open tab's text, as edited, is reported and there is no
 * Copy button.
 */
export function DraftTabs({
  drafts: raw,
  language,
  greeting,
  onChange,
}: {
  drafts: ConfirmationDraft[];
  language?: string | null;
  /** Who the reply greets (a request's `greeting_name`): shown as it will be sent. */
  greeting?: string | null;
  onChange?: (text: string) => void;
}) {
  const given = useMemo(() => personalDrafts(raw, greeting), [raw, greeting]);
  const drafts = useMemo(
    () => (language ? [...given.filter((d) => d.language === language), ...given.filter((d) => d.language !== language)] : given),
    [given, language],
  );
  const [texts, setTexts] = useState(() => Object.fromEntries(given.map((d) => [d.language, d.body])));
  const [active, setActive] = useState<string | undefined>(drafts[0]?.language);
  // New drafts (another vehicle, card or date): start again from them.
  const [seen, setSeen] = useState(given);
  if (seen !== given) {
    setSeen(given);
    setTexts(Object.fromEntries(given.map((d) => [d.language, d.body])));
  }
  const shown = active && texts[active] !== undefined ? active : drafts[0]?.language;
  useEffect(() => {
    if (onChange) onChange(shown ? (texts[shown] ?? "") : "");
  }, [onChange, shown, texts]);
  const { message } = App.useApp();
  const items = useMemo(
    () =>
      drafts.map((d, i) => ({
        key: d.language,
        label: `${LANGUAGE_NAMES[d.language]}${i === 0 ? " (customer's language)" : ""}`,
        children: (
          <div className="replace-draft">
            <Input aria-label="Subject" value={d.subject} readOnly />
            <Input.TextArea
              aria-label="Reply"
              autoSize={{ minRows: 8 }}
              value={texts[d.language]}
              onChange={(e) => setTexts((t) => ({ ...t, [d.language]: e.target.value }))}
            />
            {!onChange && (
              <div>
                <Button
                  onClick={() =>
                    navigator.clipboard
                      .writeText(`${d.subject}\n\n${texts[d.language]}`)
                      .then(() => message.success("Draft copied."))
                      .catch(() => message.error("Could not copy the draft."))
                  }
                >
                  Copy draft
                </Button>
              </div>
            )}
          </div>
        ),
      })),
    [drafts, texts, message, onChange],
  );
  if (!drafts.length) return <Empty description="No draft." />;
  return <Tabs items={items} activeKey={shown} onChange={setActive} />;
}
