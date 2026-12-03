import { IMPORT_TABS, PageTabs } from "@/components/ops";
import { ImportSheetsPage } from "@/features/imports/import-page";

export default function Page() {
  return (
    <>
      <PageTabs label="Data import views" tabs={IMPORT_TABS} />
      <ImportSheetsPage kind="companies" />
    </>
  );
}
