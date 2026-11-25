import { Suspense } from "react";
import { ApproveAllocationPage } from "@/features/requests/approve-allocation";

// The request to approve is in the URL (`?request=`), which a static export only knows in
// the browser.
export default function Page() {
  return (
    <Suspense>
      <ApproveAllocationPage />
    </Suspense>
  );
}
