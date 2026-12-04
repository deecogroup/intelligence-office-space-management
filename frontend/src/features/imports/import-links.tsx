"use client";

import { Button } from "antd";
import { useRouter } from "next/navigation";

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
