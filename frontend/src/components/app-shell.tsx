import Link from "next/link";
import type { ReactNode } from "react";

export function AppShell({ children }: { children: ReactNode }) {
  return (
    <div className="app-shell">
      <header className="app-header">
        <Link href="/">DEECO INITIATIVES</Link>
        <nav className="app-nav">
          <Link href="/users">Người dùng</Link>
        </nav>
      </header>
      <main className="app-content">{children}</main>
    </div>
  );
}
