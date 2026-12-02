import { Suspense } from "react";
import { PageTabs, SPACES_TABS } from "@/components/ops";
import { ParkingVehiclesPage } from "@/features/parking/parking-vehicles-page";

// The page reads `?space=` from the URL, which a static export only knows in the browser.
export default function Page() {
  return (
    <>
      <PageTabs label="Parking spaces views" tabs={SPACES_TABS} />
      <Suspense>
        <ParkingVehiclesPage />
      </Suspense>
    </>
  );
}
