import { Suspense } from "react";
import { PageTabs, SPACES_TABS } from "@/components/ops";
import { ParkingSpacesPage } from "@/features/parking/parking-spaces-page";

// The page reads `?zone=` from the URL, which a static export only knows in the browser.
export default function Page() {
  return (
    <>
      <PageTabs label="Parking spaces views" tabs={SPACES_TABS} />
      <Suspense>
        <ParkingSpacesPage />
      </Suspense>
    </>
  );
}
