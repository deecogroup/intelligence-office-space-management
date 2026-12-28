import { Suspense } from "react";
import { PaymentNoticesPage } from "@/features/billing/notices-page";

// The page reads `?month=` from the URL, which a static export only knows in the browser.
export default function Page() {
  return (
    <Suspense>
      <PaymentNoticesPage />
    </Suspense>
  );
}
