import Link from "next/link";
import type { ReactNode } from "react";
import { AppNav } from "./app-nav";

export function AppShell({ children }: { children: ReactNode }) {
  return (
    <div className="app-shell">
      <header className="app-header">
        <Link href="/" className="app-brand">
          BeBee <span>Operations</span>
        </Link>
        <AppNav />
      </header>
      <main className="app-content">{children}</main>
    </div>
  );
}
