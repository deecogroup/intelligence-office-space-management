import Link from "next/link";
import type { ReactNode } from "react";
import { HelpProvider } from "@/features/help/help-panel";
import { AppNav } from "./app-nav";
import { AppUser } from "./app-user";

/** The 52px navy top bar of the UI/UX template, fixed at the top of every page. */
export function AppShell({ children }: { children: ReactNode }) {
  return (
    <HelpProvider>
    <div className="app-shell">
      <header className="app-header">
        <Link href="/requests" className="app-brand">
          BeBee <span>Operations</span>
        </Link>
        <AppNav />
        <AppUser />
      </header>
      <main className="app-content">{children}</main>
    </div>
    </HelpProvider>
  );
}
