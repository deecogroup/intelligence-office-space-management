import { PageTabs, SETTINGS_TABS } from "@/components/ops";
import { StaffNotificationsPage } from "@/features/requests/staff-notifications-page";

export default function Page() {
  return (
    <>
      <PageTabs label="Rates and settings views" tabs={SETTINGS_TABS} />
      <StaffNotificationsPage />
    </>
  );
}
