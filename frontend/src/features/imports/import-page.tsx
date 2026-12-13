"use client";

import { Alert, App, Button, Segmented, Steps, Table, Upload } from "antd";
import type { TableColumnsType, UploadFile } from "antd";
import Link from "next/link";
import { type ReactNode, useState } from "react";
import { Chip, SectionHeader, StatTile } from "@/components/ops";
import { useDevTenant } from "@/features/dev-tenant";
import { apiRequest, errorMessage } from "@/lib/api";
import { downloadCheckedFile } from "./checked-file";
import { type CellEdit, type EditField, EditButton, RowEditor, editKey } from "./row-editor";
import type { ImportEffects, ImportReport, RowReport, RowStatus, SheetKind, SheetReport } from "./types";

/**
 * Data import (#79): the Whole workbook, Companies, Members, Vehicles and Parking spaces tabs. Same steps as
 * the monthly parking list: upload, check (a dry run that saves nothing), then load every row
 * without an error. The server finds each sheet's kind, checks and loads; this page shows
 * what it reports, sheet by sheet, and can download the file with each row's result.
 */

export type ImportPageKind = SheetKind | "workbook";

const MAX_BYTES = 5 * 1024 * 1024;

type Page = {
  title: string;
  lead: string;
  panel: string;
  template: string;
  drop: string;
  note: string;
  facts: [string, ReactNode][];
  /** Where to look at what was loaded. */
  links: { href: string; label: string }[];
};

const NEVER_CHANGED: [string, ReactNode] = [
  "Never changed",
  "Saved values. Empty fields are filled; differences are shown as warnings for you to change by hand.",
];

const PAGES: Record<ImportPageKind, Page> = {
  workbook: {
    title: "Import a workbook",
    lead: "Load companies, members, vehicles and parking spaces with their holders, and the monthly parking list, from one Excel file with a sheet for each. Each sheet is recognised and loaded in the right order.",
    panel: "Workbook",
    template: "/templates/import-workbook-template.xlsx",
    drop: "Drop the workbook here, or click to choose a file",
    note: "Excel file (.xlsx), up to 5 MB, 20 sheets and 2,000 rows per sheet.",
    facts: [
      [
        "Sheets",
        "Companies, Members, Vehicles, Parking spaces and the monthly parking list, recognised by the sheet's name or its header row. Other sheets are skipped and listed.",
      ],
      [
        "Order",
        "Companies first, then members, vehicles, parking spaces and the monthly parking list, so a member's company, a vehicle's owner and a space's holder can be in the same file.",
      ],
      ["Rows", "Every row without an error loads. A row with an error is skipped on its own, with the reason."],
      NEVER_CHANGED,
    ],
    links: [
      { href: "/admin/companies", label: "View companies" },
      { href: "/admin/members", label: "View members" },
      { href: "/admin/vehicles", label: "View vehicles" },
      { href: "/admin/spaces", label: "View spaces" },
    ],
  },
  companies: {
    title: "Import companies",
    lead: "Add customer companies with their tax code, billing address, notice emails and space limits from a spreadsheet. The file is checked first; nothing is saved until you load it.",
    panel: "Company list",
    template: "/templates/company-list-template.xlsx",
    drop: "Drop the company list here, or click to choose a file",
    note: "Excel file (.xlsx), up to 5 MB and 2,000 rows, in the company list template.",
    facts: [
      [
        "Columns",
        "Company name is required. Tax code, billing address, phone, unit, notice language (vi or en), car and scooter space limits and notice emails are optional. Columns are found by their header, so their order does not matter.",
      ],
      ["Matching", "By name, ignoring upper and lower case. A tax code another company has is an error."],
      NEVER_CHANGED,
    ],
    links: [{ href: "/admin/companies", label: "View companies" }],
  },
  members: {
    title: "Import members",
    lead: "Add members with their emails from a spreadsheet, and add the email of members loaded from the parking list. The file is checked first; nothing is saved until you load it.",
    panel: "Member list",
    template: "/templates/member-list-template.xlsx",
    drop: "Drop the member list here, or click to choose a file",
    note: "Excel file (.xlsx), up to 5 MB and 2,000 rows, in the member list template.",
    facts: [
      [
        "Columns",
        "Company and Full name are required. Email, phone, role (administrator or member; empty means member), job title and language are optional. Columns are found by their header, so their order does not matter.",
      ],
      [
        "Matching",
        "The email identifies the member: a saved member with that email is matched, and the same name with another email is a new member. Without a match by email, a saved member of the company with the same name and no email gets the one in the file (ignoring upper and lower case and accents). Otherwise a new member, and a new company if no company has that name.",
      ],
      NEVER_CHANGED,
    ],
    links: [{ href: "/admin/members", label: "View members" }],
  },
  vehicles: {
    title: "Import vehicles",
    lead: "Add vehicles with their owner, plate and type from a spreadsheet. The file is checked first; nothing is saved until you load it.",
    panel: "Vehicle list",
    template: "/templates/vehicle-list-template.xlsx",
    drop: "Drop the vehicle list here, or click to choose a file",
    note: "Excel file (.xlsx), up to 5 MB and 2,000 rows, in the vehicle list template.",
    facts: [
      [
        "Columns",
        "Company, Owner, Plate and Vehicle type (car or scooter) are required. Owner email, brand and model, and Plate confirmed (yes or no) are optional.",
      ],
      [
        "Owner",
        "A member of the company already in Directory, matched by name ignoring case and accents, or by owner email when two members share a name. To add owners too, use the Whole workbook tab.",
      ],
      [
        "Matching",
        "By plate. A plate held by another member is an error; a plate saved for the same owner is matched.",
      ],
      NEVER_CHANGED,
    ],
    links: [{ href: "/admin/vehicles", label: "View vehicles" }],
  },
  spaces: {
    title: "Import parking spaces",
    lead: "Add zones and their places from a spreadsheet, with the vehicle that holds each place today. The file is checked first; nothing is saved until you load it.",
    panel: "Parking space list",
    template: "/templates/parking-space-list-template.xlsx",
    drop: "Drop the parking space list here, or click to choose a file",
    note: "Excel file (.xlsx), up to 5 MB and 2,000 rows, in the parking space list template.",
    facts: [
      [
        "Columns",
        "Zone is required. Vehicle type is needed only for a new zone. Places is the zone's number of places, given on one of its rows (empty: a new zone gets one place per row, a saved zone keeps its places). There is no space number: code numbers the spaces (B1-001). Holder plate, card code, card issued on, start date and end date describe who holds a place now; each holder takes the zone's next free place.",
      ],
      [
        "Holders",
        "A holder plate registers the zone's next free place to that vehicle from the start date (dd/mm/yyyy, may be past), with the usual checks: no other registration on those dates, the company's space limit. When a zone has more holders than free places, it grows to fit them, with a warning. The place still loads if its registration cannot.",
      ],
      [
        "Cards",
        "A card code is issued from stock, or added when it is not saved yet. No code means no card: a card is never taken from stock by itself.",
      ],
      [
        "After loading",
        "New places left free are offered to customers on the waitlist, as when a zone's places are raised on the Zones tab. Saved registrations are never ended, moved or changed.",
      ],
    ],
    links: [
      { href: "/admin/spaces", label: "View spaces" },
      { href: "/admin/registration", label: "View registrations" },
    ],
  },
};

type Filter = "all" | "errors" | "warnings";

const plural = (n: number, word: string) =>
  `${n.toLocaleString("en-US")} ${n === 1 ? word : word.endsWith("y") ? `${word.slice(0, -1)}ies` : `${word}s`}`;
const joinAnd = (parts: string[]) => parts.join(", ").replace(/, ([^,]*)$/, " and $1");
const hasWarnings = (row: RowReport) => row.warnings.length > 0;
const saves = (status: RowStatus | null) => status === "new" || status === "filled";
const fails = (status: RowStatus | null) => status === "error" || status === "skipped";
/** The row saves something: its own record, or the second one (a space's registration). */
const willSave = (row: RowReport) => saves(row.status) || saves(row.linked_status);
/** The row, or its second record, will not load. */
const hasProblem = (row: RowReport) => fails(row.status) || fails(row.linked_status);
const checkedSheets = (report: ImportReport) => report.sheets.filter((s) => s.status === "checked");
const allRows = (report: ImportReport) => checkedSheets(report).flatMap((s) => s.rows);

/** How many rows of each status, across the checked sheets. */
function tally(rows: RowReport[]) {
  const count = (status: RowStatus) => rows.filter((r) => r.status === status).length;
  return {
    rows: rows.length,
    new: count("new"),
    filled: count("filled"),
    matched: count("matched"),
    skipped: rows.filter(hasProblem).length,
    ready: rows.filter(willSave).length,
    linked: rows.filter((r) => saves(r.linked_status)).length,
  };
}

/** "3 new, 1 filled and 2 registrations", or "" when nothing changes. */
function changesText(t: ReturnType<typeof tally>, done = false) {
  const parts = [
    t.new ? `${t.new.toLocaleString("en-US")} ${done ? "added" : "new"}` : null,
    t.filled ? `${t.filled.toLocaleString("en-US")} filled in` : null,
    t.linked ? plural(t.linked, done ? "registration" : "new registration") : null,
  ];
  return joinAnd(parts.filter((p): p is string => p !== null));
}

function sendFile(tenantId: string, kind: ImportPageKind, file: File, dryRun: boolean, edits: CellEdit[]) {
  const body = new FormData();
  body.append("file", file);
  if (edits.length) body.append("edits", JSON.stringify(edits));
  const params = new URLSearchParams({ dry_run: String(dryRun) });
  if (kind !== "workbook") params.set("kind", kind);
  return apiRequest<ImportReport>(`/v1/imports?${params}`, {
    method: "POST",
    headers: { "X-Tenant-Id": tenantId },
    body,
  });
}

/** Admin > Data import: one of the Whole workbook, Companies, Members and Vehicles tabs. */
export function ImportSheetsPage({ kind }: { kind: ImportPageKind }) {
  const [tenantId] = useDevTenant();
  return <ImportSheets key={`${tenantId}-${kind}`} kind={kind} tenantId={tenantId} />;
}

function ImportSheets({ kind, tenantId }: { kind: ImportPageKind; tenantId: string }) {
  const { message, modal } = App.useApp();
  const page = PAGES[kind];
  const [file, setFile] = useState<File | null>(null);
  const [fileErrors, setFileErrors] = useState<string[]>([]);
  const [checked, setChecked] = useState<ImportReport | null>(null);
  const [loaded, setLoaded] = useState<ImportReport | null>(null);
  const [busy, setBusy] = useState(false);
  // Cells corrected on the check screen, by sheet, row and column.
  const [edits, setEdits] = useState<Record<string, CellEdit>>({});
  const [editing, setEditing] = useState<{
    sheet: SheetReport;
    row: RowReport;
  } | null>(null);
  const editList = Object.values(edits);

  function reset() {
    setFile(null);
    setFileErrors([]);
    setChecked(null);
    setLoaded(null);
    setEdits({});
  }

  /** Check the file again with these corrections; keeps them only when the check works. */
  async function recheck(next: Record<string, CellEdit>) {
    if (!file) return;
    try {
      const report = await sendFile(tenantId, kind, file, true, Object.values(next));
      if (report.errors.length) {
        message.error(report.errors.join(" "));
        return;
      }
      setEdits(next);
      setChecked(report);
    } catch (error) {
      message.error(errorMessage(error, "Could not check the file again."));
    }
  }

  async function saveRow(sheet: SheetReport, row: RowReport, changed: Record<string, string | null>) {
    const next = { ...edits };
    for (const column of sheet.columns) {
      if (column.column === null || !(column.field in changed)) continue;
      const edit = {
        sheet: sheet.name,
        row: row.row,
        column: column.column,
        value: changed[column.field],
      };
      next[editKey(edit)] = edit;
    }
    await recheck(next);
  }

  function pick(picked: File) {
    reset();
    if (!picked.name.toLowerCase().endsWith(".xlsx")) {
      setFileErrors(["The file cannot be read. Send an Excel file (.xlsx)."]);
    } else if (picked.size > MAX_BYTES) {
      setFileErrors(["The file is larger than 5 MB."]);
    }
    setFile(picked);
  }

  async function check() {
    if (!file) return;
    setBusy(true);
    try {
      const report = await sendFile(tenantId, kind, file, true, editList);
      if (report.errors.length) setFileErrors(report.errors);
      else setChecked(report);
    } catch (error) {
      message.error(errorMessage(error, "Could not check the file."));
    } finally {
      setBusy(false);
    }
  }

  async function download() {
    if (!file) return;
    try {
      await downloadCheckedFile(tenantId, file, kind === "workbook" ? null : kind, editList);
    } catch (error) {
      message.error(errorMessage(error, "Could not make the checked file."));
    }
  }

  function confirmLoad(report: ImportReport) {
    const t = tally(allRows(report));
    const sheets = checkedSheets(report).filter((s) => s.rows.some(willSave));
    modal.confirm({
      title: `Load ${plural(t.ready, "row")}?`,
      width: 520,
      content: (
        <>
          <ul className="import-list">
            {sheets.map((sheet) => (
              <li key={sheet.name}>
                <strong>{sheet.name}</strong>: {changesText(tally(sheet.rows))}
              </li>
            ))}
          </ul>
          <p style={{ marginTop: 8 }}>
            {editList.length > 0 &&
              `Your ${plural(editList.length, "corrected cell")} ${editList.length === 1 ? "is" : "are"} used. `}
            {t.skipped > 0 && `${plural(t.skipped, "row")} with errors ${t.skipped === 1 ? "is" : "are"} skipped. `}
            Saved values are not overwritten. Every change is recorded in the history.
          </p>
        </>
      ),
      okText: `Load ${plural(t.ready, "row")}`,
      cancelText: "Cancel",
      onOk: async () => {
        if (!file) return;
        try {
          setLoaded(await sendFile(tenantId, kind, file, false, editList));
        } catch (error) {
          message.error(errorMessage(error, "Could not load the file. Rows saved before the problem stay saved."));
        }
      },
    });
  }

  const step = loaded ? 3 : checked ? 1 : 0;
  return (
    <>
      <SectionHeader
        title={page.title}
        lead={
          loaded
            ? "The rows without errors are now saved. Fix the others and upload the file again."
            : checked
              ? "Check the rows before loading. A row with an error is skipped; the other rows load. Warnings do not stop a row."
              : page.lead
        }
      />
      <Steps
        current={step}
        size="small"
        style={{ maxWidth: 640 }}
        items={[{ title: "Upload the file" }, { title: "Check the rows" }, { title: "Load" }]}
      />
      {!loaded && kind !== "workbook" && <LoadOrder kind={kind} />}
      {loaded && file ? (
        <LoadedView report={loaded} page={page} fileName={file.name} onAgain={reset} onDownload={download} />
      ) : checked && file ? (
        <CheckView
          report={checked}
          fileName={file.name}
          editedRows={new Set(editList.map((e) => editKey({ sheet: e.sheet, row: e.row })))}
          editCount={editList.length}
          onEdit={(sheet, row) => setEditing({ sheet, row })}
          onUndoEdits={() => recheck({})}
          workbook={kind === "workbook"}
          onAgain={reset}
          onDownload={download}
          onLoad={() => confirmLoad(checked)}
        />
      ) : (
        <UploadView
          page={page}
          file={file}
          errors={fileErrors}
          busy={busy}
          onPick={pick}
          onRemove={reset}
          onCheck={check}
        />
      )}
      {editing && (
        <RowEditor
          title={`Edit row ${editing.row.row} of ${editing.sheet.name}`}
          problems={editing.row}
          fields={editFields(editing.sheet, editing.row)}
          onSave={(changed) => saveRow(editing.sheet, editing.row, changed)}
          onClose={() => setEditing(null)}
        />
      )}
    </>
  );
}

/** The row's cells that can be corrected: those read from a column of the sheet. */
function editFields(sheet: SheetReport, row: RowReport): EditField[] {
  return sheet.columns
    .filter((column) => column.column !== null)
    .map((column) => ({
      key: column.field,
      label: column.label,
      value: row.cells[column.field] ?? null,
      choices: column.choices,
    }));
}

/** The order records load in, across the one-kind tabs: each needs the ones before it. */
const ORDER: { kind: SheetKind; label: string; href: string }[] = [
  { kind: "companies", label: "Companies", href: "/admin/import/companies" },
  { kind: "members", label: "Members", href: "/admin/import/members" },
  { kind: "vehicles", label: "Vehicles", href: "/admin/import/vehicles" },
  { kind: "spaces", label: "Parking spaces", href: "/admin/import/spaces" },
];

const NEEDS_FIRST: Record<SheetKind, string> = {
  companies:
    "Companies come first: members, vehicles and the holders of parking spaces belong to one, so load this file before theirs.",
  members: "A member's company must be saved first. Load the company list before this file.",
  vehicles: "A vehicle's owner must be saved first: load the companies, then the members, before this file.",
  spaces:
    "A space's holder must be saved first: load the companies, members and vehicles before this file. A space without a holder needs nothing first.",
};

/**
 * The load order on a one-kind tab (#79). A file loaded too early is not harmful: its rows
 * show "not found" errors, and loading it again later matches the rows already saved.
 */
function LoadOrder({ kind }: { kind: SheetKind }) {
  return (
    <Alert
      type="info"
      showIcon
      title={
        <span className="import-order">
          <span>Load order:</span>
          {ORDER.map((step, index) => (
            <span key={step.kind} className="import-order-step">
              {index > 0 && <span aria-hidden="true">→</span>}
              {step.kind === kind ? <strong>{step.label}</strong> : <Link href={step.href}>{step.label}</Link>}
            </span>
          ))}
        </span>
      }
      description={
        <>
          {NEEDS_FIRST[kind]} To load them all at once, in the right order, use{" "}
          <Link href="/admin/import">Whole workbook</Link>. A file loaded too early does no harm: its rows show
          &quot;not found&quot; errors, and loading it again later matches the rows already saved instead of adding them
          twice.
        </>
      }
    />
  );
}

function UploadView({
  page,
  file,
  errors,
  busy,
  onPick,
  onRemove,
  onCheck,
}: {
  page: Page;
  file: File | null;
  errors: string[];
  busy: boolean;
  onPick: (file: File) => void;
  onRemove: () => void;
  onCheck: () => void;
}) {
  const fileList: UploadFile[] = file
    ? [
        {
          uid: "file",
          name: file.name,
          size: file.size,
          status: errors.length ? "error" : "done",
        },
      ]
    : [];
  const ready = file !== null && errors.length === 0;
  return (
    <>
      {errors.length > 0 && (
        <Alert
          type="error"
          showIcon
          title="This file cannot be used. Nothing was saved."
          description={
            errors.length === 1 ? (
              errors[0]
            ) : (
              <ul className="import-list">
                {errors.map((e) => (
                  <li key={e}>{e}</li>
                ))}
              </ul>
            )
          }
        />
      )}
      <div className="panel import-upload">
        <div className="import-panel-head">
          <h2>{page.panel}</h2>
          <span className="import-actions-row">
            <a href={page.template} download>
              Download the template
            </a>
            <Chip tone="info">Nothing is saved at this step</Chip>
          </span>
        </div>
        <Upload.Dragger
          accept=".xlsx"
          maxCount={1}
          fileList={fileList}
          beforeUpload={(picked) => {
            onPick(picked);
            return false;
          }}
          onRemove={() => {
            onRemove();
            return true;
          }}
        >
          <p className="import-drop-title">{page.drop}</p>
          <p className="ops-note">{page.note}</p>
        </Upload.Dragger>
        <dl className="import-facts">
          {page.facts.map(([term, text]) => (
            <Fact key={term} term={term}>
              {text}
            </Fact>
          ))}
        </dl>
      </div>
      <div className="import-actions-row">
        <Button type="primary" disabled={!ready} loading={busy} onClick={onCheck}>
          Check file
        </Button>
        <span className="ops-note">
          {ready
            ? "Checking takes a few seconds."
            : file
              ? "Choose another file to continue."
              : "Choose a file to continue."}
        </span>
      </div>
    </>
  );
}

function Fact({ term, children }: { term: string; children: ReactNode }) {
  return (
    <>
      <dt>{term}</dt>
      <dd>{children}</dd>
    </>
  );
}

function Problems({ row }: { row: RowReport }) {
  if (!row.errors.length && !row.warnings.length) return <span className="ops-note">—</span>;
  return (
    <>
      {row.errors.map((text) => (
        <div key={`e-${text}`} className="import-issue import-issue-error">
          <b>Error</b>
          <span>{text}</span>
        </div>
      ))}
      {row.warnings.map((text) => (
        <div key={`w-${text}`} className="import-issue import-issue-warning">
          <b>Check</b>
          <span>{text}</span>
        </div>
      ))}
    </>
  );
}

const WILL: Record<RowStatus, [string, Parameters<typeof Chip>[0]["tone"]]> = {
  new: ["Will add", "new"],
  filled: ["Will fill in", "active"],
  matched: ["Already saved", "inactive"],
  error: ["Will be skipped", "danger"],
  skipped: ["Will be skipped", "danger"],
};

const DID: Record<RowStatus, [string, Parameters<typeof Chip>[0]["tone"]]> = {
  new: ["Added", "new"],
  filled: ["Filled in", "active"],
  matched: ["Already saved", "inactive"],
  error: ["Skipped", "danger"],
  skipped: ["Skipped", "danger"],
};

function RowResult({ row, result, spaces }: { row: RowReport; result: boolean; spaces: boolean }) {
  if (result && saves(row.status) && !row.loaded) return <Chip tone="danger">Not saved</Chip>;
  if (row.linked_status !== null && !fails(row.status)) return <BothResult row={row} result={result} />;
  if (spaces && row.status === "new") return <Chip tone="new">{result ? "Space added" : "Add space"}</Chip>;
  const [text, tone] = (result ? DID : WILL)[row.status];
  return <Chip tone={tone}>{text}</Chip>;
}

type Tone = Parameters<typeof Chip>[0]["tone"];

/**
 * A row that also registers the space's holder: one phrase for both records, so the space and
 * its registration read in one place. The reason a registration is skipped is in Problems.
 */
function BothResult({ row, result }: { row: RowReport; result: boolean }) {
  const linked = row.linked_status as RowStatus;
  const addsSpace = saves(row.status);
  const addsLinked = saves(linked) && (!result || row.linked_loaded);
  const skipsLinked = fails(linked) || (saves(linked) && result && !row.linked_loaded);
  const [will, did, tone]: [string, string, Tone] = addsSpace
    ? addsLinked
      ? ["Add space + registration", "Space + registration added", "new"]
      : skipsLinked
        ? ["Add space only", "Space added, registration skipped", "warn"]
        : ["Will add", "Added", "new"]
    : addsLinked
      ? ["Add registration", "Registration added", "new"]
      : skipsLinked
        ? ["Skip registration", "Registration skipped", "danger"]
        : ["Already saved", "Already saved", "inactive"];
  return <Chip tone={tone}>{result ? did : will}</Chip>;
}

/** Column widths in pixels; text wraps inside them and the table scrolls sideways if needed. */
const WIDTHS: Record<string, number> = {
  company: 190,
  full_name: 160,
  owner: 160,
  email: 190,
  owner_email: 180,
  billing_address: 200,
  notice_emails: 200,
  brand_model: 130,
  plate: 120,
  phone: 120,
  tax_code: 110,
  job_title: 120,
  role: 110,
  total: 100,
  zone: 110,
  places: 80,
  card_code: 100,
  card_issued_on: 110,
  start_date: 105,
  end_date: 105,
};
const widthOf = (field: string) => WIDTHS[field] ?? 95;

type Editing = {
  editedRows: Set<string>;
  onEdit: (sheet: SheetReport, row: RowReport) => void;
};

function rowColumns(sheet: SheetReport, result: boolean, editing?: Editing): TableColumnsType<RowReport> {
  const cells: TableColumnsType<RowReport> = sheet.columns.map((column, index) => ({
    title: column.label,
    key: column.field,
    width: widthOf(column.field),
    align: column.field === "total" ? "right" : undefined,
    render: (_, r) =>
      index === 0 || column.field === "full_name" || column.field === "owner" ? (
        <strong style={{ fontWeight: 600 }}>{r.cells[column.field]}</strong>
      ) : (
        r.cells[column.field]
      ),
  }));
  return [
    {
      title: "Row",
      key: "row",
      width: 72,
      fixed: "left",
      render: (_, r) => (
        <>
          {r.row}
          {editing?.editedRows.has(editKey({ sheet: sheet.name, row: r.row })) && (
            <small className="import-sub import-edited">Edited</small>
          )}
        </>
      ),
    },
    ...cells,
    {
      title: result ? "Result" : "Loading will",
      key: "status",
      // A space row's phrase also covers its holder's registration ("Add space only").
      width: sheet.linked_label ? 170 : 130,
      render: (_, r) => <RowResult row={r} result={result} spaces={sheet.linked_label !== null} />,
    },
    {
      title: "Problems",
      key: "problems",
      width: 340,
      render: (_, r) => <Problems row={r} />,
    },
    // Any row can be edited on the check screen, not only one with a problem: the Edit button
    // ends each row, pinned on the right so it stays in reach.
    ...(editing
      ? [
          {
            title: "",
            key: "edit",
            width: 76,
            fixed: "right" as const,
            align: "center" as const,
            render: (_: unknown, r: RowReport) => (
              <EditButton label={`Edit row ${r.row} of ${sheet.name}`} onClick={() => editing.onEdit(sheet, r)} />
            ),
          },
        ]
      : []),
  ];
}

function sheetSummary(sheet: SheetReport, result: boolean) {
  const t = tally(sheet.rows);
  if (!t.rows) return "No rows.";
  const parts: string[] = [];
  if (result) {
    const added = tally(sheet.rows.filter((r) => r.loaded));
    parts.push(changesText(added, true) || "Nothing new was saved");
  } else {
    parts.push(changesText(t) ? `Loading saves ${changesText(t)}` : "Nothing new to load");
  }
  if (t.matched) parts.push(`${t.matched.toLocaleString("en-US")} already saved`);
  if (t.skipped) parts.push(`${plural(t.skipped, "row")} skipped`);
  return `${plural(t.rows, "row")} · ${parts.join(" · ")}.`;
}

function SheetCard({
  sheet,
  filter,
  result,
  editing,
}: {
  sheet: SheetReport;
  filter: Filter;
  result: boolean;
  editing?: Editing;
}) {
  const rows = sheet.rows.filter((r) => filter === "all" || (filter === "errors" ? hasProblem(r) : hasWarnings(r)));
  const t = tally(sheet.rows);
  const warnings = sheet.rows.filter(hasWarnings).length;
  if (!rows.length && filter !== "all") return null;
  return (
    <section className={`list-card import-company ${t.skipped ? "import-company-bad" : "import-company-ok"}`}>
      <div className="list-card-head">
        <span className="import-company-title">
          <span>{sheet.name}</span>
          <Chip tone="info">{sheet.label}</Chip>
          {sheet.detail && <Chip tone="inactive">{sheet.detail}</Chip>}
          {t.skipped > 0 && <Chip tone="danger">{`${plural(t.skipped, "row")} with errors`}</Chip>}
          {warnings > 0 && <Chip tone="warn">{`${warnings} to check`}</Chip>}
        </span>
        <span className="ops-note" style={{ fontWeight: 400 }}>
          {sheetSummary(sheet, result)}
        </span>
      </div>
      {sheet.warnings.map((text) => (
        <Alert key={text} type="info" showIcon title={text} style={{ margin: "0 16px 12px" }} />
      ))}
      <Table<RowReport>
        rowKey="row"
        size="small"
        columns={rowColumns(sheet, result, editing)}
        dataSource={rows}
        pagination={{
          pageSize: 100,
          hideOnSinglePage: true,
          showSizeChanger: false,
        }}
        scroll={{
          x:
            64 +
            130 +
            340 +
            (editing ? 76 : 0) +
            (sheet.linked_label ? 40 : 0) +
            sheet.columns.reduce((sum, c) => sum + widthOf(c.field), 0),
        }}
        rowClassName={(r) => (fails(r.status) ? "import-row-error" : "")}
        locale={{ emptyText: "The sheet has no rows below its header." }}
      />
    </section>
  );
}

/** Sheets that will not be imported: not recognised, hidden, or with a problem of their own. */
function SheetNotes({ report }: { report: ImportReport }) {
  const failed = report.sheets.filter((s) => s.status === "error");
  const skipped = report.sheets.filter((s) => s.status === "skipped");
  return (
    <>
      {failed.map((sheet) => (
        <Alert
          key={sheet.name}
          type="error"
          showIcon
          title={`Nothing from the sheet ${sheet.name}${sheet.label ? ` (${sheet.label})` : ""} can be loaded.`}
          description={
            sheet.errors.length === 1 ? (
              sheet.errors[0]
            ) : (
              <ul className="import-list">
                {sheet.errors.map((e) => (
                  <li key={e}>{e}</li>
                ))}
              </ul>
            )
          }
        />
      ))}
      {skipped.length > 0 && (
        <div className="import-skipped">
          <span>Not imported:</span>
          {skipped.map((sheet) => (
            <span key={sheet.name} title={sheet.warnings.join(" ")}>
              <strong>{sheet.name}</strong> <small>{sheet.warnings.join(" ")}</small>
            </span>
          ))}
        </div>
      )}
    </>
  );
}

function FileBar({
  report,
  fileName,
  onAgain,
  onDownload,
  againLabel,
}: {
  report: ImportReport;
  fileName: string;
  onAgain: () => void;
  onDownload: () => void;
  againLabel: string;
}) {
  const sheets = checkedSheets(report);
  const names = sheets.map((s) => (s.label && s.label !== s.name ? `${s.name} (${s.label})` : s.name));
  return (
    <div className="import-file">
      <span className="import-file-icon">XLSX</span>
      <span className="import-file-meta">
        <strong>{fileName}</strong>
        <small>
          {sheets.length ? `${sheets.length === 1 ? "Sheet" : "Sheets"}: ${joinAnd(names)}` : "No sheet to import"}
        </small>
      </span>
      <Button size="small" onClick={onDownload} title="The file with a Status and a Messages column on each row">
        Download the checked file
      </Button>
      <Button size="small" onClick={onAgain}>
        {againLabel}
      </Button>
    </div>
  );
}

function FilterBar({ rows, filter, onChange }: { rows: RowReport[]; filter: Filter; onChange: (f: Filter) => void }) {
  const errors = rows.filter(hasProblem).length;
  const warnings = rows.filter(hasWarnings).length;
  return (
    <div className="import-actions-row" style={{ justifyContent: "space-between" }}>
      <Segmented<Filter>
        value={filter}
        onChange={onChange}
        options={[
          {
            value: "all",
            label: `All rows · ${rows.length.toLocaleString("en-US")}`,
          },
          {
            value: "errors",
            label: `Errors · ${errors.toLocaleString("en-US")}`,
          },
          {
            value: "warnings",
            label: `To check · ${warnings.toLocaleString("en-US")}`,
          },
        ]}
      />
      <span className="ops-note">Row = the row number in Excel.</span>
    </div>
  );
}

/** What loading sets off besides the rows (#79): shown before staff load. */
function WhatWillHappen({ effects }: { effects: ImportEffects }) {
  const items: ReactNode[] = [];
  if (effects.offers) {
    items.push(
      `${plural(effects.offers, "new space")} left free will be offered to customers on the waitlist, who are emailed the offer.`,
    );
  }
  if (effects.resumed_requests) {
    items.push(
      `${plural(effects.resumed_requests, "request")} from a sender not known yet will be matched to a new member email and go on, with an AI draft for the recent ones.`,
    );
  }
  for (const gap of effects.billing_gaps) {
    items.push(
      <>
        <strong>{gap.company}</strong> will hold spaces but has no {joinAnd(gap.missing)}: payment notices need{" "}
        {gap.missing.length === 1 ? "it" : "them"}. Add {gap.missing.length === 1 ? "it" : "them"} on the company.
      </>,
    );
  }
  if (!items.length) return null;
  return (
    <Alert
      type="warning"
      showIcon
      title="What will happen when you load"
      description={
        <ul className="import-list">
          {items.map((item, index) => (
            // The items have no id of their own and never move.
            <li key={index}>{item}</li>
          ))}
        </ul>
      }
    />
  );
}

function CheckView({
  report,
  fileName,
  workbook,
  editedRows,
  editCount,
  onEdit,
  onUndoEdits,
  onAgain,
  onDownload,
  onLoad,
}: {
  report: ImportReport;
  fileName: string;
  workbook: boolean;
  editedRows: Set<string>;
  editCount: number;
  onEdit: (sheet: SheetReport, row: RowReport) => void;
  onUndoEdits: () => void;
  onAgain: () => void;
  onDownload: () => void;
  onLoad: () => void;
}) {
  const [filter, setFilter] = useState<Filter>("all");
  const sheets = checkedSheets(report);
  const rows = allRows(report);
  const t = tally(rows);
  const warningRows = rows.filter(hasWarnings).length;
  return (
    <>
      <FileBar
        report={report}
        fileName={fileName}
        onAgain={onAgain}
        onDownload={onDownload}
        againLabel="Upload a different file"
      />
      <div className="stat-tiles import-tiles">
        {workbook && (
          <StatTile
            label="Sheets"
            value={
              <>
                {sheets.length} <small className="import-tile-note">of {report.sheets.length} to import</small>
              </>
            }
          />
        )}
        <StatTile label="Rows read" value={t.rows.toLocaleString("en-US")} />
        <StatTile
          label="Ready to load"
          value={
            <>
              {t.ready.toLocaleString("en-US")}{" "}
              <small className="import-tile-note">
                {[
                  `${t.new} new`,
                  t.filled || !t.linked ? `${t.filled} filled in` : null,
                  t.linked ? plural(t.linked, "registration") : null,
                ]
                  .filter(Boolean)
                  .join(" · ")}
              </small>
            </>
          }
        />
        <StatTile label="Already saved" value={t.matched.toLocaleString("en-US")} />
        <StatTile label="Rows with errors" value={<b className="import-tile-value import-tile-error">{t.skipped}</b>} />
        <StatTile
          label="Rows to check"
          value={<b className="import-tile-value import-tile-warning">{warningRows}</b>}
        />
      </div>
      <SheetNotes report={report} />
      <WhatWillHappen effects={report.effects} />
      {editCount > 0 && (
        <Alert
          type="info"
          showIcon
          title={`${plural(editCount, "cell")} corrected here.`}
          description="The corrections are used when you load, and are in the checked file you download. Your own Excel file is not changed."
          action={
            <Button size="small" onClick={onUndoEdits}>
              Undo all corrections
            </Button>
          }
        />
      )}
      {sheets.length > 0 && <FilterBar rows={rows} filter={filter} onChange={setFilter} />}
      {sheets.map((sheet) => (
        <SheetCard key={sheet.name} sheet={sheet} filter={filter} result={false} editing={{ editedRows, onEdit }} />
      ))}
      <div className="import-action-bar">
        <span>
          {t.ready ? (
            <strong>Loading saves {changesText(t)}.</strong>
          ) : (
            <strong>{rows.length ? "Nothing new to load." : "No row can be loaded."}</strong>
          )}
          {t.skipped > 0 && (
            <>
              <br />
              {plural(t.skipped, "row")} with errors {t.skipped === 1 ? "is" : "are"} skipped. Edit{" "}
              {t.skipped === 1 ? "it" : "them"} here, or download the checked file to fix{" "}
              {t.skipped === 1 ? "it" : "them"} in Excel.
            </>
          )}
        </span>
        <span className="import-actions-row">
          <Button onClick={onAgain}>Upload a corrected file</Button>
          <Button type="primary" disabled={!t.ready} onClick={onLoad}>
            Load {plural(t.ready, "row")}
          </Button>
        </span>
      </div>
    </>
  );
}

function LoadedView({
  report,
  page,
  fileName,
  onAgain,
  onDownload,
}: {
  report: ImportReport;
  page: Page;
  fileName: string;
  onAgain: () => void;
  onDownload: () => void;
}) {
  const [filter, setFilter] = useState<Filter>("all");
  const sheets = checkedSheets(report);
  const rows = allRows(report);
  const saved = {
    ...tally(rows.filter((r) => r.loaded && saves(r.status))),
    linked: rows.filter((r) => r.linked_loaded).length,
  };
  const left = rows.filter(
    (r) => (saves(r.status) && !r.loaded) || (saves(r.linked_status) && !r.linked_loaded) || hasProblem(r),
  ).length;
  return (
    <>
      <Alert
        type={left ? "warning" : "success"}
        showIcon
        title={changesText(saved, true) ? `Saved ${changesText(saved, true)}.` : "Nothing new was saved."}
        description={`${
          left
            ? `${plural(left, "row")} ${left === 1 ? "was" : "were"} not saved: fix ${left === 1 ? "it" : "them"} and upload the file again. `
            : ""
        }${
          report.effects.offers
            ? `${plural(report.effects.offers, "new space")} ${report.effects.offers === 1 ? "was" : "were"} offered to customers on the waitlist. `
            : ""
        }Every change is recorded in the history.`}
      />
      <section className="list-card">
        <div className="list-card-head">
          <span>Result by sheet</span>
        </div>
        {report.sheets.map((sheet) => (
          <div key={sheet.name} className="import-result">
            <strong>
              {sheet.name}
              {sheet.label && sheet.label !== sheet.name && <small className="import-sub">{sheet.label}</small>}
            </strong>
            <span>
              {sheet.status === "checked" ? sheetSummary(sheet, true) : [...sheet.errors, ...sheet.warnings].join(" ")}
            </span>
            {sheet.status !== "checked" ? (
              <Chip tone={sheet.status === "error" ? "danger" : "inactive"}>
                {sheet.status === "error" ? "Not loaded" : "Skipped"}
              </Chip>
            ) : tally(sheet.rows).skipped ? (
              <Chip tone="warn">Loaded, with skipped rows</Chip>
            ) : (
              <Chip tone="active">Loaded</Chip>
            )}
          </div>
        ))}
      </section>
      <FileBar
        report={report}
        fileName={fileName}
        onAgain={onAgain}
        onDownload={onDownload}
        againLabel="Upload the corrected file"
      />
      {sheets.length > 0 && <FilterBar rows={rows} filter={filter} onChange={setFilter} />}
      {sheets.map((sheet) => (
        <SheetCard key={sheet.name} sheet={sheet} filter={filter} result />
      ))}
      <div className="import-actions-row">
        <Button type="primary" onClick={onAgain}>
          Upload the corrected file
        </Button>
        {page.links.map((link) => (
          <Link key={link.href} href={link.href}>
            <Button>{link.label}</Button>
          </Link>
        ))}
        <span className="ops-note">Uploading again is safe: saved rows are matched, not added twice.</span>
      </div>
    </>
  );
}
