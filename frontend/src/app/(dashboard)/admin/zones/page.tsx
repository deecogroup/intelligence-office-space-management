import { PageTabs, SPACES_TABS } from "@/components/ops";
import { ParkingZonesPage } from "@/features/parking/parking-zones-page";

export default function Page() {
  return (
    <>
      <PageTabs label="Parking spaces views" tabs={SPACES_TABS} />
      <ParkingZonesPage />
    </>
  );
}
