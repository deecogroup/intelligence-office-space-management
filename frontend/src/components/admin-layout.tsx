"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import type { ReactNode } from "react";
import { OpsCompanyProvider, useOpsCompany } from "./ops-company";

/**
 * Ops Hub left menu, as the "Ops Hub" board of ui-ux-template.html: Operation (for all
 * companies), then Customers with a company picker that scopes the pages under it.
 * `also` lists the pages shown as tabs of an item, so the item stays lit on them.
 */
type Item = { href: string; label: string; also?: string[] };

export const OPERATION_ITEMS: Item[] = [
  { href: "/admin/staff", label: "Staff allowed list" },
  { href: "/admin/settings", label: "Rates and settings", also: ["/admin/staff-notifications"] },
  { href: "/admin/companies", label: "Customer companies" },
  { href: "/admin/import", label: "Data import", also: ["/admin/member-import"] },
];

export const CUSTOMER_ITEMS: Item[] = [
  { href: "/admin/members", label: "Members" },
  { href: "/admin/vehicles", label: "Vehicles" },
  { href: "/admin/spaces", label: "Parking spaces", also: ["/admin/usage", "/admin/registration"] },
  { href: "/admin/cards", label: "Parking cards" },
  { href: "/admin/notices", label: "Payment notices" },
];

function MenuLinks({ items, label }: { items: Item[]; label: string }) {
  const pathname = usePathname();
  const lit = (item: Item) => [item.href, ...(item.also ?? [])].some((h) => pathname.startsWith(h));
  return (
    <nav aria-label={label} className="admin-side-group">
      {items.map((item) => (
        <Link key={item.href} href={item.href} aria-current={lit(item) ? "page" : undefined}>
          {item.label}
        </Link>
      ))}
    </nav>
  );
}

function CompanyPicker() {
  const { company, companies, setCompanyId } = useOpsCompany();
  return (
    <div className="admin-side-customers">
      <span className="admin-side-title">Customers</span>
      <label className="admin-side-pick">
        Choose a customer company
        <select value={company?.id ?? ""} onChange={(e) => setCompanyId(e.target.value || null)}>
          <option value="">All companies</option>
          {companies.map((c) => (
            <option key={c.id} value={c.id}>
              {c.name}
            </option>
          ))}
        </select>
      </label>
      {company && (
        <div className="admin-side-note" role="status">
          The items below show {company.name} only.{" "}
          <button type="button" onClick={() => setCompanyId(null)}>
            Show all companies
          </button>
        </div>
      )}
    </div>
  );
}

export function AdminLayout({ children }: { children: ReactNode }) {
  return (
    <OpsCompanyProvider>
      <div className="admin-layout">
        <aside aria-label="Ops Hub sections" className="admin-side">
          <span className="admin-side-title">Operation</span>
          <span className="admin-side-sub">For all companies</span>
          <MenuLinks items={OPERATION_ITEMS} label="Operation" />
          <CompanyPicker />
          <MenuLinks items={CUSTOMER_ITEMS} label="Customers" />
        </aside>
        <div className="admin-main">{children}</div>
      </div>
    </OpsCompanyProvider>
  );
}
