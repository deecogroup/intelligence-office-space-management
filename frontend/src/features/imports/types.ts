/** The data import report (#79), as `POST /v1/imports` returns it. */

/** The kinds a tab imports on its own; the whole workbook sends no kind. */
export type SheetKind = "companies" | "members" | "vehicles";

/**
 * new: adds a record. filled: fills a saved record's empty fields. matched: already saved,
 * nothing to change. error: skipped, with the reason. skipped: left out because a row it
 * depends on (its company or owner) has an error.
 */
export type RowStatus = "new" | "matched" | "filled" | "error" | "skipped";

export type SheetColumn = {
  field: string;
  label: string;
  /** The column's number in Excel (1 = A); null for a value the app works out. */
  column: number | null;
  /** The values allowed, when fixed. */
  choices: string[];
};

export type RowReport = {
  /** The Excel row number. */
  row: number;
  /** What the row is about: a company name, a member's name, a plate. */
  key: string | null;
  status: RowStatus;
  /** The row's cells as text, by field. */
  cells: Record<string, string | null>;
  errors: string[];
  warnings: string[];
  loaded: boolean;
};

export type SheetReport = {
  name: string;
  /** companies, members, vehicles or parking-list; null when the sheet was not recognised. */
  kind: string | null;
  label: string | null;
  /** More about the sheet, such as the monthly list's month. */
  detail: string | null;
  /** checked: its rows were read. skipped: not imported. error: nothing from it loads. */
  status: "checked" | "skipped" | "error";
  errors: string[];
  warnings: string[];
  counts: Partial<Record<RowStatus, number>>;
  loaded: number;
  columns: SheetColumn[];
  rows: RowReport[];
};

export type ImportReport = {
  dry_run: boolean;
  kind: SheetKind | null;
  /** Problems with the file itself: nothing was read. */
  errors: string[];
  sheets: SheetReport[];
};
