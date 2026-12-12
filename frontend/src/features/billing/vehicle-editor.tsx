"use client";

import { Button, Checkbox, Input, InputNumber, Select, Space, Table, Tag } from "antd";
import type { TableColumnsType } from "antd";
import { useMemo, useState } from "react";
import { type NoticeLine, formatVnd } from "./types";

/* Editing the parking lines of a notice (US-20, decision 13 as amended 10 Dec 2026).
 *
 * A notice keeps one line per vehicle, so a company with 100 vehicles has 100 parking lines.
 * Instead of 100 stacked inputs, staff get:
 * - one search box (plate, owner, space, card) and a filter by vehicle type and unit;
 * - a summary per type and unit (vehicles, price, total) that also filters the table;
 * - a paged table, one row per vehicle, with its amount and VAT editable in place;
 * - a selection with bulk actions: set the price or the VAT of the selected vehicles,
 *   remove them, or restore them. "Select all N matching" covers every page.
 * Nothing reaches the server until Save; changed rows are marked. */

/** One editable line while the notice is being adjusted by hand. `_key` keys the React row;
 * `_delete` marks an existing line for removal (brand-new lines are just dropped). */
export type EditLine = {
  _key: string;
  id?: string;
  /** Office rent and service lines (DC-78) pass through the editor with their type kept. */
  line_type: NoticeLine["line_type"];
  vehicle_type: "car" | "scooter" | null;
  billing_unit: "full_month" | "half_month" | null;
  description: string | null;
  amount: number;
  /** VAT rate as a whole percent, e.g. 10. */
  vat_percent: number;
  _delete?: boolean;
  /** Parking lines: what staff search by, from the line's stored details. */
  _plate?: string;
  _owner?: string;
  _space?: string;
  _card?: string;
  /** The values as loaded, to mark changed rows. */
  _origAmount?: number;
  _origVat?: number;
};

/** VND for an input value that may be null while the field is being cleared. */
export const num = (v: number | null): number => (v === null || Number.isNaN(v) ? 0 : Math.round(v));

export const lineVat = (l: EditLine) => Math.round((num(l.amount) * num(l.vat_percent)) / 100);

/** A parking line already on the notice (edited in the vehicle table, not one by one). */
export const isVehicleLine = (l: EditLine) => !!l.id && l.line_type === "allocation";

const text = (v: unknown) => (typeof v === "string" ? v : "");

/** Plate, owner, space and card of a parking line: from its stored details (migration 0044),
 * else read back from the text "59-D3 456.78 (Hồ Gia Khánh) · S1-03". */
export function vehicleFields(line: NoticeLine) {
  const d = line.details ?? {};
  const plates = Array.isArray(d.plates) ? (d.plates as string[]).filter(Boolean).join(" → ") : "";
  const desc = line.description ?? "";
  const m = desc.match(/^(.*?)\s*\((.*?)\)\s*(?:·\s*(.*))?$/);
  return {
    _plate: plates || text(d.plate) || (m ? m[1] : desc),
    _owner: text(d.member_name) || (m ? m[2] : ""),
    _space: text(d.space_number) || (m ? (m[3] ?? "") : ""),
    _card: text(d.card_code),
  };
}

type Kind = "scooter_full_month" | "scooter_half_month" | "car_full_month" | "car_half_month";
const KINDS: { value: Kind; label: string }[] = [
  { value: "scooter_full_month", label: "Scooter, full month" },
  { value: "scooter_half_month", label: "Scooter, half month" },
  { value: "car_full_month", label: "Car, full month" },
  { value: "car_half_month", label: "Car, half month" },
];
const kindOf = (l: EditLine) => `${l.vehicle_type ?? "scooter"}_${l.billing_unit ?? "full_month"}` as Kind;
const kindLabel = (k: Kind) => KINDS.find((x) => x.value === k)?.label ?? k;

const changed = (l: EditLine) => !!l._delete || l.amount !== l._origAmount || l.vat_percent !== l._origVat;

const moneyInput = {
  step: 1000,
  precision: 0,
  formatter: (v: number | string | undefined) =>
    v == null || String(v) === "" ? "" : Math.round(Number(v)).toLocaleString("en-US"),
  parser: (v: string | undefined) => Math.round(Number((v ?? "").replace(/,/g, "")) || 0),
};

/** A folded block of lines in Edit lines: what it holds and its total, and a button to open
 * it. Parking and card fees use it, so the other fees stay in view. */
export function FoldHeader({
  title,
  note,
  total,
  open,
  onToggle,
  openLabel,
  closeLabel,
}: {
  title: string;
  note?: string;
  total: number;
  open: boolean;
  onToggle: () => void;
  openLabel: string;
  closeLabel: string;
}) {
  return (
    <div
      style={{
        display: "flex",
        flexWrap: "wrap",
        alignItems: "center",
        justifyContent: "space-between",
        gap: 8,
        padding: "10px 12px",
        border: "1px solid var(--ops-line, #e2e5ea)",
        borderRadius: 8,
        marginBottom: open ? 10 : 0,
      }}
    >
      <div>
        <strong>{title}</strong>
        {note && <div className="ops-note">{note}</div>}
      </div>
      <Space wrap>
        <strong style={{ whiteSpace: "nowrap" }}>{formatVnd(total)}</strong>
        <Button aria-expanded={open} onClick={onToggle}>
          {open ? closeLabel : openLabel}
        </Button>
      </Space>
    </div>
  );
}

export function VehicleEditor({
  lines,
  onPatch,
}: {
  lines: EditLine[];
  onPatch: (keys: string[], patch: Partial<EditLine>) => void;
}) {
  const vehicles = useMemo(() => lines.filter(isVehicleLine), [lines]);
  // Parking comes last and folded: staff see the vehicles and the total, and open the table
  // only to look at or change a vehicle.
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [kind, setKind] = useState<Kind | "all">("all");
  const [onlyChanged, setOnlyChanged] = useState(false);
  const [selected, setSelected] = useState<string[]>([]);
  const [page, setPage] = useState(1);
  const [bulkPrice, setBulkPrice] = useState<number | null>(null);
  const [bulkVat, setBulkVat] = useState<number | null>(null);

  const summary = useMemo(
    () =>
      KINDS.map(({ value, label }) => {
        const live = vehicles.filter((l) => kindOf(l) === value && !l._delete);
        const prices = [...new Set(live.map((l) => l.amount))];
        return {
          value,
          label,
          count: live.length,
          price: prices.length === 1 ? formatVnd(prices[0]) : prices.length ? "different prices" : "",
          total: live.reduce((s, l) => s + l.amount + lineVat(l), 0),
        };
      }).filter((g) => g.count > 0 || vehicles.some((l) => kindOf(l) === g.value)),
    [vehicles],
  );

  const q = query.trim().toLowerCase();
  const shown = vehicles.filter(
    (l) =>
      (kind === "all" || kindOf(l) === kind) &&
      (!onlyChanged || changed(l)) &&
      (!q || [l._plate, l._owner, l._space, l._card, l.description].some((f) => (f ?? "").toLowerCase().includes(q))),
  );
  const changedCount = vehicles.filter(changed).length;
  const selectedSet = new Set(selected);

  function filterBy(next: Partial<{ query: string; kind: Kind | "all"; onlyChanged: boolean }>) {
    if (next.query !== undefined) setQuery(next.query);
    if (next.kind !== undefined) setKind(next.kind);
    if (next.onlyChanged !== undefined) setOnlyChanged(next.onlyChanged);
    setPage(1);
  }

  const columns: TableColumnsType<EditLine> = [
    {
      title: "Vehicle",
      key: "vehicle",
      width: 230,
      render: (_, l) => (
        <div style={{ textDecoration: l._delete ? "line-through" : undefined }}>
          <strong>{l._plate || "No plate"}</strong>
          {changed(l) && !l._delete && (
            <Tag color="blue" style={{ marginLeft: 6 }}>
              Changed
            </Tag>
          )}
          <div className="ops-note">
            {[l._owner, l._space && `Space ${l._space}`, l._card && `Card ${l._card}`].filter(Boolean).join(" · ")}
          </div>
        </div>
      ),
    },
    { title: "Type", key: "kind", width: 150, render: (_, l) => kindLabel(kindOf(l)) },
    {
      title: "Amount",
      key: "amount",
      width: 150,
      render: (_, l) => (
        <InputNumber<number>
          aria-label={`Amount for ${l._plate}`}
          size="small"
          disabled={l._delete}
          value={l.amount}
          style={{ width: 130 }}
          {...moneyInput}
          onChange={(v) => onPatch([l._key], { amount: num(v) })}
        />
      ),
    },
    {
      title: "VAT %",
      key: "vat",
      width: 100,
      render: (_, l) => (
        <InputNumber<number>
          aria-label={`VAT percent for ${l._plate}`}
          size="small"
          disabled={l._delete}
          value={l.vat_percent}
          min={0}
          max={99}
          precision={0}
          style={{ width: 80 }}
          onChange={(v) => onPatch([l._key], { vat_percent: num(v) })}
        />
      ),
    },
    {
      title: "Total",
      key: "total",
      width: 130,
      align: "right",
      render: (_, l) => (l._delete ? "—" : <span style={{ whiteSpace: "nowrap" }}>{formatVnd(l.amount + lineVat(l))}</span>),
    },
    {
      key: "remove",
      width: 80,
      render: (_, l) =>
        l._delete ? (
          <Button size="small" type="link" onClick={() => onPatch([l._key], { _delete: false })}>
            Undo
          </Button>
        ) : (
          <Button size="small" type="link" danger onClick={() => onPatch([l._key], { _delete: true })}>
            Remove
          </Button>
        ),
    },
  ];

  if (vehicles.length === 0) return null;

  const live = vehicles.filter((l) => !l._delete);
  const parkingTotal = live.reduce((s, l) => s + l.amount + lineVat(l), 0);
  const header = (
    <FoldHeader
      title={`Parking · ${live.length} vehicle(s)${changedCount > 0 ? ` · ${changedCount} changed` : ""}`}
      note={summary.map((g) => `${g.label} × ${g.count}`).join(" · ")}
      total={parkingTotal}
      open={open}
      onToggle={() => setOpen(!open)}
      openLabel="Show and edit vehicles"
      closeLabel="Hide vehicles"
    />
  );

  if (!open) {
    return (
      <section className="sr-mt" aria-label="Parking lines">
        {header}
      </section>
    );
  }

  return (
    <section className="sr-mt" aria-label="Parking lines">
      {header}
      <Space wrap style={{ width: "100%", justifyContent: "flex-end", marginBottom: 8 }}>
        <Space wrap>
          <Input.Search
            aria-label="Find a vehicle"
            allowClear
            placeholder="Plate, owner, space or card"
            value={query}
            onChange={(e) => filterBy({ query: e.target.value })}
            style={{ width: 260 }}
          />
          <Select
            aria-label="Vehicle type and unit"
            value={kind}
            style={{ width: 190 }}
            onChange={(value) => filterBy({ kind: value })}
            options={[
              { value: "all", label: "All types" },
              ...summary.map((g) => ({ value: g.value, label: `${g.label} (${g.count})` })),
            ]}
          />
          <Checkbox checked={onlyChanged} onChange={(e) => filterBy({ onlyChanged: e.target.checked })}>
            Changed only
          </Checkbox>
        </Space>
      </Space>

      <div style={{ display: "flex", flexWrap: "wrap", gap: 8, marginBottom: 8 }}>
        {summary.map((g) => (
          <button
            key={g.value}
            type="button"
            aria-pressed={kind === g.value}
            onClick={() => filterBy({ kind: kind === g.value ? "all" : g.value })}
            style={{
              cursor: "pointer",
              textAlign: "left",
              padding: "6px 10px",
              borderRadius: 8,
              border: `1px solid ${kind === g.value ? "var(--ops-accent, #3b7a8c)" : "var(--ops-line, #e2e5ea)"}`,
              background: kind === g.value ? "var(--ops-accent-soft, #eef6f8)" : "transparent",
              font: "inherit",
            }}
          >
            <strong>
              {g.label} × {g.count}
            </strong>
            <div className="ops-note">
              {g.price} · {formatVnd(g.total)}
            </div>
          </button>
        ))}
      </div>

      {selected.length > 0 && (
        <div
          role="toolbar"
          aria-label="Change the selected vehicles"
          style={{
            display: "flex",
            flexWrap: "wrap",
            alignItems: "center",
            gap: 8,
            padding: "8px 10px",
            marginBottom: 8,
            borderRadius: 8,
            background: "var(--ops-accent-soft, #eef6f8)",
          }}
        >
          <strong>{selected.length} selected</strong>
          <Space.Compact>
            <InputNumber<number>
              aria-label="Price for the selected vehicles"
              placeholder="Price"
              value={bulkPrice}
              style={{ width: 130 }}
              {...moneyInput}
              onChange={setBulkPrice}
            />
            <Button disabled={bulkPrice === null} onClick={() => onPatch(selected, { amount: num(bulkPrice) })}>
              Set price
            </Button>
          </Space.Compact>
          <Space.Compact>
            <InputNumber<number>
              aria-label="VAT percent for the selected vehicles"
              placeholder="VAT %"
              value={bulkVat}
              min={0}
              max={99}
              precision={0}
              style={{ width: 80 }}
              onChange={setBulkVat}
            />
            <Button disabled={bulkVat === null} onClick={() => onPatch(selected, { vat_percent: num(bulkVat) })}>
              Set VAT
            </Button>
          </Space.Compact>
          <Button danger onClick={() => onPatch(selected, { _delete: true })}>
            Remove
          </Button>
          <Button onClick={() => onPatch(selected, { _delete: false })}>Restore</Button>
          <Button type="link" onClick={() => setSelected([])}>
            Clear selection
          </Button>
        </div>
      )}

      {shown.length > 0 && shown.some((l) => !selectedSet.has(l._key)) && (
        <Button
          type="link"
          size="small"
          style={{ paddingInline: 0 }}
          onClick={() => setSelected([...new Set([...selected, ...shown.map((l) => l._key)])])}
        >
          Select all {shown.length} {q || kind !== "all" || onlyChanged ? "matching" : ""} vehicle(s)
        </Button>
      )}

      <Table<EditLine>
        size="small"
        rowKey="_key"
        columns={columns}
        dataSource={shown}
        scroll={{ x: 840 }}
        rowSelection={{
          selectedRowKeys: selected,
          preserveSelectedRowKeys: true,
          onChange: (keys) => setSelected(keys as string[]),
        }}
        onRow={(l) => ({ style: l._delete ? { opacity: 0.55 } : undefined })}
        pagination={{
          current: page,
          pageSize: 10,
          hideOnSinglePage: true,
          showSizeChanger: false,
          showTotal: (total, [from, to]) => `${from}–${to} of ${total}`,
          onChange: setPage,
        }}
        locale={{ emptyText: q ? `No vehicle matches "${query.trim()}".` : "No vehicle." }}
      />
    </section>
  );
}
