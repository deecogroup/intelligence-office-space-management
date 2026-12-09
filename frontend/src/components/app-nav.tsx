"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

// Top navigation of the staff app UI/UX mock (ui-guide.md, Look). Ops Hub covers every page
// under /admin.
const ITEMS = [
  { href: "/requests", label: "Service requests" },
  { href: "/waitlist", label: "Waitlist" },
  { href: "/admin", label: "Ops Hub" },
  { href: "/help", label: "Help" },
];

export function AppNav() {
  const pathname = usePathname();
  return (
    <nav aria-label="Main" className="app-nav">
      {ITEMS.map(({ href, label }) => (
        <Link key={href} href={href} aria-current={pathname.startsWith(href) ? "page" : undefined}>
          {label}
        </Link>
      ))}
    </nav>
  );
}
