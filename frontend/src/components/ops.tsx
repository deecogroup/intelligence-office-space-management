"use client";

import { Button } from "antd";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { type ReactNode, useEffect } from "react";

/**
 * Building blocks of the staff app UI/UX mock (ui-ux-template.html): flat square chips,
 * a page header with one primary action, bordered panels and stat tiles.
 * Their styles live in globals.css.
 */

const CHIP = {
  active: { background: "#E3F2EA", color: "#1F5E43" },
  inactive: { background: "#EEF3F6", color: "#3E4E5C" },
  info: { background: "#E4EEF1", color: "#2F6F84" },
  warn: { background: "#FBF0DC", color: "#7A4E00" },
  danger: { background: "#FBE4E1", color: "#7A2018" },
  new: { background: "#E3E9F7", color: "#26408A" },
} as const;

export function Chip({
  tone,
  title,
  children,
}: {
  tone: keyof typeof CHIP;
  title?: string;
  children: ReactNode;
}) {
  return (
    <span
      title={title}
      style={{
        ...CHIP[tone],
        display: "inline-block",
        padding: "2px 8px",
        fontSize: 12,
        fontWeight: 600,
        whiteSpace: "nowrap",
      }}
    >
      {children}
    </span>
  );
}

/** Page heading and lead line, with an optional primary action on the right. */
export function SectionHeader({
  title,
  lead,
  addLabel,
  onAdd,
  extra,
}: {
  title: string;
  lead?: ReactNode;
  addLabel?: string;
  onAdd?: () => void;
  /** Secondary actions shown before the primary one. */
  extra?: ReactNode;
}) {
  return (
    <div className="section-header">
      <div>
        <h1>{title}</h1>
        {lead && <p>{lead}</p>}
      </div>
      {(extra || (addLabel && onAdd)) && (
        <div className="section-header-actions">
          {extra}
          {addLabel && onAdd && (
            <Button type="primary" onClick={onAdd}>
              {addLabel}
            </Button>
          )}
        </div>
      )}
    </div>
  );
}

/** White bordered panel with a titled toolbar row above its content. */
export function ListCard({
  title,
  toolbar,
  children,
}: {
  title: string;
  toolbar?: ReactNode;
  children: ReactNode;
}) {
  return (
    <div className="list-card">
      <div className="list-card-head">
        <span>{title}</span>
        {toolbar}
      </div>
      {children}
    </div>
  );
}

/** Plain white panel with padding, for forms and short content. */
export function Panel({ title, children }: { title?: string; children: ReactNode }) {
  return (
    <div className="panel">
      {title && <h2>{title}</h2>}
      {children}
    </div>
  );
}

export function StatTile({ label, value, loading }: { label: string; value: ReactNode; loading?: boolean }) {
  return (
    <div className="stat-tile">
      <span>{label}</span>
      <strong>{loading ? "…" : value}</strong>
    </div>
  );
}

/** Client-side redirect: the static export cannot redirect on the server. */
export function RedirectTo({ href }: { href: string }) {
  const router = useRouter();
  useEffect(() => router.replace(href), [router, href]);
  return null;
}

/**
 * Tabs across the top of an Ops Hub page whose views are separate routes (for example
 * Parking spaces: Spaces, Usage, Registration). Each tab is a link; the open one is marked.
 * Only the tab's own path is marked, not paths under it: Data import's first tab is
 * "/admin/import" and its other tabs live under it (#79). The static export adds a
 * trailing slash, which is ignored.
 */
export function PageTabs({ label, tabs }: { label: string; tabs: { href: string; label: string }[] }) {
  const pathname = usePathname().replace(/(.)\/$/, "$1");
  return (
    <nav aria-label={label} className="page-tabs">
      {tabs.map((tab) => (
        <Link key={tab.href} href={tab.href} aria-current={pathname === tab.href ? "page" : undefined}>
          {tab.label}
        </Link>
      ))}
    </nav>
  );
}

export const SPACES_TABS = [
  { href: "/admin/zones", label: "Zones" },
  { href: "/admin/spaces", label: "Spaces" },
  { href: "/admin/usage", label: "Usage by day" },
  { href: "/admin/registration", label: "Registration" },
];

export const IMPORT_TABS = [
  { href: "/admin/import", label: "Whole workbook" },
  { href: "/admin/import/companies", label: "Companies" },
  { href: "/admin/import/members", label: "Members" },
  { href: "/admin/import/vehicles", label: "Vehicles" },
  { href: "/admin/import/spaces", label: "Parking spaces" },
  { href: "/admin/import/parking-list", label: "Monthly parking list" },
];

export const SETTINGS_TABS = [
  { href: "/admin/settings", label: "Rates and offers" },
  { href: "/admin/staff-notifications", label: "Staff notifications" },
  { href: "/admin/blocked-senders", label: "Blocked senders" },
];
