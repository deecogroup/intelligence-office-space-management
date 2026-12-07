import { PageTabs, SETTINGS_TABS } from "@/components/ops";
import { BlockedSendersPage } from "@/features/requests/blocked-senders-page";

export default function Page() {
  return (
    <>
      <PageTabs label="Rates and settings views" tabs={SETTINGS_TABS} />
      <BlockedSendersPage />
    </>
  );
}
