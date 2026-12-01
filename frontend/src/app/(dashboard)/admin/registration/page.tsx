import { PageTabs, SPACES_TABS } from "@/components/ops";
import { ParkingVehiclesPage } from "@/features/parking/parking-vehicles-page";

export default function Page() {
  return (
    <>
      <PageTabs label="Parking spaces views" tabs={SPACES_TABS} />
      <ParkingVehiclesPage />
    </>
  );
}
