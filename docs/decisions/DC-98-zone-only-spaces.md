# DC-98 · Manage parking by zone only, with space numbers made by code: design log

| | |
|---|---|
| Feature | Every zone is managed by its number of places; code makes, numbers (`<zone>-<nnn>`), renames and removes the spaces; the Parking spaces page becomes read-only |
| Issues | #98 in deecogroup/poc-intelligence-office-space-management; builds on DC-70 (PR #123, migration 0033) and US-21 (#62) |
| Written | Sat 12 Dec 2026, from `develop` at `22f08f0` (branch `feature/DC-98.zone-only-spaces`) |
| Read | #98 (no comments); `modules/parking/` (`service.py` zones, spaces, `_set_capacity`, `_first_free_space`, `update_allocation`, `swap_allocation`; `schemas.py`; `router.py`; `sheets.py`; `seed.py`), `modules/channels/approval.py`, `approval_all.py`, `vehicle_questions.py` (`_space_pattern`), `modules/imports/`, `shared/spreadsheet.py`, migration 0033, `tests/test_migrations.py`, the parking UI pages and the two approval screens |
| Owner / reviewer | Vy Phan / Thuy Tran (Parking) |

The issue's Decisions and Acceptance criteria (agreed 12 Dec 2026) are not re-opened here.
This log settles the details they leave open.

## What staff can do

1. Add a zone with a Name (`B1`, `B2-XM`), a Vehicle type and a number of Places. Code makes
   the spaces `B1-001` ... `B1-0nn`.
2. Change a zone's Places. Growing puts back places taken away earlier, then adds numbers after
   the zone's highest number ever. Shrinking removes free places from the top and is refused
   when too few are free.
3. Rename a zone: its spaces are renamed with it (`B1-003` becomes `B3-003`).
4. Delete a zone (unchanged).
5. See, on the read-only Parking spaces page, the spaces that are held, booked or offered, with
   holder, plate and card; search and the summary bar stay.
6. Add or edit a registration, swap a space type, approve a request: staff pick a zone (or
   none), never a space. Code takes the first free space.
7. Import zones, places and holders from the Parking spaces sheet without space numbers.

## Decisions taken (Vy as owner, 12 Dec 2026, within the issue's decisions)

### 1. The zone name is the number prefix, saved in capitals

- Rule (`ZONE_PREFIX` in `parking/schemas.py`, used by the schemas, the import and the
  migration): after trimming, `^[A-Z0-9]+(-[A-Z0-9]+)*$` on the upper-cased name, at most
  12 characters (`ZONE_NAME_MAX` goes from 50 to 12). So letters without accents, digits and
  `-`, no space, no leading, trailing or double `-`. The name is saved in capitals too, so the
  page shows `B1` beside `B1-001`. Names stay unique per tenant (case-insensitive, unchanged).
- The issue lists the allowed characters only; refusing a leading, trailing or double dash
  keeps numbers like `-B1--001` out. Whether a letter is required is open question 2.
- A number is `f"{zone.name}-{n:03d}"`: 3 digits, more past 999 (`B1-1000`). The order used
  everywhere (by length, then text) stays right.

### 2. The per-zone counter lives on the zone

- `parking_zones.next_space_number` (integer, not null, default 1, check `>= 1`). Only
  `_set_capacity` reads and raises it, under the zone row lock its callers already take
  (`update_zone`, `add_zone`, the import's `load_zone`, which must lock a saved zone with
  `FOR UPDATE`). A number is never given twice, even after its space is deleted.
- The old rule (`max(int(number)) + 1` over digit-only numbers) goes.

### 3. Growing and shrinking: `_set_capacity` for every zone

- Growing re-enables the zone's disabled spaces first, lowest number first, whatever their
  reason: after DC-98 the only way a space in an active zone is disabled is a capacity cut,
  or a staff block from before DC-98 that no screen can lift any more. Then it adds new
  numbers from the counter. A zone's Places is its active space count (`ZoneRead.places`,
  added, so the page stops working it out).
- Shrinking is unchanged: free spaces from the highest number down; a space with no history
  is deleted, one with history is blocked with `CAPACITY_REASON`; refused (nothing saved) when
  too few are free.
- `_set_capacity` gets `offer: bool = True`. The import passes `False` and offers after the
  zone's commit (as `offer_new_spaces` does today), so a new place goes to its file holder
  before the queue.

### 4. Rename renumbers the zone's spaces in the same transaction

- `update_zone` with a new name rewrites every space of the zone, any status:
  `number = f"{new}-{old.rsplit('-', 1)[1]}"`. The suffix keeps its digits. Spaces are
  per-zone unique, so no other zone is touched and no clash is possible within the zone.
- One audit entry on the zone: `name` from/to plus `spaces_renumbered: <count>`. No entry per
  space (the zone entry says all of it; space history is still read by id).
- Inactive (deleted) zones are never renamed or renumbered: they are hidden from every list
  and picker, and staff cannot open them.

### 5. The migration (0044, `0044_zone_only_spaces.py`, down_revision 0043)

- Upgrade, in order:
  1. Add `parking_zones.next_space_number` and `parking_spaces.legacy_number` (text, null).
  2. Check every **active** zone's name against the rule. Any that fails stops the
     migration with a message listing the names (zone names are not personal data).
  3. Upper-case active zone names.
  4. For each active zone, order its spaces by `length(number)`, `lower(number)`, `id`; copy
     `number` into `legacy_number`; write a temporary number (`~` + id) first, then the final
     `<ZONE>-<nnn>` (two passes, because the unique index is checked row by row); set
     `next_space_number` to count + 1.
  5. Drop `parking_zones.capacity_only`.
- **Inactive zones keep their spaces' numbers.** Their names are "<name> (deleted
  dd/mm/yyyy)", which cannot be a prefix, nobody can rename them, they are hidden from staff and
  Channels matches only current registrations. Stopping the migration for them would need a
  database fix no screen can make. Their `next_space_number` is count + 1 and never used.
- Done in Python with SQLAlchemy Core (select, compute, update), not PostgreSQL-only SQL, so
  the round trip also runs where the SQLite tests run (0043 already breaks those, a known
  follow-up; 0044 must not add to it). `drop_column` uses `batch_alter_table`.
- Downgrade: add `capacity_only` back (default false) and set it true for active zones
  whose restored numbers are all digits (how capacity zones numbered them; a best guess, as
  the flag's old value is not kept). Restore `number` from `legacy_number` where it is set
  (two passes per zone: every space to a temporary number, then to its final one). A space
  made after the upgrade (no `legacy_number`) keeps its new number, which the old rule
  accepts, unless an old number of its zone is the same ignoring case (old numbers already
  in the new form with gaps: D1-003, D1-010 became D1-001, D1-002 and the app then made
  D1-003); then it takes `<number>-2`, `-3`..., the first free one, in the zone's order, so
  downgrade always succeeds (found by QA). Drop both new columns. Names stay in capitals (every lookup ignores case).
- `legacy_number` is in the ORM model, so `alembic check` in `test_migrations.py` stays clean.
  It is also read by the Spaces page search (decision 6), so staff can find a space from a
  number a customer still quotes.
- Before deploy (issue criterion), run on staging and production:
  `SELECT tenant_id, name FROM parking_zones WHERE status = 'active' AND upper(trim(name)) !~ '^[A-Z0-9]+(-[A-Z0-9]+)*$' OR (status = 'active' AND length(trim(name)) > 12);`
  and rename what it lists in the app first.

### 6. The Parking spaces page is read-only

- Lists the spaces of active zones that are held, booked from a later day, or offered to the
  queue (US-09 hold), with holder, company, plate and card; free and disabled spaces are
  counted in the summary bar, not listed (as capacity zones show today). Zone filter, search
  (number, old number, company, member, plate) and the summary bar stay.
- Removed from the page: Add spaces (one or a range), row selection, Block, Unblock, Delete.
- `list_spaces` and `GET /parking/spaces` are unchanged apart from search matching
  `legacy_number`; the page filters what it shows.

### 7. Removed from the API, not answered with 410

- Routes removed: `POST /parking/spaces`, `/spaces/range`, `/spaces/bulk-disable`,
  `/spaces/bulk-enable`, `/spaces/bulk-delete`, `/spaces/{id}/disable`, `/spaces/{id}/enable`.
  The staff app is the only client and ships in the same image, so nothing calls an old
  route after a deploy. FastAPI answers 404/405.
- Service functions removed: `add_space`, `_add_space`, `add_space_range`,
  `space_range_numbers`, `disable_space`, `enable_space`, `disable_spaces`, `enable_spaces`,
  `delete_spaces`, `_bulk_spaces`. Kept (used by `_set_capacity` and `delete_zone`):
  `_disable`, `_enable`, `_delete_space`, `_in_use_reason`.
- Schemas removed: `SpaceCreate`, `SpaceRangeCreate`, `SpaceSelection`, `SpaceBulkDisable`,
  `SpaceBulkResult`, `SpaceRefused`, `SpaceBulkActionResult`, `SpaceDisable`, `SPACE_NUMBER`,
  `SPACE_NUMBER_MAX`; `capacity_only` leaves `ZoneCreate`, `ZoneUpdate` and `ZoneRead`.
  `ZoneCreate.capacity` becomes required (`places`, 1 to 500); `ZoneUpdate.capacity` stays
  optional (0 to 500). The JSON field stays `capacity` to keep the change small.

### 8. Picking a space: a zone or nothing, code takes the first free space

- One rule, `first_free_space` (today's `_first_free_space`, made public): the first free
  space by `check_availability` order (zone name, then number), within the zone when given,
  skipping `exclude` (spaces other lines of the same approval take). A space held for this
  waitlist entry or request is taken first. It returns a `SpaceCandidate` or raises
  `ConflictError`.
- `free_space_counts(session, tenant_id, vehicle_type, start_date, *, for_entry_id=None,
  for_request_id=None) -> list[ZoneFree]` (new, read only): each active zone of the type with
  its free count from the date, for the zone pickers.
- **Registration add** (`AllocationCreate`): the form sends `zone_id` or nothing.
  `space_id` stays in the schema for Channels' approval (decision 9).
- **Registration edit** (`AllocationUpdate`): `space_id` is removed; `zone_id` moves the
  registration to the first free space of another zone; the registration's own zone means no
  move (unchanged rule).
- **Space type swap** (`SwapRequest`): `space_id` is replaced by an optional `zone_id`.
  `swap_allocation` takes the space held for the holder's swap entry when there is one, else
  `first_free_space` in the zone or the type. `SwapPreview` gains `zones: list[ZoneFree]`.
- **Waitlist offers** (US-09) and **request holds** (US-24) already pick by code; unchanged.

### 9. Approval (US-07, DC-41): zone picker, the space still fixed before the reply

- The reply staff send names the space, so the approve call still carries the `space_id`
  the screen showed (`ApproveInput.space_id`, `ApproveAllLine.space_id` unchanged), and the
  existing `space_taken` check still catches a space taken meanwhile.
- `approval.proposal` takes `zone_id` instead of `space_id` (route query
  `GET /requests/{id}/approval?zone_id=`); `ApprovalAllLineChoice.space_id` becomes
  `zone_id`. The proposal picks the held space for this request or entry, else
  `parking.first_free_space(zone, exclude=taken_spaces)`, and returns `zones: list[ZoneFree]`
  and `zone_id` beside `space_id`. A zone with nothing free gives a `block` check
  `zone_full` ("No free space in zone B2 from dd/mm/yyyy. Pick another zone."). `spaces`
  (the candidate list) leaves `ApprovalProposal`.
- The screens show the zone picker ("Any zone" first) and the space code chose as text.
- No AI prompt changes: the draft and the AI keep reading `space_number` and `zone_name`.

### 10. Data import, Parking spaces sheet

- Columns: Zone, Vehicle type, **Places** (new, whole number 0 to 500), Holder plate, Card
  code, Card issued on, Start date, End date. Space number is gone from `SPACES.columns`.
- Places is the zone's total, given on any one of its rows. Two rows of a zone with different
  Places: an error on the later row. A new zone's name must pass the prefix rule (error on
  the row otherwise).
- Without Places on any row: a new zone gets one place per row (old files list one row per
  space, so they keep their size; a holder row and an empty row are each a place); a saved
  zone keeps its places.
- A zone ends with at least as many places as it needs: if the file's holder rows that are
  not Matched need more free places than the zone has, it grows by the shortfall, with a
  warning on the Places row ("Places raised from 20 to 23 for the holders in this file").
  Never past 500 places (`MAX_ZONE_PLACES`, as `ZoneUpdate`): when the holders or a new
  zone's rows need more, none of the zone's rows loads (an error on its Places row).
  A Places below the current count is applied after the holders are placed, through
  `_set_capacity`; refused (in use) is an error on that row and the zone keeps its places.
- A row with a holder takes the next free space in its zone (`first_free_space` with the
  spaces already given to earlier rows excluded), with today's overlap, hold and lease checks.
  Matched now means the same vehicle, zone and start date as a saved registration.
- A file with a Space number column loads; the sheet warning reads "Space number is
  ignored: code numbers the spaces (B1-001). Each holder takes the next free place in its
  zone." (instead of the generic "Columns not used").
- Templates (`imports/templates.py`, `frontend/public/templates/*.xlsx` via
  `scripts/import_templates.py`), the Read me sheet, `docs/samples/import/` (regenerate with
  `make_samples.py`) and the import page's help text change with it. Messages stay English.

### 11. Seed and demo data follow the format

- `seed.py`: `C1-001`...`C1-005`, `S1-001`...`S1-004`, free zones `C2-001`..., `S2-001`...,
  `next_space_number` set. The seed **ids keep their old keys** (`sid("space:C1-04")`), so a
  local database seeded before the migration merges into the renumbered rows instead of
  clashing on the unique number. `C1-004` keeps its "Pillar repair" block (a disabled space
  growing can put back, decision 3).
- `scripts/review_change_demo.py`, `scripts/us10_demo.py` and any other demo naming a space
  use the new numbers.

### 12. Nothing changes for Channels and Billing beyond the numbers

- `vehicle_questions._space_pattern` already matches `B1-001` (a letter and digits); only
  test fixtures change. Billing reads `space_number` live; no change.
- An email quoting an old hand-typed number no longer matches by number; the AI asks for the
  plate (issue, "Open with BeBee").
- The "which vehicle" question (`vehicle_questions.which_vehicle`, for Change vehicle,
  Adjust space and Cancel space) no longer asks for the space number, only the current plate
  and, when that alone says which, the owner's full name (Vy, 13 Dec 2026: customers rarely
  know a number code makes). A number they write anyway is still matched.

## Hard rules checked

- `tenant_id`: the two new columns sit on tenant tables; the migration updates per zone and
  tenant; `first_free_space` and `free_space_counts` filter by tenant.
- Module boundaries: Channels uses `parking.service.first_free_space` and
  `free_space_counts`, never `Space` or `Zone`; imports keeps calling `parking.sheets`.
- The AI never writes: unchanged; space choice is code.
- Dates and money: no change. Places is an integer count.
- English and Vietnamese: no new customer text. Staff errors follow the module's habit
  (Vietnamese service errors, English import messages and UI).
- PDPL: the migration's stop message holds zone names only.
- Single Alembic head: 0044 on top of 0043.
- Auth: removed routes go; every remaining or changed route keeps `current_staff_user`.

## Questions still open

1. **BeBee** (from the issue): tell customers who knew a hand-typed number? Default: leave
   it; staff can find an old number with the Spaces page search. Blocks nothing.
2. **Thuy / Vy**: must a zone name contain a letter? A zone named `1` gives `1-001`, which
   #87 never matches. Default: yes, require a letter (one line in `ZONE_PREFIX`'s check).
   Blocks nothing; step 1 builds the default.
3. **Thuy**: confirm dropping `capacity_only` (the issue leaves it to her). Default: drop.
4. **Ops (before deploy)**: run the query in decision 5 on staging and production and rename
   what it lists. Blocks the deploy, not the PR.
5. **Later**: drop `legacy_number` once production has run on the new numbers for a while?
   Default: keep it (it feeds the search).

## Delivery: one PR, four steps on `feature/DC-98.zone-only-spaces`

The UI calls the routes this ticket removes, so backend and UI merge together.

1. Backend, parking + Channels approval (backend-engineer).
2. Backend, data import sheet (backend-engineer), after 1.
3. Staff app (frontend-engineer), after 1 and 2 (types).
4. End-to-end check on a copy of real data, including the migration round trip
   (qa-engineer), after 3.
