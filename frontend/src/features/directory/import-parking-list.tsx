"use client";

import { formatPlate } from "@/lib/plate";
import { Alert, App, Button, Segmented, Steps, Table, Upload } from "antd";
import type { TableColumnsType, UploadFile } from "antd";
import { useRouter } from "next/navigation";
import { type ReactNode, useState } from "react";
import { Chip, SectionHeader, StatTile } from "@/components/ops";
import { useDevTenant } from "@/features/dev-tenant";
import { VEHICLE_TYPE_NAMES } from "@/features/parking/types";
import { apiRequest, errorMessage } from "@/lib/api";
import type { ImportCompany, ImportReport, ImportRow } from "./types";

/**
 * Import BeBee's monthly parking list (#26), following the "Import parking list" boards of the
 * UI/UX mock: upload, check (a dry run that saves nothing), then load the companies that have
 * no errors. The server reads, checks and loads; this page only shows what it reports.
 */

const MAX_BYTES = 5 * 1024 * 1024;
const VND = new Intl.NumberFormat("en-US");

type Filter = "all" | "errors" | "warnings";

const hasErrors = (row: ImportRow) => row.errors.length > 0;
const hasWarnings = (row: ImportRow) => row.warnings.length > 0;
const blocked = (company: ImportCompany) => company.rows.some(hasErrors);
const plural = (n: number, word: string) =>
  `${n} ${n === 1 ? word : word.endsWith("y") ? `${word.slice(0, -1)}ies` : `${word}s`}`;
/** "a, b and c". */
const joinAnd = (parts: string[]) => parts.join(", ").replace(/, ([^,]*)$/, " and $1");

function allRows(report: ImportReport) {
  return [...report.companies.flatMap((c) => c.rows), ...report.unassigned_rows];
}

/** What loading adds for these companies: new companies, members (one per new name) and vehicles. */
function additions(companies: ImportCompany[]) {
  let members = 0;
  let vehicles = 0;
  for (const company of companies) {
    const names = new Set(company.rows.filter((r) => r.member_action === "new").map((r) => r.owner?.toLowerCase()));
    members += names.size;
    vehicles += company.rows.filter((r) => r.vehicle_action === "new").length;
  }
  return { companies: companies.filter((c) => c.action === "new").length, members, vehicles };
}

/** "1 company, 2 members and 2 vehicles", or "" when nothing is new. */
function addedText({ companies, members, vehicles }: ReturnType<typeof additions>) {
  const parts = [
    companies ? plural(companies, "company") : null,
    members ? plural(members, "member") : null,
    vehicles ? plural(vehicles, "vehicle") : null,
  ];
  return joinAnd(parts.filter((p): p is string => p !== null));
}

function dayMonthYear(iso: string | null) {
  if (!iso) return "";
  const [y, m, d] = iso.split("-");
  return `${d}/${m}/${y}`;
}

function monthName(iso: string | null) {
  if (!iso) return "";
  const [y, m] = iso.split("-").map(Number);
  return new Date(y, m - 1, 1).toLocaleDateString("en-GB", { month: "long", year: "numeric" });
}

function sendList(tenantId: string, file: File, dryRun: boolean) {
  const body = new FormData();
  body.append("file", file);
  return apiRequest<ImportReport>(`/v1/directory/import/parking-list?dry_run=${dryRun}`, {
    method: "POST",
    headers: { "X-Tenant-Id": tenantId },
    body,
  });
}

export const IMPORT_HREF = "/admin/import";

/** "Import from spreadsheet" on the Companies, Members and Vehicles lists. */
export function ImportButton() {
  const router = useRouter();
  return <Button onClick={() => router.push(IMPORT_HREF)}>Import from spreadsheet</Button>;
}

/** Admin > Customers > Import parking list. */
export function ImportParkingListPage() {
  const router = useRouter();
  const [tenantId] = useDevTenant();
  return (
    <>
      <ImportParkingList
        key={tenantId}
        tenantId={tenantId}
        onOpenSection={(section) => router.push(`/admin/${section}`)}
      />
    </>
  );
}

function ImportParkingList({
  tenantId,
  onOpenSection,
}: {
  tenantId: string;
  onOpenSection: (section: "members" | "vehicles") => void;
}) {
  const { message, modal } = App.useApp();
  const [file, setFile] = useState<File | null>(null);
  const [fileErrors, setFileErrors] = useState<string[]>([]);
  const [checked, setChecked] = useState<ImportReport | null>(null);
  const [loaded, setLoaded] = useState<ImportReport | null>(null);
  const [busy, setBusy] = useState(false);

  function reset() {
    setFile(null);
    setFileErrors([]);
    setChecked(null);
    setLoaded(null);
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
      const report = await sendList(tenantId, file, true);
      if (report.errors.length) setFileErrors(report.errors);
      else setChecked(report);
    } catch (error) {
      message.error(errorMessage(error, "Could not check the file."));
    } finally {
      setBusy(false);
    }
  }

  function confirmLoad(report: ImportReport) {
    const ready = report.companies.filter((c) => !blocked(c));
    const skipped = skippedText(report);
    modal.confirm({
      title: `Load ${plural(ready.length, "company")} into Directory?`,
      content: (
        <>
          <p>
            {addedText(additions(ready)) ? `Adds ${addedText(additions(ready))}.` : "Nothing new to add."} Existing records are not
            changed.
          </p>
          {skipped && <p>{skipped}</p>}
        </>
      ),
      okText: `Load ${plural(ready.length, "company")}`,
      cancelText: "Cancel",
      onOk: async () => {
        if (!file) return;
        try {
          setLoaded(await sendList(tenantId, file, false));
        } catch (error) {
          message.error(errorMessage(error, "Could not load the list. Nothing was saved."));
        }
      },
    });
  }

  const step = loaded ? 3 : checked ? 1 : 0;
  return (
    <>
      <SectionHeader
        title="Import parking list"
        lead={
          loaded
            ? "The companies without errors are now in Directory."
            : checked
              ? "Check the rows before loading. Errors stop a company from loading; warnings are for you to check and do not stop it."
              : "Add the companies, members and vehicles from BeBee's monthly parking list. The file is checked first; nothing is saved until you load it."
        }
      />
      <Steps
        current={step}
        size="small"
        style={{ maxWidth: 640 }}
        items={[{ title: "Upload the file" }, { title: "Check the rows" }, { title: "Load into Directory" }]}
      />
      {loaded ? (
        <LoadedView report={loaded} onAgain={reset} onOpenSection={onOpenSection} />
      ) : checked && file ? (
        <CheckView report={checked} fileName={file.name} onAgain={reset} onLoad={() => confirmLoad(checked)} />
      ) : (
        <UploadView file={file} errors={fileErrors} busy={busy} onPick={pick} onRemove={reset} onCheck={check} />
      )}
    </>
  );
}

function UploadView({
  file,
  errors,
  busy,
  onPick,
  onRemove,
  onCheck,
}: {
  file: File | null;
  errors: string[];
  busy: boolean;
  onPick: (file: File) => void;
  onRemove: () => void;
  onCheck: () => void;
}) {
  const fileList: UploadFile[] = file ? [{ uid: "list", name: file.name, size: file.size, status: errors.length ? "error" : "done" }] : [];
  const ready = file !== null && errors.length === 0;
  return (
    <>
      {errors.length > 0 && (
        <Alert
          type="error"
          showIcon
          title="This file cannot be used. Nothing was saved."
          description={errors.length === 1 ? errors[0] : <ul className="import-list">{errors.map((e) => <li key={e}>{e}</li>)}</ul>}
        />
      )}
      <div className="panel import-upload">
        <div className="import-panel-head">
          <h2>Monthly parking list</h2>
          <Chip tone="info">Nothing is saved at this step</Chip>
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
          <p className="import-drop-title">Drop the monthly parking list here, or click to choose a file</p>
          <p className="ops-note">
            Excel file (.xlsx), up to 5 MB and 2,000 rows, in the monthly parking list template.
          </p>
        </Upload.Dragger>
        <dl className="import-facts">
          <dt>What is read</dt>
          <dd>
            Company, owner, plate, make and model, vehicle type (car or scooter), start and end dates and note. Columns
            are found by their header, so their order does not matter.
          </dd>
          <dt>Fees</dt>
          <dd>
            The fee columns in the file are not read. Full or half month follows from the dates, and the amount, VAT
            and total come from the rates set under Billing. They are shown here and never saved.
          </dd>
          <dt>Dates</dt>
          <dd>dd/mm/yyyy. All rows must be in one month, taken from the title of the list.</dd>
          <dt>Matching</dt>
          <dd>Company by name, member by name inside the company, vehicle by plate. Upper and lower case are ignored.</dd>
        </dl>
      </div>
      <div className="import-actions-row">
        <Button type="primary" disabled={!ready} loading={busy} onClick={onCheck}>
          Check file
        </Button>
        <span className="ops-note">
          {ready ? "Checking takes a few seconds." : file ? "Choose another file to continue." : "Choose a file to continue."}
        </span>
      </div>
    </>
  );
}

function ActionTag({ action }: { action: ImportRow["member_action"] }) {
  if (!action) return null;
  return (
    <span className={`import-tag import-tag-${action}`}>{action === "new" ? "New" : "Existing"}</span>
  );
}

function Problems({ row }: { row: ImportRow }) {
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

const money = (value: number | null) => (value === null ? "" : VND.format(value));

const ROW_COLUMNS: TableColumnsType<ImportRow> = [
  {
    title: "Row",
    key: "row",
    width: 70,
    render: (_, r) => (
      <>
        {r.row}
        {r.stt && <small className="import-sub">STT {r.stt}</small>}
      </>
    ),
  },
  {
    title: "Owner",
    key: "owner",
    render: (_, r) => (
      <>
        <strong style={{ fontWeight: 600 }}>{r.owner}</strong> <ActionTag action={r.member_action} />
      </>
    ),
  },
  {
    title: "Plate",
    key: "plate",
    render: (_, r) => (
      <>
        {formatPlate(r.plate)} <ActionTag action={r.vehicle_action} />
      </>
    ),
  },
  { title: "Type", key: "type", render: (_, r) => (r.vehicle_type ? VEHICLE_TYPE_NAMES[r.vehicle_type] : "") },
  {
    title: "Period",
    key: "period",
    render: (_, r) => (
      <>
        {dayMonthYear(r.start_date)}
        {r.end_date && <small className="import-sub">to {dayMonthYear(r.end_date)}</small>}
      </>
    ),
  },
  { title: "Fee", key: "fee", render: (_, r) => (r.fee_basis === "full" ? "Full" : r.fee_basis === "half" ? "Half" : "") },
  { title: "Amount", key: "amount", align: "right", render: (_, r) => money(r.amount) },
  { title: "VAT", key: "vat", align: "right", render: (_, r) => money(r.vat) },
  { title: "Total", key: "total", align: "right", render: (_, r) => money(r.total) },
  { title: "Problems", key: "problems", width: 320, render: (_, r) => <Problems row={r} /> },
];

function RowsTable({ rows }: { rows: ImportRow[] }) {
  return (
    <Table<ImportRow>
      rowKey="row"
      size="small"
      columns={ROW_COLUMNS}
      dataSource={rows}
      pagination={false}
      scroll={{ x: 1000 }}
      rowClassName={(r) => (hasErrors(r) ? "import-row-error" : "")}
    />
  );
}

function CompanyCard({
  title,
  chips,
  summary,
  bad,
  rows,
}: {
  title: string;
  chips: ReactNode;
  summary: string;
  bad: boolean;
  rows: ImportRow[];
}) {
  return (
    <section className={`list-card import-company ${bad ? "import-company-bad" : "import-company-ok"}`}>
      <div className="list-card-head">
        <span className="import-company-title">
          <span>{title}</span>
          {chips}
        </span>
        <span className="ops-note" style={{ fontWeight: 400 }}>
          {summary}
        </span>
      </div>
      <RowsTable rows={rows} />
    </section>
  );
}

function skippedText(report: ImportReport) {
  const names = report.companies.filter(blocked).map((c) => c.name);
  const loose = report.unassigned_rows.length;
  const parts = [...names, loose ? `${plural(loose, "row")} without a company` : null];
  const listed = parts.filter((p): p is string => p !== null);
  if (!listed.length) return "";
  return `${joinAnd(listed)} ${listed.length === 1 ? "is" : "are"} skipped.`;
}

function CheckView({
  report,
  fileName,
  onAgain,
  onLoad,
}: {
  report: ImportReport;
  fileName: string;
  onAgain: () => void;
  onLoad: () => void;
}) {
  const [filter, setFilter] = useState<Filter>("all");
  const rows = allRows(report);
  const errorRows = rows.filter(hasErrors).length;
  const warningRows = rows.filter(hasWarnings).length;
  const ready = report.companies.filter((c) => !blocked(c));
  const visible = (list: ImportRow[]) =>
    list.filter((r) => filter === "all" || (filter === "errors" ? hasErrors(r) : hasWarnings(r)));
  const skipped = skippedText(report);
  const existing = report.companies.filter((c) => c.action === "existing").length;

  return (
    <>
      <div className="import-file">
        <span className="import-file-icon">XLSX</span>
        <span className="import-file-meta">
          <strong>{fileName}</strong>
          <small>
            Month: {monthName(report.month)}
          </small>
        </span>
        <Button size="small" onClick={onAgain}>
          Upload a different file
        </Button>
      </div>
      <div className="stat-tiles import-tiles">
        <StatTile label="Rows read" value={rows.length} />
        <StatTile
          label="Companies"
          value={
            <>
              {report.companies.length}{" "}
              <small className="import-tile-note">
                {existing} existing · {report.companies.length - existing} new
              </small>
            </>
          }
        />
        <StatTile
          label="Ready to load"
          value={
            <>
              {ready.length} <small className="import-tile-note">of {report.companies.length}</small>
            </>
          }
        />
        <StatTile label="Rows with errors" value={<b className="import-tile-value import-tile-error">{errorRows}</b>} />
        <StatTile label="Rows to check" value={<b className="import-tile-value import-tile-warning">{warningRows}</b>} />
      </div>
      <div className="import-actions-row" style={{ justifyContent: "space-between" }}>
        <Segmented<Filter>
          value={filter}
          onChange={setFilter}
          options={[
            { value: "all", label: `All rows · ${rows.length}` },
            { value: "errors", label: `Errors · ${errorRows}` },
            { value: "warnings", label: `To check · ${warningRows}` },
          ]}
        />
        <span className="ops-note">Row = the row number in Excel.</span>
      </div>
      {report.companies.map((company) => {
        const shown = visible(company.rows);
        if (!shown.length) return null;
        const errors = company.rows.filter(hasErrors).length;
        const warnings = company.rows.filter(hasWarnings).length;
        return (
          <CompanyCard
            key={company.name}
            title={company.name}
            bad={errors > 0}
            rows={shown}
            chips={
              <>
                <Chip tone={company.action === "new" ? "new" : "inactive"}>
                  {company.action === "new" ? "New company" : "Existing company"}
                </Chip>
                {errors ? (
                  <Chip tone="danger">{`${plural(errors, "row")} with errors: will not be loaded`}</Chip>
                ) : (
                  <Chip tone="active">Ready to load</Chip>
                )}
                {warnings > 0 && <Chip tone="warn">{`${warnings} to check`}</Chip>}
              </>
            }
            summary={`${plural(company.rows.length, "row")} · ${
              errors
                ? "Nothing from this company is loaded until the errors are fixed."
                : addedText(additions([company]))
                  ? `Loading adds ${addedText(additions([company]))}.`
                  : "Everything is already in Directory."
            }`}
          />
        );
      })}
      {visible(report.unassigned_rows).length > 0 && (
        <CompanyCard
          title="Rows without a company"
          bad
          rows={visible(report.unassigned_rows)}
          chips={<Chip tone="danger">Will not be loaded</Chip>}
          summary="Add the company name and upload again."
        />
      )}
      <div className="import-action-bar">
        <span>
          {ready.length ? (
            <>
              <strong>
                {addedText(additions(ready)) ? `Loading adds ${addedText(additions(ready))}` : "Nothing new to add"}
              </strong>{" "}
              to {joinAnd(ready.map((c) => c.name))}.
            </>
          ) : (
            <strong>No company can be loaded yet.</strong>
          )}
          {skipped && (
            <>
              <br />
              {skipped}
            </>
          )}
        </span>
        <span className="import-actions-row">
          <Button onClick={onAgain}>Upload a corrected file</Button>
          <Button type="primary" disabled={!ready.length} onClick={onLoad}>
            Load {plural(ready.length, "company")}
          </Button>
        </span>
      </div>
    </>
  );
}

function LoadedView({
  report,
  onAgain,
  onOpenSection,
}: {
  report: ImportReport;
  onAgain: () => void;
  onOpenSection: (section: "members" | "vehicles") => void;
}) {
  const loaded = report.companies.filter((c) => c.loaded);
  const added = additions(loaded);
  return (
    <>
      <Alert
        type={loaded.length ? "success" : "warning"}
        showIcon
        title={`${loaded.length} of ${plural(report.companies.length, "company")} loaded.`}
        description={
          loaded.length
            ? `${addedText(added) ? `Added ${addedText(added)}.` : "Nothing new was added."} Every change is recorded in the history.`
            : undefined
        }
      />
      <section className="list-card">
        <div className="list-card-head">
          <span>Result by company</span>
        </div>
        {report.companies.map((company) => (
          <CompanyResult key={company.name} company={company} />
        ))}
        {report.unassigned_rows.length > 0 && (
          <div className="import-result">
            <strong>
              {plural(report.unassigned_rows.length, "row")} without a company (
              {joinAnd(report.unassigned_rows.map((r) => String(r.row)))})
            </strong>
            <span>Add the company name and upload the file again.</span>
            <Chip tone="danger">Skipped</Chip>
          </div>
        )}
      </section>
      {added.members > 0 && (
        <Alert
          type="warning"
          title={`${plural(added.members, "new member")} ${added.members === 1 ? "has" : "have"} no email.`}
          description="The parking list has no email column. Until an email is added, the AI cannot tell that these people wrote in."
          action={
            <Button size="small" onClick={() => onOpenSection("members")}>
              Open members
            </Button>
          }
        />
      )}
      <div className="import-actions-row">
        <Button type="primary" onClick={onAgain}>
          Upload the corrected file
        </Button>
        <Button onClick={() => onOpenSection("vehicles")}>View vehicles</Button>
        <span className="ops-note">
          Uploading again is safe: rows already loaded are matched by company name, member name and plate, and are not
          added twice.
        </span>
      </div>
    </>
  );
}

function CompanyResult({ company }: { company: ImportCompany }) {
  const errorRows = company.rows.filter(hasErrors).map((r) => r.row);
  let chip: ReactNode;
  let text: string;
  if (company.loaded) {
    const added = additions([company]);
    const what = addedText({ ...added, companies: 0 });
    chip = <Chip tone="active">Loaded</Chip>;
    text = added.companies
      ? `Added the company${what ? ` with ${what}` : ""}.`
      : what
        ? `Added ${what}.`
        : "Everything was already in Directory.";
  } else if (errorRows.length) {
    chip = <Chip tone="danger">{`Skipped: ${plural(errorRows.length, "row")} with errors`}</Chip>;
    text = `Nothing was saved for this company. Fix ${errorRows.length === 1 ? "row" : "rows"} ${joinAnd(errorRows.map(String))} and upload the file again.`;
  } else {
    chip = <Chip tone="danger">Not saved</Chip>;
    text = `Nothing was saved for this company. ${company.errors.join(" ")}`;
  }
  return (
    <div className="import-result">
      <strong>{company.name}</strong>
      <span>{text}</span>
      {chip}
    </div>
  );
}
