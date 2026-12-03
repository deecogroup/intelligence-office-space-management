import { IMPORT_TABS, PageTabs } from "@/components/ops";
import { ImportComingSoon } from "@/features/imports/import-links";

export default function Page() {
  return (
    <>
      <PageTabs label="Data import views" tabs={IMPORT_TABS} />
      <ImportComingSoon kind="companies" />
    </>
  );
}
