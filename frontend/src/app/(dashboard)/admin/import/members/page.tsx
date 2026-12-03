import { IMPORT_TABS, PageTabs } from "@/components/ops";
import { ImportMemberListPage } from "@/features/directory/import-member-list";

export default function Page() {
  return (
    <>
      <PageTabs label="Data import views" tabs={IMPORT_TABS} />
      <ImportMemberListPage />
    </>
  );
}
