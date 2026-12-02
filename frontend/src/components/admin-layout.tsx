"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { type ReactNode, useEffect, useState } from "react";
import { tenantRequest, useDevTenant } from "@/features/dev-tenant";
import { type OpsCompany, OpsCompanyProvider, useOpsCompany } from "./ops-company";

/**
 * Ops Hub left menu, as the "Ops Hub" board of ui-ux-template.html: Operation (for all
 * companies), then Customers with a company picker that scopes the pages under it.
 * `also` lists the pages shown as tabs of an item, so the item stays lit on them.
 */
type Item = { href: string; label: string; also?: string[]; count?: CountKey };
type CountKey = "companies" | "members" | "vehicles" | "spaces" | "cards";
type Count = { text: string; title: string };

export const OPERATION_ITEMS: Item[] = [
  { href: "/admin/staff", label: "Staff allowed list" },
  { href: "/admin/settings", label: "Rates and settings", also: ["/admin/staff-notifications"] },
  { href: "/admin/companies", label: "Customer companies", count: "companies" },
  { href: "/admin/import", label: "Data import", also: ["/admin/member-import"] },
];

export const CUSTOMER_ITEMS: Item[] = [
  { href: "/admin/members", label: "Members", count: "members" },
  { href: "/admin/vehicles", label: "Vehicles", count: "vehicles" },
  {
    href: "/admin/spaces",
    label: "Parking spaces",
    also: ["/admin/zones", "/admin/usage", "/admin/registration"],
    count: "spaces",
  },
  { href: "/admin/cards", label: "Parking cards", count: "cards" },
  { href: "/admin/notices", label: "Payment notices" },
];

type Zone = { vehicle_type: "car" | "scooter"; space_count: number };
type HeldSpace = { vehicle_type: "car" | "scooter" };

const spaces = (n: number) => `${n} ${n === 1 ? "space" : "spaces"}`;
const carsAndScooters = (cars: number, scooters: number, where: string): Count => ({
  text: `${cars} + ${scooters}`,
  title: `${spaces(cars)} for cars and ${spaces(scooters)} for scooters ${where}`,
});

/**
 * The numbers beside the menu items, as in the template: companies, then members, vehicles,
 * car + scooter spaces and active cards, of the chosen company when there is one. Read again on every
 * page change, so a member added on one page shows on the next.
 */
function useMenuCounts(company: OpsCompany | null, companies: OpsCompany[]) {
  const [tenantId] = useDevTenant();
  const pathname = usePathname();
  const [counts, setCounts] = useState<Partial<Record<CountKey, Count>>>({});

  useEffect(() => {
    let live = true;
    const scope = company ? `?${new URLSearchParams({ company_id: company.id })}` : "";
    const plain = (n: number, one: string, many: string): Count => ({
      text: String(n),
      title: `${n} ${n === 1 ? one : many}${company ? ` at ${company.name}` : ""}`,
    });
    const count = (path: string) => tenantRequest<unknown[]>(tenantId, path).then((rows) => rows.length);
    const spaceCount: Promise<Count> = company
      ? tenantRequest<HeldSpace[]>(tenantId, `/v1/parking/spaces${scope}`).then((rows) =>
          carsAndScooters(
            rows.filter((s) => s.vehicle_type === "car").length,
            rows.filter((s) => s.vehicle_type === "scooter").length,
            `held by ${company.name} today`,
          ),
        )
      : tenantRequest<Zone[]>(tenantId, "/v1/parking/zones").then((zones) => {
          const sum = (type: Zone["vehicle_type"]) =>
            zones.filter((z) => z.vehicle_type === type).reduce((n, z) => n + z.space_count, 0);
          return carsAndScooters(sum("car"), sum("scooter"), "in all zones");
        });
    // Active cards: issued and in use (cards in stock belong to no company).
    const activeCards = company
      ? count(`/v1/parking/cards?${new URLSearchParams({ company_id: company.id, status: "active", limit: "1000" })}`)
      : tenantRequest<{ counts: { active: number } }>(tenantId, "/v1/parking/cards/summary").then(
          (summary) => summary.counts.active,
        );
    Promise.all([
      count(`/v1/directory/members${scope}`),
      count(`/v1/directory/vehicles${scope}`),
      spaceCount,
      activeCards,
    ])
      .then(([members, vehicles, held, cards]) => {
        if (!live) return;
        setCounts({
          members: plain(members, "member", "members"),
          vehicles: plain(vehicles, "vehicle", "vehicles"),
          spaces: held,
          cards: plain(cards, "active card", "active cards"),
        });
      })
      // No numbers rather than wrong ones.
      .catch(() => live && setCounts({}));
    return () => {
      live = false;
    };
  }, [tenantId, company, pathname]);

  // Until the company list has arrived there is no number to show (not "0").
  return companies.length
    ? { ...counts, companies: { text: String(companies.length), title: `${companies.length} active companies` } }
    : counts;
}

function MenuLinks({
  items,
  label,
  counts,
}: {
  items: Item[];
  label: string;
  counts: Partial<Record<CountKey, Count>>;
}) {
  const pathname = usePathname();
  // The page itself or a page under it: "/admin/staff" must not light up on
  // "/admin/staff-notifications" (#73).
  const lit = (item: Item) =>
    [item.href, ...(item.also ?? [])].some((h) => pathname === h || pathname.startsWith(`${h}/`));
  return (
    <nav aria-label={label} className="admin-side-group">
      {items.map((item) => {
        const count = item.count ? counts[item.count] : undefined;
        return (
          <Link key={item.href} href={item.href} aria-current={lit(item) ? "page" : undefined}>
            <span>{item.label}</span>
            {count && (
              <span className="admin-side-count" title={count.title}>
                <span aria-hidden>{count.text}</span>
                <span className="sr-visually-hidden">, {count.title}</span>
              </span>
            )}
          </Link>
        );
      })}
    </nav>
  );
}

function Sidebar() {
  const { company, companies } = useOpsCompany();
  const counts = useMenuCounts(company, companies);
  return (
    <aside aria-label="Ops Hub sections" className="admin-side">
      <span className="admin-side-title">Operation</span>
      <span className="admin-side-sub">For all companies</span>
      <MenuLinks items={OPERATION_ITEMS} label="Operation" counts={counts} />
      <CompanyPicker />
      <MenuLinks items={CUSTOMER_ITEMS} label="Customers" counts={counts} />
    </aside>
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
        <Sidebar />
        <div className="admin-main">{children}</div>
      </div>
    </OpsCompanyProvider>
  );
}
