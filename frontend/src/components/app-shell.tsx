import Link from "next/link";
import type { ReactNode } from "react";

export function AppShell({ children }: { children: ReactNode }) {
  return (
    <div className="app-shell">
      <header className="app-header">
        <Link href="/">DEECO INITIATIVES</Link>
        <nav className="app-nav">
          <Link href="/users">Người dùng</Link>
          <Link href="/requests">Yêu cầu</Link>
          <Link href="/parking/vehicles">Đăng ký đậu xe</Link>
          <Link href="/directory">Công ty &amp; xe</Link>
        </nav>
      </header>
      <main className="app-content">{children}</main>
    </div>
  );
}
