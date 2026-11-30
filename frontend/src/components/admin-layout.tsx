"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import type { ReactNode } from "react";

// Ops Hub left menu of the staff app UI/UX mock (ui-guide.md, Look), built screens only.
export const ADMIN_GROUPS = [
  {
    label: "Customers",
    links: [
      { href: "/admin/companies", label: "Customer companies" },
      { href: "/admin/members", label: "Members" },
      { href: "/admin/vehicles", label: "Vehicles" },
      { href: "/admin/import", label: "Import parking list" },
      { href: "/admin/member-import", label: "Import members" },
    ],
  },
  {
    label: "Parking",
    links: [
      { href: "/admin/spaces", label: "Parking spaces" },
      { href: "/admin/usage", label: "Parking usage" },
      { href: "/admin/registration", label: "Parking registration" },
      { href: "/admin/cards", label: "Parking cards" },
    ],
  },
  {
    label: "Billing",
    links: [{ href: "/admin/notices", label: "Payment notices" }],
  },
  {
    label: "Settings",
    links: [{ href: "/admin/staff-notifications", label: "Staff notifications" }],
  },
];

export function AdminLayout({ children }: { children: ReactNode }) {
  const pathname = usePathname();
  return (
    <div className="admin-layout">
      <aside aria-label="Ops Hub sections" className="admin-side">
        {ADMIN_GROUPS.map((group) => (
          <nav key={group.label} aria-label={group.label} className="admin-side-group">
            <span className="admin-side-label">{group.label}</span>
            {group.links.map(({ href, label }) => (
              <Link key={href} href={href} aria-current={pathname.startsWith(href) ? "page" : undefined}>
                {label}
              </Link>
            ))}
          </nav>
        ))}
      </aside>
      <div className="admin-main">{children}</div>
    </div>
  );
}
