"use client";

import { Alert, Button } from "antd";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { SectionHeader } from "@/components/ops";

/**
 * Data import (#79): one tab per kind of record, plus the whole workbook. Each list's
 * "Import from spreadsheet" button opens its own kind's tab.
 */

export type ImportKind =
  "workbook" | "companies" | "members" | "vehicles" | "spaces" | "parking-list";

export const IMPORT_HREFS: Record<ImportKind, string> = {
  workbook: "/admin/import",
  companies: "/admin/import/companies",
  members: "/admin/import/members",
  vehicles: "/admin/import/vehicles",
  spaces: "/admin/import/spaces",
  "parking-list": "/admin/import/parking-list",
};

/** "Import from spreadsheet" on a list: opens that list's own import tab. */
export function ImportButton({
  kind,
}: {
  kind: Exclude<ImportKind, "workbook">;
}) {
  const router = useRouter();
  return (
    <Button onClick={() => router.push(IMPORT_HREFS[kind])}>
      Import from spreadsheet
    </Button>
  );
}

/** The Parking spaces tab, whose import comes with its own sheet (#79, next PR). */
export function ImportComingSoon() {
  return (
    <>
      <SectionHeader
        title="Import parking spaces"
        lead="Add zones and parking spaces from a spreadsheet, with the vehicle that holds each space today."
      />
      <Alert
        type="info"
        showIcon
        style={{ maxWidth: 640 }}
        title="Coming soon"
        description={
          <>
            Until then, add zones and spaces on Parking spaces. Companies,
            members and vehicles can already be imported:{" "}
            <Link href={IMPORT_HREFS.workbook}>Import a workbook</Link> ·{" "}
            <Link href={IMPORT_HREFS["parking-list"]}>
              Import the monthly parking list
            </Link>
          </>
        }
      />
    </>
  );
}
