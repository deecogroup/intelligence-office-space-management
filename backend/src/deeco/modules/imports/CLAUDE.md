# Module: imports

Owner: Vy. The data import (#79): one Excel workbook with a sheet per kind of record, or one
kind at a time from its Data import tab.

## Owns

- No tables. `service.run_import` opens the file (`shared/spreadsheet.py`), finds each sheet's
  kind (a Read me sheet is skipped; then the monthly parking list, the sheet's name, its
  header row), hands the sheets to the module that owns them, commits once per company (once
  per zone for Parking spaces), and builds the report (each row's cells, status and
  messages). Load order: companies, members, vehicles, parking spaces, then the monthly
  parking list, checked again after the other sheets so it matches what they added.
  `service.report_workbook` gives the file back with Status and Messages columns.
- A Parking spaces row is a place in a zone (DC-98: no space number; code numbers the
  spaces and each holder takes the zone's next free place; Places, given once per zone, is
  its total). It can make two records: the place, and the holder's registration
  (`linked_status`, `linked_loaded`, counted apart in `linked_counts`). Its status is `new`
  when the load adds places for it (a new zone, a holder the zone grows for, a larger
  Places), `matched` otherwise. The place loads even when its registration cannot. An old
  file's Space number column loads, with one sheet warning that it is ignored.
- `ImportReport.effects` says, on a check, what loading sets off besides the rows (after a
  load, only `offers` is filled in: the offers made). `offers` (new places left free,
  offered to the waitlist after the zone's commit), `resumed_requests` (requests waiting on
  an unknown sender whose email the file adds to a member; Directory's sender-known hook
  resumes them after commit) and `billing_gaps` (companies that will hold spaces without a
  notice email, tax code or billing address).
- `templates.py` builds the downloadable templates from the same sheet specs (column hints,
  examples, dropdowns); `scripts/import_templates.py` writes them to
  `frontend/public/templates/`, and `test_templates.py` fails while those files are stale.
- Routes: `POST /imports` (`dry_run`, default true; optional `kind`) and `POST /imports/report`,
  both behind `StaffUserDep`: the signed-in user is the actor on every change.
- Corrections: staff can correct a row's cells on the check screen. Every call sends the file
  again with an `edits` form field (sheet, Excel row, column, value; at most 500), and
  `shared.spreadsheet.apply_edits` writes them into the in-memory copy before it is read, so
  a corrected value goes through the same checks. Corrected values are always text, and
  formula cells keep the value Excel last worked out. Staff's own file is never changed.
- The file is read during the request and not kept. Logs hold no cell values (PDPL).

## Calls

- `directory.workbook` (Companies, Members, Vehicles: `SHEETS`, `check_sheets`, `load_group`).
- `directory.parking_list` (the monthly parking list: `read_parking_list`,
  `check_parking_list`, `load_parking_company`). Its own tab keeps its Directory route.
- `parking.sheets` (Parking spaces: `SPACES`, `check_spaces`, `load_zone`,
  `offer_new_spaces`). Holder plates are found with `directory.find_vehicle_by_plate`, or
  on the file's Vehicles sheet when it will load.
- `channels.count_waiting_on_senders` (read only) for `resumed_requests`.
- Never another module's models or tables; each sheet's rules stay in the module that owns
  its records.

## Rules

- Every good row loads; a row whose company or owner row has an error is skipped.
- Messages staff see are English.
- Limits: 5 MB, 20 sheets, 2,000 data rows per sheet (`shared/spreadsheet.py`).

## Test

`TEST_DATABASE_URL=... uv run --locked pytest tests/modules/imports` from `backend/`
(PostgreSQL only).
