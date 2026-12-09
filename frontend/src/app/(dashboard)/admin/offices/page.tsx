import { Suspense } from "react";
import { OfficeSpacesPage } from "@/features/offices/office-spaces-page";

// The page reads `?floor=` from the URL, which a static export only knows in the browser.
export default function Page() {
  return (
    <Suspense>
      <OfficeSpacesPage />
    </Suspense>
  );
}
