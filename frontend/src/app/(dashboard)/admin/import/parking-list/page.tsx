import { IMPORT_TABS, PageTabs } from "@/components/ops";
import { ImportParkingListPage } from "@/features/directory/import-parking-list";

export default function Page() {
  return (
    <>
      <PageTabs label="Data import views" tabs={IMPORT_TABS} />
      <ImportParkingListPage />
    </>
  );
}
