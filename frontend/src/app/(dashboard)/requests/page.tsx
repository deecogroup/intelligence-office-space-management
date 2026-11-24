import { Suspense } from "react";
import { RequestsPage } from "@/features/requests/requests-page";

// The page reads its filters and the open request from the URL, which a static export
// only knows in the browser.
export default function Page() {
  return (
    <Suspense>
      <RequestsPage />
    </Suspense>
  );
}
