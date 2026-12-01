import { PageTabs, SPACES_TABS } from "@/components/ops";
import { ParkingUsagePage } from "@/features/parking/parking-usage-page";

export default function Page() {
  return (
    <>
      <PageTabs label="Parking spaces views" tabs={SPACES_TABS} />
      <ParkingUsagePage />
    </>
  );
}
