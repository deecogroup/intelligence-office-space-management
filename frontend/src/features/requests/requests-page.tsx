"use client";

import { App } from "antd";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import {
  type CSSProperties,
  type KeyboardEvent as ReactKeyboardEvent,
  type PointerEvent as ReactPointerEvent,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { tenantRequest, useDevTenant } from "@/features/dev-tenant";
import { AccountingChip, AiCheckingChip, OverdueChip, StatusChip, TypeChip } from "./chips";
import {
  ALL_FILTER,
  QueueFilters,
  type QueueFilter,
  allStatuses,
  allTypes,
  shownCount,
} from "./queue-filters";
import { RequestDetailPanel } from "./request-detail";
import { RequestReview } from "./review";
import {
  GROUP_STATUSES,
  type RequestCount,
  type RequestListItem,
  type StatusGroup,
  TYPE_FILTERS,
  formatAge,
  formatDateTime,
} from "./types";

/** The most rows one call returns (the API's limit). */
const PAGE = 100;
/** How often the queue is checked again while the AI works on a shown request. */
const QUEUE_AI_POLL_MS = 10000;
/** How often the queue is checked otherwise, for new emails and replies sent automatically. */
const QUEUE_POLL_MS = 15000;

/**
 * Service requests (ui-guide.md; the "Service requests" board of ui-ux-template.html): the
 * filter bar across the top, then one list, newest customer message first, with the selected
 * request beside it. The page fills the window and the list and the request scroll on their
 * own; the bar between them resizes the list. The open request is in the URL (`?request=`), so a link
 * from a staff email (US-16) opens it; `?group=` (older links) starts the status filter on
 * that group's statuses.
 */
export function RequestsPage() {
  const { message } = App.useApp();
  const params = useSearchParams();
  const router = useRouter();
  const pathname = usePathname();
  const [tenantId] = useDevTenant();

  const [filter, setFilter] = useState<QueueFilter>(() => {
    const group = params.get("group") as StatusGroup | null;
    return group && group in GROUP_STATUSES
      ? {
          types: new Set(TYPE_FILTERS),
          statuses: new Set(GROUP_STATUSES[group]),
          overdue: false,
          accounting: false,
        }
      : ALL_FILTER;
  });
  const [search, setSearch] = useState("");
  const [query, setQuery] = useState("");
  const [counts, setCounts] = useState<RequestCount[]>([]);
  const [rows, setRows] = useState<RequestListItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [reloading, setReloading] = useState(false);
  const [listWidth, setListWidth] = useListWidth();

  // Search waits until typing pauses, so each key press is not a call.
  useEffect(() => {
    const timer = setTimeout(() => setQuery(search.trim()), 300);
    return () => clearTimeout(timer);
  }, [search]);

  const listPath = useMemo(() => {
    const q = new URLSearchParams({ limit: String(PAGE) });
    if (!allStatuses(filter)) filter.statuses.forEach((s) => q.append("status", s));
    if (!allTypes(filter)) filter.types.forEach((t) => q.append("type", t));
    if (query) q.set("q", query);
    if (filter.overdue) q.set("overdue", "true");
    if (filter.accounting) q.set("assigned", "accounting");
    return `/v1/requests?${q}`;
  }, [filter, query]);

  // Filter clicks and typing can start calls close together; only the latest call's answer
  // is shown, so a slow older answer never overwrites a newer one.
  const latestCall = useRef(0);
  const fetchData = useCallback(() => {
    const call = ++latestCall.current;
    const countsPath = query
      ? `/v1/requests/counts?${new URLSearchParams({ q: query })}`
      : "/v1/requests/counts";
    const nothing = filter.statuses.size === 0 || filter.types.size === 0;
    return Promise.all([
      tenantRequest<RequestCount[]>(tenantId, countsPath),
      nothing ? Promise.resolve([]) : tenantRequest<RequestListItem[]>(tenantId, listPath),
    ])
      .then(([nextCounts, nextRows]) => {
        if (call !== latestCall.current) return;
        setCounts(nextCounts);
        setRows(nextRows);
      })
      .catch(() => {
        if (call === latestCall.current) message.error("Could not load the requests.");
      })
      .finally(() => {
        if (call === latestCall.current) setLoading(false);
      });
  }, [tenantId, listPath, query, filter, message]);

  useEffect(() => {
    void fetchData();
  }, [fetchData]);

  // The list checks itself again (DC-74): new customer emails and replies sent automatically
  // (DC-41) show without a reload; more often while the AI works on a shown request. Only
  // while the tab is shown, and at once when staff come back to it.
  const aiBusy = rows.some((r) => r.ai_pending);
  useEffect(() => {
    const every = aiBusy ? QUEUE_AI_POLL_MS : QUEUE_POLL_MS;
    const timer = setInterval(() => {
      if (document.visibilityState === "visible") void fetchData();
    }, every);
    const onShow = () => {
      if (document.visibilityState === "visible") void fetchData();
    };
    document.addEventListener("visibilitychange", onShow);
    return () => {
      clearInterval(timer);
      document.removeEventListener("visibilitychange", onShow);
    };
  }, [aiBusy, fetchData]);

  const select = (id: string | null, push = false, review = false) => {
    const next = new URLSearchParams(params.toString());
    next.delete("group");
    if (id) next.set("request", id);
    else next.delete("request");
    if (review) next.set("review", "1");
    else next.delete("review");
    const url = next.size ? `${pathname}?${next}` : pathname;
    if (push) router.push(url, { scroll: false });
    else router.replace(url, { scroll: false });
  };

  // Without a choice in the URL the first row is open, as in the mockup.
  const openId = params.get("request") ?? rows[0]?.id ?? null;
  // What the list knows of the open request: when it changes (a reply sent, a new email, a
  // new status), the open request loads again.
  const openRow = rows.find((r) => r.id === openId);
  const openVersion = openRow
    ? `${openRow.status}|${openRow.message_count}|${openRow.last_message_at}|${openRow.ai_pending}`
    : null;
  const total = counts.reduce((n, c) => n + c.count, 0);
  const shown = shownCount(filter, counts);

  const reload = () => {
    setReloading(true);
    void fetchData().finally(() => setReloading(false));
  };

  const reset = () => {
    setFilter(ALL_FILTER);
    setSearch("");
    setQuery(""); // no typing pause to wait for
  };

  const empty = (
    <div className="sr-empty">
      {total === 0 && !query ? (
        <b>No requests yet.</b>
      ) : (
        <>
          <b>No requests match these filters.</b>
          <br />
          <button type="button" className="sr-link" onClick={reset}>
            Show all requests
          </button>
        </>
      )}
    </div>
  );

  // The review screen for the open request (Approve allocation, Review change) takes the page.
  if (openId && params.get("review") === "1") {
    return (
      <RequestReview
        key={`${tenantId}:${openId}:review`}
        tenantId={tenantId}
        requestId={openId}
        onBack={() => select(openId)}
        onChanged={() => void fetchData()}
      />
    );
  }

  return (
    <div className="sr-page">
      <QueueFilters
        filter={filter}
        counts={counts}
        onChange={(next) => {
          setFilter(next);
          select(null);
        }}
        search={search}
        onSearch={setSearch}
        onClear={() => {
          reset();
          select(null);
        }}
        summary={
          loading
            ? "Loading…"
            : `Showing ${shown} of ${total} requests, newest customer message first.${
                shown > rows.length ? ` The first ${rows.length} are listed.` : ""
              } Counts in the lists show what the other filter leaves.`
        }
      />

      <div className="sr-split" style={{ "--sr-list-w": `${listWidth}px` } as CSSProperties}>
      <section className="sr-listpane" aria-label="Request list">
        <div className="sr-lhead">
          <h1>Service requests</h1>
          <button
            type="button"
            className="sr-reload"
            aria-label="Reload the requests"
            title="Reload the requests"
            aria-busy={reloading}
            onClick={reload}
          >
            <svg width="18" height="18" viewBox="0 0 24 24" aria-hidden="true" focusable="false">
              <path
                d="M20 12a8 8 0 1 1-2.34-5.66M20 4v5h-5"
                fill="none"
                stroke="currentColor"
                strokeWidth="2"
                strokeLinecap="round"
                strokeLinejoin="round"
              />
            </svg>
          </button>
        </div>

        <div className="sr-list">
          {!loading && rows.length === 0
            ? empty
            : rows.map((row) => (
                <button
                  key={row.id}
                  type="button"
                  className="sr-row"
                  aria-pressed={row.id === openId}
                  onClick={() => select(row.id, true)}
                >
                  <span className="sr-row-t">
                    <b>#{row.request_number}</b>
                    <span title={formatDateTime(row.last_message_at)}>{formatAge(row.last_message_at)}</span>
                  </span>
                  <span className="sr-row-c">
                    <StatusChip status={row.status} />
                    {row.overdue && <OverdueChip />}
                    {row.assigned_group === "accounting" && <AccountingChip />}
                    {row.ai_pending && <AiCheckingChip pending={row.ai_pending} />}
                    <TypeChip type={row.type} />
                    {row.message_count > 1 && <span className="sr-note">{row.message_count} messages</span>}
                  </span>
                  <span className="sr-row-co">{row.company_name ?? "Not matched to a member"}</span>
                  <span className="sr-row-s">
                    {row.summary_en ?? row.subject ?? (row.has_text ? "Not read yet." : "No text.")}
                  </span>
                </button>
              ))}
        </div>
      </section>

      <ListResizer width={listWidth} onChange={setListWidth} />

      <div className="sr-detail" role="region" aria-label="Request detail">
        {openId ? (
          <RequestDetailPanel
            key={`${tenantId}:${openId}`}
            tenantId={tenantId}
            requestId={openId}
            version={openVersion}
            onChanged={() => void fetchData()}
            onReview={() => select(openId, true, true)}
          />
        ) : (
          !loading && (
            <div className="sr-noselect" role="status">
              {total === 0 && !query ? (
                <b>No requests yet.</b>
              ) : (
                <>
                  <b>No details to show</b>
                  <span>No requests match these filters, so there is nothing to open.</span>
                  <button type="button" className="sr-btn" onClick={reset}>
                    Clear filters
                  </button>
                </>
              )}
            </div>
          )
        )}
      </div>
      </div>
    </div>
  );
}

const LIST_MIN = 320;
const LIST_MAX = 820;
const LIST_DEFAULT = 520;
const LIST_KEY = "sr-list-width";
const clampWidth = (w: number) => Math.max(LIST_MIN, Math.min(LIST_MAX, Math.round(w)));

/** The list's width: what this staff member last dragged it to, kept in this browser. */
function useListWidth(): [number, (w: number) => void] {
  const [width, setWidth] = useState(() => {
    try {
      const saved = Number(localStorage.getItem(LIST_KEY));
      return saved ? clampWidth(saved) : LIST_DEFAULT;
    } catch {
      // No storage (private window, or the static build): the default width.
      return LIST_DEFAULT;
    }
  });
  const change = useCallback((w: number) => {
    const next = clampWidth(w);
    setWidth(next);
    try {
      localStorage.setItem(LIST_KEY, String(next));
    } catch {
      // Not kept; the width still changes for now.
    }
  }, []);
  return [width, change];
}

/** The bar between the list and the detail: drag it, or use the left and right arrow keys. */
function ListResizer({ width, onChange }: { width: number; onChange: (w: number) => void }) {
  const onPointerDown = (e: ReactPointerEvent<HTMLDivElement>) => {
    e.preventDefault();
    const x0 = e.clientX;
    const w0 = width;
    const move = (ev: PointerEvent) => onChange(w0 + ev.clientX - x0);
    const up = () => {
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", up);
    };
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", up);
  };
  const onKeyDown = (e: ReactKeyboardEvent<HTMLDivElement>) => {
    if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
    e.preventDefault();
    onChange(width + (e.key === "ArrowRight" ? 20 : -20));
  };
  return (
    <div
      role="separator"
      aria-orientation="vertical"
      aria-label="Resize the request list. Drag, or use the left and right arrow keys."
      aria-valuenow={width}
      aria-valuemin={LIST_MIN}
      aria-valuemax={LIST_MAX}
      tabIndex={0}
      title="Drag to resize the list and the detail"
      className="sr-resizer"
      onPointerDown={onPointerDown}
      onKeyDown={onKeyDown}
    />
  );
}
