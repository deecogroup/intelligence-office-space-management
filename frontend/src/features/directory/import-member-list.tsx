"use client";

import { Alert, App, Button, Segmented, Steps, Table, Upload } from "antd";
import type { TableColumnsType, UploadFile } from "antd";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { Chip, SectionHeader, StatTile } from "@/components/ops";
import { TenantSelect, useDevTenant } from "@/features/dev-tenant";
import { apiRequest, errorMessage } from "@/lib/api";
import type { MemberImportReport, MemberImportRow } from "./types";

/**
 * Import the member list with emails (#60): the first load of 600–700 members. Same steps as
 * the parking list import: upload, check (a dry run that saves nothing), then load. Unlike the
 * parking list, a row with an error is skipped on its own; the other rows still load.
 */

export const MEMBER_IMPORT_HREF = "/admin/member-import";
const TEMPLATE_HREF = "/templates/member-list-template.xlsx";
const MAX_BYTES = 5 * 1024 * 1024;

type Filter = "all" | "errors" | "warnings";

const hasErrors = (row: MemberImportRow) => row.errors.length > 0;
const hasWarnings = (row: MemberImportRow) => row.warnings.length > 0;
const plural = (n: number, word: string) => `${n} ${n === 1 ? word : `${word}s`}`;

const ACTION_TEXT = {
  new: "New member",
  fill_email: "Email added",
  existing: "Already saved",
} as const;

/** How many rows of each action are ready to load. */
function counts(rows: MemberImportRow[]) {
  const ready = rows.filter((r) => !hasErrors(r) && r.member_action);
  return {
    ready: ready.length,
    new: ready.filter((r) => r.member_action === "new").length,
    fill: ready.filter((r) => r.member_action === "fill_email").length,
    existing: ready.filter((r) => r.member_action === "existing").length,
    companies: new Set(ready.filter((r) => r.company_action === "new").map((r) => r.company?.toLowerCase())).size,
  };
}

function sendList(tenantId: string, file: File, dryRun: boolean) {
  const body = new FormData();
  body.append("file", file);
  return apiRequest<MemberImportReport>(`/v1/directory/import/member-list?dry_run=${dryRun}`, {
    method: "POST",
    headers: { "X-Tenant-Id": tenantId },
    body,
  });
}

/** Admin > Customers > Import members. */
export function ImportMemberListPage() {
  const router = useRouter();
  const [tenantId, setTenantId] = useDevTenant();
  return (
    <>
      <div className="dev-tenant-row">
        <TenantSelect value={tenantId} onChange={setTenantId} />
      </div>
      <ImportMemberList key={tenantId} tenantId={tenantId} onOpenMembers={() => router.push("/admin/members")} />
    </>
  );
}

function ImportMemberList({ tenantId, onOpenMembers }: { tenantId: string; onOpenMembers: () => void }) {
  const { message, modal } = App.useApp();
  const [file, setFile] = useState<File | null>(null);
  const [fileErrors, setFileErrors] = useState<string[]>([]);
  const [checked, setChecked] = useState<MemberImportReport | null>(null);
  const [loaded, setLoaded] = useState<MemberImportReport | null>(null);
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

  function confirmLoad(report: MemberImportReport) {
    const c = counts(report.rows);
    const skipped = report.rows.filter(hasErrors).length;
    modal.confirm({
      title: `Load ${plural(c.ready, "row")} into Directory?`,
      content: (
        <>
          <p>
            Adds {plural(c.new, "new member")}
            {c.companies ? ` and ${plural(c.companies, "new company")}` : ""}, and adds the email of{" "}
            {plural(c.fill, "saved member")}. Saved names and roles are not changed.
          </p>
          {skipped > 0 && <p>{plural(skipped, "row")} with errors {skipped === 1 ? "is" : "are"} skipped.</p>}
        </>
      ),
      okText: `Load ${plural(c.ready, "row")}`,
      cancelText: "Cancel",
      onOk: async () => {
        if (!file) return;
        try {
          setLoaded(await sendList(tenantId, file, false));
        } catch (error) {
          message.error(errorMessage(error, "Could not load the list."));
        }
      },
    });
  }

  const step = loaded ? 3 : checked ? 1 : 0;
  return (
    <>
      <SectionHeader
        title="Import members"
        lead={
          loaded
            ? "The rows without errors are now in Directory."
            : checked
              ? "Check the rows before loading. A row with an error is skipped; the others load. Warnings do not stop a row."
              : "Add members with their emails from a spreadsheet, and add the email of members loaded from the parking list. The file is checked first; nothing is saved until you load it."
        }
      />
      <Steps
        current={step}
        size="small"
        style={{ maxWidth: 640 }}
        items={[{ title: "Upload the file" }, { title: "Check the rows" }, { title: "Load into Directory" }]}
      />
      {loaded ? (
        <LoadedView report={loaded} onAgain={reset} onOpenMembers={onOpenMembers} />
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
  const fileList: UploadFile[] = file
    ? [{ uid: "list", name: file.name, size: file.size, status: errors.length ? "error" : "done" }]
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
            errors.length === 1 ? errors[0] : <ul className="import-list">{errors.map((e) => <li key={e}>{e}</li>)}</ul>
          }
        />
      )}
      <div className="panel import-upload">
        <div className="import-panel-head">
          <h2>Member list</h2>
          <span className="import-actions-row">
            <a href={TEMPLATE_HREF} download>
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
          <p className="import-drop-title">Drop the member list here, or click to choose a file</p>
          <p className="ops-note">Excel file (.xlsx), up to 5 MB and 2,000 rows, in the member list template.</p>
        </Upload.Dragger>
        <dl className="import-facts">
          <dt>Columns</dt>
          <dd>
            Company, Full name and Email are required. Phone and Role (administrator or member; empty means member)
            are optional. Columns are found by their header, so their order does not matter.
          </dd>
          <dt>Matching</dt>
          <dd>
            First by email. Otherwise by company and full name, ignoring upper and lower case and accents: a member
            without an email gets the one in the file. Otherwise a new member, and a new company if no company has that
            name.
          </dd>
          <dt>Never changed</dt>
          <dd>Saved names, roles and emails. Differences are shown for you to fix by hand.</dd>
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

function Problems({ row }: { row: MemberImportRow }) {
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

function Action({ row, result }: { row: MemberImportRow; result: boolean }) {
  if (hasErrors(row)) return <Chip tone="danger">{result && !row.member_action ? "Skipped" : "Will be skipped"}</Chip>;
  if (!row.member_action) return null;
  if (result && !row.loaded) return <Chip tone="danger">Not saved</Chip>;
  const tone = row.member_action === "existing" ? "inactive" : row.member_action === "new" ? "new" : "active";
  return <Chip tone={tone}>{ACTION_TEXT[row.member_action]}</Chip>;
}

function columns(result: boolean): TableColumnsType<MemberImportRow> {
  return [
    { title: "Row", dataIndex: "row", width: 64 },
    {
      title: "Company",
      key: "company",
      render: (_, r) => (
        <>
          {r.company}
          {r.company_action === "new" && <span className="import-tag import-tag-new"> New</span>}
        </>
      ),
    },
    { title: "Full name", key: "name", render: (_, r) => <strong style={{ fontWeight: 600 }}>{r.full_name}</strong> },
    { title: "Email", dataIndex: "email" },
    { title: "Phone", dataIndex: "phone" },
    { title: "Role", key: "role", render: (_, r) => (r.role === "administrator" ? "Administrator" : r.role ? "Member" : "") },
    { title: result ? "Result" : "Loading will", key: "action", render: (_, r) => <Action row={r} result={result} /> },
    { title: "Problems", key: "problems", width: 320, render: (_, r) => <Problems row={r} /> },
  ];
}

function RowsTable({ rows, result }: { rows: MemberImportRow[]; result: boolean }) {
  return (
    <section className="list-card import-company">
      <Table<MemberImportRow>
        rowKey="row"
        size="small"
        columns={columns(result)}
        dataSource={rows}
        pagination={{ pageSize: 100, hideOnSinglePage: true }}
        scroll={{ x: 1000 }}
        rowClassName={(r) => (hasErrors(r) ? "import-row-error" : "")}
      />
    </section>
  );
}

function CheckView({
  report,
  fileName,
  onAgain,
  onLoad,
}: {
  report: MemberImportReport;
  fileName: string;
  onAgain: () => void;
  onLoad: () => void;
}) {
  const [filter, setFilter] = useState<Filter>("all");
  const rows = report.rows;
  const errorRows = rows.filter(hasErrors).length;
  const warningRows = rows.filter(hasWarnings).length;
  const c = counts(rows);
  const visible = rows.filter((r) => filter === "all" || (filter === "errors" ? hasErrors(r) : hasWarnings(r)));
  return (
    <>
      <div className="import-file">
        <span className="import-file-icon">XLSX</span>
        <span className="import-file-meta">
          <strong>{fileName}</strong>
          <small>Sheet: {report.sheet}</small>
        </span>
        <Button size="small" onClick={onAgain}>
          Upload a different file
        </Button>
      </div>
      <div className="stat-tiles import-tiles">
        <StatTile label="Rows read" value={rows.length} />
        <StatTile
          label="Ready to load"
          value={
            <>
              {c.ready}{" "}
              <small className="import-tile-note">
                {c.new} new · {c.fill} email added · {c.existing} saved
              </small>
            </>
          }
        />
        <StatTile label="New companies" value={c.companies} />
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
      <RowsTable rows={visible} result={false} />
      <div className="import-action-bar">
        <span>
          {c.ready ? (
            <strong>
              Loading adds {plural(c.new, "new member")} and the email of {plural(c.fill, "saved member")}.
            </strong>
          ) : (
            <strong>No row can be loaded yet.</strong>
          )}
          {errorRows > 0 && (
            <>
              <br />
              {plural(errorRows, "row")} with errors {errorRows === 1 ? "is" : "are"} skipped.
            </>
          )}
        </span>
        <span className="import-actions-row">
          <Button onClick={onAgain}>Upload a corrected file</Button>
          <Button type="primary" disabled={!c.ready} onClick={onLoad}>
            Load {plural(c.ready, "row")}
          </Button>
        </span>
      </div>
    </>
  );
}

function LoadedView({
  report,
  onAgain,
  onOpenMembers,
}: {
  report: MemberImportReport;
  onAgain: () => void;
  onOpenMembers: () => void;
}) {
  const loaded = report.rows.filter((r) => r.loaded);
  const skipped = report.rows.length - loaded.length;
  const added = loaded.filter((r) => r.member_action === "new").length;
  const filled = loaded.filter((r) => r.member_action === "fill_email").length;
  return (
    <>
      <Alert
        type={skipped ? "warning" : "success"}
        showIcon
        title={`${loaded.length} of ${plural(report.rows.length, "row")} loaded.`}
        description={`Added ${plural(added, "new member")} and the email of ${plural(filled, "saved member")}.${
          skipped ? ` ${plural(skipped, "row")} ${skipped === 1 ? "was" : "were"} skipped: fix ${skipped === 1 ? "it" : "them"} and upload the file again.` : ""
        } Every change is recorded in the history.`}
      />
      <RowsTable rows={report.rows} result />
      <div className="import-actions-row">
        <Button type="primary" onClick={onAgain}>
          Upload the corrected file
        </Button>
        <Button onClick={onOpenMembers}>View members</Button>
        <span className="ops-note">Uploading again is safe: loaded rows match by email and are not added twice.</span>
      </div>
    </>
  );
}
