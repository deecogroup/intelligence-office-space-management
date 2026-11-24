"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect, useRef, useState } from "react";

type NavLink = { href: string; label: string };
type NavGroup = { label: string; children: NavLink[] };

const ITEMS: (NavLink | NavGroup)[] = [
  { href: "/users", label: "Users" },
  { href: "/requests", label: "Requests" },
  {
    label: "Parking",
    children: [
      { href: "/parking/vehicles", label: "Parking registration" },
      { href: "/parking/cards", label: "Parking cards" },
    ],
  },
  { href: "/directory", label: "Directory" },
];

export function AppNav() {
  const pathname = usePathname();
  const current = (href: string) => (pathname.startsWith(href) ? "page" : undefined);
  return (
    <nav aria-label="Main" className="app-nav">
      {ITEMS.map((item) =>
        "children" in item ? (
          <NavMenu key={item.label} group={item} pathname={pathname} />
        ) : (
          <Link key={item.href} href={item.href} aria-current={current(item.href)}>
            {item.label}
          </Link>
        ),
      )}
    </nav>
  );
}

function NavMenu({ group, pathname }: { group: NavGroup; pathname: string }) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  const active = group.children.some((c) => pathname.startsWith(c.href));

  useEffect(() => {
    if (!open) return;
    const close = (event: MouseEvent | KeyboardEvent) => {
      if (event instanceof KeyboardEvent ? event.key === "Escape" : !ref.current?.contains(event.target as Node)) {
        setOpen(false);
      }
    };
    document.addEventListener("mousedown", close);
    document.addEventListener("keydown", close);
    return () => {
      document.removeEventListener("mousedown", close);
      document.removeEventListener("keydown", close);
    };
  }, [open]);

  return (
    <div ref={ref} className="app-nav-menu">
      <button
        type="button"
        aria-haspopup="true"
        aria-expanded={open}
        data-active={active || undefined}
        onClick={() => setOpen((o) => !o)}
      >
        {group.label}
        <span aria-hidden className="app-nav-caret">
          ▾
        </span>
      </button>
      {open && (
        <div className="app-nav-dropdown">
          {group.children.map(({ href, label }) => (
            <Link
              key={href}
              href={href}
              aria-current={pathname.startsWith(href) ? "page" : undefined}
              onClick={() => setOpen(false)}
            >
              {label}
            </Link>
          ))}
        </div>
      )}
    </div>
  );
}
