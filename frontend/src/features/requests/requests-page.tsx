"use client";

import { App } from "antd";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { tenantRequest, useDevTenant } from "@/features/dev-tenant";
import { OverdueChip, StatusChip, TypeChip } from "./chips";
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
/** The reload icon spins at least this long, so a fast reload is still seen. */
const MIN_SPIN_MS = 600;

/**
 * Service requests (ui-guide.md): one list, filtered, newest customer message first, with
 * the selected request beside it. The open request is in the URL (`?request=`), so a link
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
      ? { types: new Set(TYPE_FILTERS), statuses: new Set(GROUP_STATUSES[group]), overdue: false }
      : ALL_FILTER;
  });
  const [search, setSearch] = useState("");
  const [query, setQuery] = useState("");
  const [counts, setCounts] = useState<RequestCount[]>([]);
  const [rows, setRows] = useState<RequestListItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [reloading, setReloading] = useState(false);
  // Bumped by the reload button, so the open request loads again too.
  const [reloadToken, setReloadToken] = useState(0);
  const [reloadedAt, setReloadedAt] = useState<Date | null>(null);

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
  const total = counts.reduce((n, c) => n + c.count, 0);
  const shown = shownCount(filter, counts);

  // The list, the counts and the open request load again. A local reload takes a few
  // milliseconds, so the icon spins for at least MIN_SPIN_MS and the list fades meanwhile;
  // the count line then says when it was updated.
  const reload = () => {
    if (reloading) return;
    setReloading(true);
    setReloadToken((n) => n + 1);
    const started = Date.now();
    void fetchData().finally(() => {
      const rest = Math.max(0, MIN_SPIN_MS - (Date.now() - started));
      setTimeout(() => {
        setReloading(false);
        setReloadedAt(new Date());
      }, rest);
    });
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
    <div className="sr-layout">
      <section className="sr-listpane" aria-label="Request list">
        {/* Title, tenant and filters stay at the top; only the list below scrolls. */}
        <div className="sr-listhead">
          <div className="sr-lhead">
            <h1>Service requests</h1>
            <button
              type="button"
              className="sr-reload"
              aria-label={reloading ? "Reloading the requests" : "Reload the requests"}
              title={reloading ? "Reloading…" : "Reload the requests"}
              aria-busy={reloading}
              disabled={reloading}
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

          <QueueFilters
            filter={filter}
            counts={counts}
            onChange={(next) => {
              setFilter(next);
              select(null);
            }}
          />

          {/* Search sits under the filter box, so it stays visible when the filters are hidden. */}
          <div className="sr-search">
            <input
              type="search"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="Search request number, sender or company"
              aria-label="Search requests"
              maxLength={100}
            />
          </div>

          <div className="sr-count" role="status">
            {loading
              ? "Loading…"
              : reloading
                ? "Reloading…"
                : `${shown} of ${total} requests shown · newest customer message first${
                    shown > rows.length ? ` · first ${rows.length} listed` : ""
                  }${
                    reloadedAt
                      ? ` · updated ${reloadedAt.toLocaleTimeString("en-GB")}`
                      : ""
                  }`}
          </div>
        </div>

        <div className={reloading ? "sr-list sr-reloading" : "sr-list"} aria-busy={reloading}>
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

      <main className="sr-detail">
        {openId ? (
          <RequestDetailPanel
            key={`${tenantId}:${openId}`}
            tenantId={tenantId}
            requestId={openId}
            onChanged={() => void fetchData()}
            onReview={() => select(openId, true, true)}
            reloadToken={reloadToken}
          />
        ) : (
          !loading && empty
        )}
      </main>
    </div>
  );
}
