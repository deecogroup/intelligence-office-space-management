"use client";

import { type ReactNode, useEffect, useRef, useState } from "react";
import { StatusChip, TypeChip } from "./chips";
import {
  ALL_STATUSES,
  GROUP_STATUSES,
  NO_TYPE,
  type RequestCount,
  STALLED,
  STATUSES,
  STATUS_NAMES,
  TYPE_FILTERS,
  typeName,
} from "./types";

/**
 * The queue's filter bar, as the "Service requests" board of ui-ux-design/ui-ux-template.html:
 * search, then a Request type and a Request status list, Overdue only, With accounting only
 * and Clear filters, across the top of the page. The rules:
 * - Types and statuses are separate filters; choosing one never changes the other.
 * - Each count follows the other filter: a type's count is its requests in the selected
 *   statuses, a status's count its requests of the selected types.
 * - A quick view is a shortcut that ticks several boxes at once; it lights up when all of its
 *   boxes are ticked, and pressing a lit one unticks them again.
 * Counts come from `GET /requests/counts` (requests per status and type), so they cover
 * every request, not only the rows loaded.
 * - "Overdue only" (US-18) narrows both lists to requests flagged Overdue.
 * - "With accounting only" (US-15) narrows both lists to requests assigned to accounting.
 * - "Select all" heads each tick list: it ticks every box, or unticks them all when all are
 *   ticked; it shows half-ticked when only some are.
 */

const same = (set: Set<string>, list: string[]) =>
  set.size === list.length && list.every((x) => set.has(x));
const typeOf = (c: RequestCount) => c.type ?? NO_TYPE;

export type QueueFilter = {
  types: Set<string>;
  statuses: Set<string>;
  overdue: boolean;
  /** US-15: only requests assigned to accounting. */
  accounting: boolean;
};

export const ALL_FILTER: QueueFilter = {
  types: new Set(TYPE_FILTERS),
  statuses: new Set(ALL_STATUSES),
  overdue: false,
  accounting: false,
};

type View = { name: string; values: string[] };

/** Status shortcuts, in the template's order. "All" ticks every status. */
const STATUS_VIEWS: View[] = [
  { name: "All", values: ALL_STATUSES },
  { name: "Needs staff", values: GROUP_STATUSES.needs_staff },
  { name: "Waiting on customer", values: GROUP_STATUSES.waiting_on_customer },
  { name: "Closed", values: GROUP_STATUSES.closed },
  { name: "Stalled", values: STALLED },
  // US-24: spaces held until the customer confirms. Only holds from before DC-41 (one
  // reply): new holds are confirmed by code and the request goes to Needs review.
  { name: "Space held", values: ["space_held"] },
];

/** Type shortcuts, as in the template. "All types" ticks every type. */
const TYPE_VIEWS: View[] = [
  { name: "All types", values: TYPE_FILTERS },
  { name: "Space requests", values: ["new_space", "change_vehicle", "adjust_space", "cancel_space"] },
  { name: "Billing and cards", values: ["fee_dispute", "card_replacement"] },
  { name: "Not labelled", values: ["other", NO_TYPE] },
];

/** The count rows the Overdue and With accounting switches let through. */
const flagged = (filter: QueueFilter, counts: RequestCount[]) =>
  counts.filter(
    (c) =>
      (!filter.overdue || c.overdue) &&
      (!filter.accounting || c.assigned_group === "accounting"),
  );

export function allTypes(filter: QueueFilter) {
  return filter.types.size === TYPE_FILTERS.length;
}

export function allStatuses(filter: QueueFilter) {
  return filter.statuses.size === ALL_STATUSES.length;
}

/** The number of requests the filter shows. */
export function shownCount(filter: QueueFilter, counts: RequestCount[]) {
  return flagged(filter, counts)
    .filter((c) => filter.types.has(typeOf(c)) && filter.statuses.has(c.status))
    .reduce((n, c) => n + c.count, 0);
}

/** Whether a shortcut is lit: every box of it is ticked (the "all" one only when all are). */
function viewOn(selected: Set<string>, all: string[], view: View) {
  const isAll = selected.size === all.length;
  if (view.values === all) return isAll;
  return !isAll && view.values.every((v) => selected.has(v));
}

/** Press a shortcut: from "all" it picks just its boxes; after that it adds or removes them. */
function pickView(selected: Set<string>, all: string[], view: View): Set<string> {
  if (view.values === all) return new Set(all);
  const on = viewOn(selected, all, view);
  const next = new Set(selected.size === all.length ? [] : selected);
  view.values.forEach((v) => (on ? next.delete(v) : next.add(v)));
  return next.size === 0 ? new Set(all) : next;
}

function toggle(selected: Set<string>, value: string): Set<string> {
  const next = new Set(selected);
  if (next.has(value)) next.delete(value);
  else next.add(value);
  return next;
}

/** The closed list's button text: a shortcut's name, the one choice, or "n of N". */
function choiceText(
  selected: Set<string>,
  views: View[],
  name: (v: string) => string,
  total: number,
  noun: string,
) {
  const view = views.find((v) => same(selected, v.values));
  if (view) return view.name === "All" ? `All ${noun}` : view.name;
  if (selected.size === 1) return name([...selected][0]!);
  return `${selected.size} of ${total} ${noun}`;
}

type Props = {
  filter: QueueFilter;
  counts: RequestCount[];
  onChange: (next: QueueFilter) => void;
  search: string;
  onSearch: (value: string) => void;
  /** Back to every request: all filters and the search cleared. */
  onClear: () => void;
  /** The line under the filters: how many requests are shown. */
  summary: ReactNode;
};

export function QueueFilters({ filter, counts, onChange, search, onSearch, onClear, summary }: Props) {
  const [menu, setMenu] = useState<"type" | "status" | null>(null);

  const shown = flagged(filter, counts);
  const typeCount = (types: string[]) =>
    shown
      .filter((c) => types.includes(typeOf(c)) && filter.statuses.has(c.status))
      .reduce((n, c) => n + c.count, 0);
  const statusCount = (statuses: string[]) =>
    shown
      .filter((c) => statuses.includes(c.status) && filter.types.has(typeOf(c)))
      .reduce((n, c) => n + c.count, 0);

  return (
    <section className="sr-filterbar" aria-label="Filters">
      <div className="sr-fbar">
        <label className="sr-field sr-field-search">
          Search
          <input
            type="search"
            value={search}
            onChange={(e) => onSearch(e.target.value)}
            placeholder="Number, sender or company"
            maxLength={100}
          />
        </label>

        <FilterMenu
          label="Request type"
          groupLabel="Request types"
          buttonText={choiceText(filter.types, TYPE_VIEWS, typeName, TYPE_FILTERS.length, "types")}
          open={menu === "type"}
          onOpen={(open) => setMenu(open ? "type" : null)}
          views={TYPE_VIEWS.map((view) => ({
            name: view.name,
            on: viewOn(filter.types, TYPE_FILTERS, view),
            count: typeCount(view.values),
            pick: () => onChange({ ...filter, types: pickView(filter.types, TYPE_FILTERS, view) }),
          }))}
          pickText="Or tick several types"
          allCount={typeCount(TYPE_FILTERS)}
          pickAll={(on) => onChange({ ...filter, types: new Set(on ? TYPE_FILTERS : []) })}
          options={TYPE_FILTERS.map((type) => ({
            key: type,
            chip: <TypeChip type={type === NO_TYPE ? null : type} />,
            on: filter.types.has(type),
            count: typeCount([type]),
            toggle: () => onChange({ ...filter, types: toggle(filter.types, type) }),
          }))}
        />

        <FilterMenu
          label="Request status"
          groupLabel="Request statuses"
          buttonText={choiceText(
            filter.statuses,
            STATUS_VIEWS,
            (s) => STATUS_NAMES[s] ?? s,
            ALL_STATUSES.length,
            "statuses",
          )}
          open={menu === "status"}
          onOpen={(open) => setMenu(open ? "status" : null)}
          views={STATUS_VIEWS.map((view) => ({
            name: view.name,
            on: viewOn(filter.statuses, ALL_STATUSES, view),
            count: statusCount(view.values),
            pick: () =>
              onChange({ ...filter, statuses: pickView(filter.statuses, ALL_STATUSES, view) }),
          }))}
          pickText="Or tick several statuses"
          allCount={statusCount(ALL_STATUSES)}
          pickAll={(on) => onChange({ ...filter, statuses: new Set(on ? ALL_STATUSES : []) })}
          options={STATUSES.map(([status]) => ({
            key: status,
            chip: <StatusChip status={status} />,
            on: filter.statuses.has(status),
            count: statusCount([status]),
            toggle: () => onChange({ ...filter, statuses: toggle(filter.statuses, status) }),
          }))}
        />

        <label className="sr-check">
          <input
            type="checkbox"
            checked={filter.overdue}
            onChange={() => onChange({ ...filter, overdue: !filter.overdue })}
          />
          Overdue only
        </label>
        <label className="sr-check">
          <input
            type="checkbox"
            checked={filter.accounting}
            onChange={() => onChange({ ...filter, accounting: !filter.accounting })}
          />
          With accounting only
        </label>
        <button type="button" className="sr-clear" onClick={onClear}>
          Clear filters
        </button>
      </div>
      <p className="sr-shown" role="status">
        {summary}
      </p>
    </section>
  );
}

type MenuView = { name: string; on: boolean; count: number; pick: () => void };
type MenuOption = { key: string; chip: ReactNode; on: boolean; count: number; toggle: () => void };

/** A filter list: a button showing the choice, opening quick views and one box per value. */
function FilterMenu({
  label,
  groupLabel,
  buttonText,
  open,
  onOpen,
  views,
  pickText,
  allCount,
  pickAll,
  options,
}: {
  label: string;
  groupLabel: string;
  buttonText: string;
  open: boolean;
  onOpen: (open: boolean) => void;
  views: MenuView[];
  pickText: string;
  /** The requests every box together lets through. */
  allCount: number;
  /** Tick every box (true) or none (false). */
  pickAll: (on: boolean) => void;
  options: MenuOption[];
}) {
  const box = useRef<HTMLDivElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  const allBox = useRef<HTMLInputElement>(null);
  const ticked = options.filter((o) => o.on).length;
  const allOn = ticked === options.length;
  const someOn = ticked > 0 && !allOn;

  // "Select all" is half-ticked when only some boxes are; only the DOM property can say so.
  useEffect(() => {
    if (allBox.current) allBox.current.indeterminate = someOn;
  }, [someOn, open]);

  // A click outside or Escape closes the list; Escape puts focus back on its button.
  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      if (!box.current?.contains(e.target as Node)) onOpen(false);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape") return;
      onOpen(false);
      button.current?.focus();
    };
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [open, onOpen]);

  return (
    <div ref={box} className="sr-field sr-menu">
      <span>{label}</span>
      <button
        ref={button}
        type="button"
        className="sr-menu-btn"
        aria-expanded={open}
        aria-haspopup="true"
        onClick={() => onOpen(!open)}
      >
        <span>{buttonText}</span>
        <span aria-hidden>▾</span>
      </button>
      {open && (
        <div role="group" aria-label={groupLabel} className="sr-menu-pop">
          <div className="sr-menu-sub">Quick views (pick one or more)</div>
          <div className="sr-menu-views">
            {views.map((view) => (
              <button
                key={view.name}
                type="button"
                className="sr-view"
                aria-pressed={view.on}
                onClick={view.pick}
              >
                {view.name} <span>{view.count}</span>
              </button>
            ))}
          </div>
          <div className="sr-menu-sub sr-menu-sep">{pickText}</div>
          <div className="sr-menu-opts">
            <label className="sr-menu-all">
              <input
                ref={allBox}
                type="checkbox"
                checked={allOn}
                aria-checked={someOn ? "mixed" : allOn}
                onChange={() => pickAll(!allOn)}
              />
              <span className="sr-menu-chip">Select all</span>
              <span className="sr-n">{allCount}</span>
            </label>
            {options.map((o) => (
              <label key={o.key}>
                <input type="checkbox" checked={o.on} onChange={o.toggle} />
                <span className="sr-menu-chip">{o.chip}</span>
                <span className="sr-n">{o.count}</span>
              </label>
            ))}
          </div>
          <div className="sr-menu-foot">
            <button
              type="button"
              className="sr-done"
              onClick={() => {
                onOpen(false);
                button.current?.focus();
              }}
            >
              Done
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
