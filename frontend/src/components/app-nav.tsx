"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

const LINKS = [
  { href: "/users", label: "Users" },
  { href: "/requests", label: "Requests" },
  { href: "/parking/vehicles", label: "Parking registration" },
  { href: "/parking/cards", label: "Parking cards" },
  { href: "/directory", label: "Directory" },
];

export function AppNav() {
  const pathname = usePathname();
  return (
    <nav aria-label="Main" className="app-nav">
      {LINKS.map(({ href, label }) => (
        <Link key={href} href={href} aria-current={pathname.startsWith(href) ? "page" : undefined}>
          {label}
        </Link>
      ))}
    </nav>
  );
}
