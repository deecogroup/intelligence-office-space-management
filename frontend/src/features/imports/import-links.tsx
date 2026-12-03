"use client";

import { Alert, Button } from "antd";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { SectionHeader } from "@/components/ops";

/**
 * Data import (#79): one tab per kind of record, plus the whole workbook. Each list's
 * "Import from spreadsheet" button opens its own kind's tab.
 */

export type ImportKind = "workbook" | "companies" | "members" | "vehicles" | "spaces" | "parking-list";

export const IMPORT_HREFS: Record<ImportKind, string> = {
  workbook: "/admin/import",
  companies: "/admin/import/companies",
  members: "/admin/import/members",
  vehicles: "/admin/import/vehicles",
  spaces: "/admin/import/spaces",
  "parking-list": "/admin/import/parking-list",
};

/** "Import from spreadsheet" on a list: opens that list's own import tab. */
export function ImportButton({ kind }: { kind: Exclude<ImportKind, "workbook"> }) {
  const router = useRouter();
  return <Button onClick={() => router.push(IMPORT_HREFS[kind])}>Import from spreadsheet</Button>;
}

const PLANNED: Record<"workbook" | "companies" | "vehicles" | "spaces", { title: string; lead: string; until: string }> = {
  workbook: {
    title: "Import a workbook",
    lead: "Load companies, members, vehicles and parking spaces from one Excel file with a sheet for each. Each sheet is recognised and loaded in the right order.",
    until: "Until then, use the Members or Monthly parking list tab.",
  },
  companies: {
    title: "Import companies",
    lead: "Add customer companies with their tax code, billing address, notice emails and space limits from a spreadsheet.",
    until: "Until then, add companies on Customer companies, or load them with the Monthly parking list.",
  },
  vehicles: {
    title: "Import vehicles",
    lead: "Add vehicles with their owner, plate and type from a spreadsheet.",
    until: "Until then, add vehicles on Vehicles, or load them with the Monthly parking list.",
  },
  spaces: {
    title: "Import parking spaces",
    lead: "Add zones and parking spaces from a spreadsheet, with the vehicle that holds each space today.",
    until: "Until then, add zones and spaces on Parking spaces.",
  },
};

/** A Data import tab whose import is not built yet. */
export function ImportComingSoon({ kind }: { kind: keyof typeof PLANNED }) {
  const page = PLANNED[kind];
  return (
    <>
      <SectionHeader title={page.title} lead={page.lead} />
      <Alert
        type="info"
        showIcon
        style={{ maxWidth: 640 }}
        message="Coming soon"
        description={
          <>
            {page.until} <Link href={IMPORT_HREFS.members}>Import members</Link> ·{" "}
            <Link href={IMPORT_HREFS["parking-list"]}>Import the monthly parking list</Link>
          </>
        }
      />
    </>
  );
}
