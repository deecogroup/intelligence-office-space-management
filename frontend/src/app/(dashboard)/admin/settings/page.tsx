import { PageTabs, SETTINGS_TABS } from "@/components/ops";
import { RatesSettingsPage } from "@/features/billing/rates-settings-page";

export default function Page() {
  return (
    <>
      <PageTabs label="Rates and settings views" tabs={SETTINGS_TABS} />
      <RatesSettingsPage />
    </>
  );
}
