import { Suspense, type ReactNode } from "react";
import { AppShell } from "@/components/app-shell";
import { AuthGate } from "@/components/auth";

// The gate reads `?sign_in_error=` from the URL, which a static export only knows in the browser.
export default function DashboardLayout({ children }: { children: ReactNode }) {
  return (
    <Suspense>
      <AuthGate>
        <AppShell>{children}</AppShell>
      </AuthGate>
    </Suspense>
  );
}
