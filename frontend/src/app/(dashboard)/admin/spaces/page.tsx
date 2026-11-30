import { PageTabs, SPACES_TABS } from "@/components/ops";
import { ParkingSpacesPage } from "@/features/parking/parking-spaces-page";

export default function Page() {
  return (
    <>
      <PageTabs label="Parking spaces views" tabs={SPACES_TABS} />
      <ParkingSpacesPage />
    </>
  );
}
