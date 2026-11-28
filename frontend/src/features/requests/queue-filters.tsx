"use client";

import { type ReactNode, useState } from "react";
import { AccountingChip, OverdueChip, StatusChip } from "./chips";
import {
  ALL_STATUSES,
  NO_TYPE,
  QUICK_VIEWS,
  type RequestCount,
  STATUSES,
  TYPE_FILTERS,
  typeName,
} from "./types";

/**
 * The queue's two filters (ui-guide.md, Service requests > Filters). The rules:
 * - Choosing request types sets the statuses to those that have requests of those types;
 *   back to All types selects every status again. Choosing statuses never changes types.
 * - Each count follows the other filter: a type's count is its requests in the selected
 *   statuses, a status's count its requests of the selected types.
 * - A quick view is a shortcut that ticks statuses; it lights up when the ticks match it.
 * Counts come from `GET /requests/counts` (requests per status and type), so they cover
 * every request, not only the rows loaded.
 * - "Overdue only" (US-18) narrows both filters to requests flagged Overdue.
 * - "With accounting only" (US-15) narrows both filters to requests assigned to accounting.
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

export function quickViewName(filter: QueueFilter): string | null {
  return QUICK_VIEWS.find((q) => same(filter.statuses, q.statuses))?.name ?? null;
}

/** The number of requests the filter shows. */
export function shownCount(filter: QueueFilter, counts: RequestCount[]) {
  return flagged(filter, counts)
    .filter((c) => filter.types.has(typeOf(c)) && filter.statuses.has(c.status))
    .reduce((n, c) => n + c.count, 0);
}

function chooseType(filter: QueueFilter, type: string, counts: RequestCount[]): QueueFilter {
  let types: Set<string>;
  if (type === "ALL") types = new Set(TYPE_FILTERS);
  // From All, a click picks just that type; after that, clicks add or remove types.
  else if (allTypes(filter)) types = new Set([type]);
  else {
    types = new Set(filter.types);
    if (types.has(type)) types.delete(type);
    else types.add(type);
    if (types.size === 0) types = new Set(TYPE_FILTERS);
  }
  const statuses =
    types.size === TYPE_FILTERS.length
      ? new Set(ALL_STATUSES)
      : new Set(counts.filter((c) => types.has(typeOf(c))).map((c) => c.status));
  return { ...filter, types, statuses };
}

function chooseQuickView(filter: QueueFilter, name: string): QueueFilter {
  const view = QUICK_VIEWS.find((q) => q.name === name)!;
  // Pressing the lit quick view again turns it off (back to every status).
  const off = quickViewName(filter) === name && name !== "All";
  return { ...filter, statuses: new Set(off ? ALL_STATUSES : view.statuses) };
}

function toggleStatus(filter: QueueFilter, status: string): QueueFilter {
  const statuses = new Set(filter.statuses);
  if (statuses.has(status)) statuses.delete(status);
  else statuses.add(status);
  return { ...filter, statuses };
}

type Props = {
  filter: QueueFilter;
  counts: RequestCount[];
  onChange: (next: QueueFilter) => void;
};

export function QueueFilters({ filter, counts, onChange }: Props) {
  // Hidden at first, so the list has the room; the header still shows the current selection.
  const [open, setOpen] = useState(false);
  const [typesOpen, setTypesOpen] = useState(true);
  const [statusesOpen, setStatusesOpen] = useState(true);

  const shown = flagged(filter, counts);
  const typeCount = (type: string) =>
    shown
      .filter((c) => typeOf(c) === type && filter.statuses.has(c.status))
      .reduce((n, c) => n + c.count, 0);
  const statusCount = (statuses: string[]) =>
    shown
      .filter((c) => statuses.includes(c.status) && filter.types.has(typeOf(c)))
      .reduce((n, c) => n + c.count, 0);
  const inStatuses = shown
    .filter((c) => filter.statuses.has(c.status))
    .reduce((n, c) => n + c.count, 0);
  const overdueCount = counts
    .filter(
      (c) =>
        c.overdue &&
        (!filter.accounting || c.assigned_group === "accounting") &&
        filter.types.has(typeOf(c)) &&
        filter.statuses.has(c.status),
    )
    .reduce((n, c) => n + c.count, 0);
  const accountingCount = counts
    .filter(
      (c) =>
        c.assigned_group === "accounting" &&
        (!filter.overdue || c.overdue) &&
        filter.types.has(typeOf(c)) &&
        filter.statuses.has(c.status),
    )
    .reduce((n, c) => n + c.count, 0);

  const quick = quickViewName(filter);
  const typeHead = allTypes(filter) ? "All" : `${filter.types.size} of ${TYPE_FILTERS.length}`;
  const statusHead = quick ?? `${filter.statuses.size} of ${ALL_STATUSES.length}`;

  return (
    <section className="sr-filters" aria-label="Filters">
      <div className="sr-fhead">
        <span>
          <b>Filters</b> · Status: {statusHead} · Type: {typeHead}
          {filter.overdue && " · Overdue only"}
          {filter.accounting && " · With accounting only"}
        </span>
        <Toggle open={open} onClick={() => setOpen(!open)} label="filters" />
      </div>
      {open && (
        <div className="sr-fbody">
          <div className="sr-box">
            <div className="sr-boxhead">
              <span>
                Request type<em>{typeHead}</em>
              </span>
              <Toggle open={typesOpen} onClick={() => setTypesOpen(!typesOpen)} label="request types" />
            </div>
            {typesOpen && (
              <div className="sr-boxbody">
                <div className="sr-fbtns">
                  <FilterButton
                    pressed={allTypes(filter)}
                    onClick={() => onChange(chooseType(filter, "ALL", counts))}
                    count={inStatuses}
                  >
                    All
                  </FilterButton>
                  {TYPE_FILTERS.map((type) => (
                    <FilterButton
                      key={type}
                      pressed={filter.types.has(type)}
                      onClick={() => onChange(chooseType(filter, type, counts))}
                      count={typeCount(type)}
                    >
                      {typeName(type)}
                    </FilterButton>
                  ))}
                </div>
              </div>
            )}
          </div>

          <div className="sr-box sr-box-status">
            <div className="sr-boxhead">
              <span>
                Request status<em>{statusHead}</em>
              </span>
              <Toggle
                open={statusesOpen}
                onClick={() => setStatusesOpen(!statusesOpen)}
                label="request statuses"
              />
            </div>
            {statusesOpen && (
              <div className="sr-boxbody">
                <div className="sr-fbtns">
                  {QUICK_VIEWS.map((view) => (
                    <FilterButton
                      key={view.name}
                      pressed={quick === view.name}
                      onClick={() => onChange(chooseQuickView(filter, view.name))}
                      count={statusCount(view.statuses)}
                    >
                      {view.name}
                    </FilterButton>
                  ))}
                </div>
                <div className="sr-sub">Requests no one acted on after two reminders</div>
                <div className="sr-fbtns">
                  <FilterButton
                    pressed={filter.overdue}
                    onClick={() => onChange({ ...filter, overdue: !filter.overdue })}
                    count={overdueCount}
                  >
                    <OverdueChip /> only
                  </FilterButton>
                </div>
                <div className="sr-sub">Fee disputes waiting for accounting</div>
                <div className="sr-fbtns">
                  <FilterButton
                    pressed={filter.accounting}
                    onClick={() => onChange({ ...filter, accounting: !filter.accounting })}
                    count={accountingCount}
                  >
                    <AccountingChip /> only
                  </FilterButton>
                </div>
                <div className="sr-sub">Or pick statuses</div>
                <div className="sr-checks">
                  {STATUSES.map(([status]) => (
                    <label key={status}>
                      <input
                        type="checkbox"
                        checked={filter.statuses.has(status)}
                        onChange={() => onChange(toggleStatus(filter, status))}
                      />
                      <StatusChip status={status} />
                      <span className="sr-n">{statusCount([status])}</span>
                    </label>
                  ))}
                </div>
              </div>
            )}
          </div>

        </div>
      )}
    </section>
  );
}

function Toggle({ open, onClick, label }: { open: boolean; onClick: () => void; label: string }) {
  return (
    <button
      type="button"
      className="sr-toggle"
      aria-expanded={open}
      aria-label={`${open ? "Hide" : "Show"} ${label}`}
      onClick={onClick}
    >
      {open ? "Hide" : "Show"}
    </button>
  );
}

function FilterButton({
  pressed,
  onClick,
  count,
  children,
}: {
  pressed: boolean;
  onClick: () => void;
  count: number;
  children: ReactNode;
}) {
  return (
    <button type="button" className="sr-fb" aria-pressed={pressed} onClick={onClick}>
      {children} <b>{count}</b>
    </button>
  );
}
