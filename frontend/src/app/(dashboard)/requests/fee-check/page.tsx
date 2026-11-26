import { Suspense } from "react";
import { FeeCheckPage } from "@/features/requests/fee-check";

// The request to check is in the URL (`?request=`), which a static export only knows in
// the browser.
export default function Page() {
  return (
    <Suspense>
      <FeeCheckPage />
    </Suspense>
  );
}
