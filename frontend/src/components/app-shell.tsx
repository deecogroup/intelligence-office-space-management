import Link from "next/link";
import type { ReactNode } from "react";
import { AppNav } from "./app-nav";
import { AppUser } from "./app-user";

export function AppShell({ children }: { children: ReactNode }) {
  return (
    <div className="app-shell">
      <header className="app-header">
        <Link href="/requests" className="app-brand">
          BeBee <span>Operations</span>
        </Link>
        <AppNav />
        <div className="app-header-spacer" />
        <AppUser />
      </header>
      <main className="app-content">{children}</main>
    </div>
  );
}
