# DC-75 · Office spaces (floor plans, rooms, room leases, rent on the notice): design log

| | |
|---|---|
| Feature | Office spaces: floor plans with rooms, private offices and cowork rooms leased to companies, monthly rent on the payment notice |
| Issues | #75 (PR 1), #76 (PR 2), #77 (PR 3), #78 (PR 4) in deecogroup/poc-intelligence-office-space-management |
| Written | Thu 3 Dec 2026, from `develop` at `5b2c962` |
| Read | `modules/parking/` (lease limit, row locks), `modules/billing/` (`generate_notices`, `_add_lines`, `calculate_line`), `modules/directory/` (`get_space_limit`), `modules/channels/llm.py` (`call_structured`), DC-61 decision log |

## What staff can do

1. Add a floor and upload its floor plan image.
2. Press "Detect rooms": the AI suggests each room's outline and label on the image. Staff keep,
   move, relabel or delete each suggestion. Where the AI finds nothing, staff draw a rectangle or
   polygon over the room themselves.
3. For each room, fill in: name, type (private office or cowork), max seats, car and scooter
   parking allowed, area (m²), monthly fee.
4. Lease a room to a company: a private office to one company, a cowork room by seats to
   several companies. Start date, optional end date.
5. Each month, the company's payment notice gets a rent line per lease, worked out by day.

## Decisions taken (Di, 3 Dec 2026)

### 1. A new module, `offices`

- Owns floors, floor plan images, rooms and room leases. Calls `directory.service` for
  companies and the space limit; billing calls `offices.service` for rent lines. It never
  imports another module's ORM models, and no module imports its models.
- Tables (one migration, single Alembic head, `tenant_id` on every table):
  - `offices_floors`: building/floor name, sort order, active.
  - `offices_floor_plans`: the image bytes (`bytea`), content type, size, width and height in
    pixels, uploaded by and at. One current plan per floor; a new upload replaces it.
  - `offices_rooms`: floor, name, `kind` (`private_office` | `cowork`), `max_seats`,
    `car_parking`, `scooter_parking`, `area_m2` (`Numeric(8,2)`), `monthly_fee` (integer VND),
    `service_fee_per_m2` (integer VND per m² per month, private offices only, see 7),
    `deposit_months` (default 2, see 8), `features` (list of fixed codes, see 9), `notes`,
    `outline` (JSON polygon, see 3), `outline_source` (`ai` | `staff`), active.
  - `offices_room_leases`: room, company, `seats` (cowork only), `car_parking`,
    `scooter_parking`, `monthly_fee`, `service_fee` and `deposit` (all copied when the lease
    is made, so a later price change does not change it), `deposit_received_on`,
    `deposit_returned_on`, `start_date`, `end_date`, `end_reason`, `notes`, created by.
  - `offices_llm_calls`: one row per room detection call (ids, counts, error codes only).

### 2. Rooms are found by the AI first, then corrected or drawn by staff

- "Detect rooms (AI)" sends the plan image to Claude (`offices/detection.py`, built in DC-76)
  and asks for a JSON answer that must match a schema (structured outputs): for each room its
  label, kind (private office, cowork, meeting room or unknown), the area printed on the plan
  if any, and its outline. Code then checks every suggestion and drops the ones that cannot be
  a room (fewer than 3 or more than 50 points, off the plan, a speck). Nothing is saved: the
  page shows them dashed, and a room exists only when staff add it and fill in its seats and
  fees. A suggestion with the name of a room staff already added can set that room's outline
  instead. This keeps the rule "the AI never writes data"; the AI never sets seats, parking or
  money, and never estimates an area.
- The plan holds no personal data, so sending it to the AI is within PDPL. Logs keep the floor
  id and the number of rooms found, never the image or the labels.
- If the AI times out or finds nothing, the page says so and staff draw instead. Drawing is
  always available, also next to AI suggestions.
- Model: a per-task setting `LLM_MODEL_DETECT_ROOMS`, default `claude-opus-5-5` (reading wall
  lines on a plan needs more than the Haiku default used for emails, and a floor is detected a
  handful of times, so cost is small). Effort `medium`, timeout `LLM_TIMEOUT_DETECT_ROOMS_SECONDS`
  (120 s), the SDK's two retries. A refused request is passed on to another model by the
  API's server-side fallback (beta `server-side-fallback-2026-07-01`, `fallbacks: "default"`).
  The plan is shrunk to 1568 pixels on the long side before it is sent. `MOCK_LLM=1` returns
  two fixed rectangles so local runs work without a key; tests use a fake transport.
- Each call writes one `offices_llm_calls` row (migration 0033): model, prompt version, tokens,
  time, status (`ok`, `error`, `invalid`, `refused`), error code, rooms found and dropped.

### 2a. Max seats are suggested, never set: desks counted, else area ÷ m² per seat

- Decided by Di, 3 Dec 2026, during DC-76. The AI counts the desks drawn inside each room
  (`desks`, null when none are drawn, never estimated from size). When there are none, code
  works out `area ÷ OFFICES_M2_PER_SEAT`, rounded down (part of a seat is no seat), from the
  area printed on the plan. The suggestion says which it was ("desks counted" or "from area").
- `OFFICES_M2_PER_SEAT` is config, default **2 m² per seat**, BeBee's figure (confirmed through
  Di, 3 Dec 2026). A 30 m² office suggests 15 seats; staff always confirm or change the number
  before saving.
- Changing it needs no code change (Di): locally `OFFICES_M2_PER_SEAT=…` in `backend/.env`;
  on staging `offices_m2_per_seat` in `infra/envs/staging/terraform.tfvars`, then
  `terraform apply` (the model is `llm_model_detect_rooms` there). Unset keeps the app default.
- The room form also shows the area rule as staff type an area ("At 2 m² per seat, 24 m² fits
  12 seats. Use 12"), from `GET /offices/seat-rule`, with or without the AI.

### 3. Outlines are stored as fractions of the image size

- A polygon is a list of `[x, y]` points between 0 and 1 (a rectangle is 4 points). The outline
  stays right when the image is shown at any size, and the AI's answer uses the same form, so
  checking it is one rule: 3 to 50 points, each between 0 and 1.
- A new plan image for the floor keeps the rooms but marks their outlines "to check" on the
  page, because the old outlines may no longer fit.

### 4. Two room types, one lease table

- Private office: at most one company at a time. `seats` is empty; the fee is the room's
  `monthly_fee`; the lease takes the room's car and scooter parking.
- Cowork: several companies at once, each with a number of seats. The fee is per seat
  (`monthly_fee` × seats). The seats of the leases running on any one day never go past
  `max_seats`. Each cowork lease states its own car and scooter spaces, and the leases
  running on any one day never go past the room's `car_parking` / `scooter_parking`
  (Di, 3 Dec 2026).
- Overlap and seat totals are checked in code, with the room row locked (same as parking's
  `create_allocation`), so two leases saved at the same moment are checked one after the other.
- Ending a lease: set the last day (`end_lease`); a lease never deleted once a notice used it.
  A lease made by mistake can be voided before its start.

### 5. A room's parking adds to the company's space limit

> Removed on 28 Dec 2026 (DC-100): companies have no space limit any more.

- Today `directory_companies.car_space_limit` / `scooter_space_limit` are typed by hand, and
  parking refuses an allocation past them (`get_space_limit`).
- From now on, for a company that has at least one running room lease, the limit is the sum of
  the `car_parking` / `scooter_parking` of its leases running today. `offices` works it out and
  sets it through a new `directory.service.set_space_limits_from_leases(company_id, car,
  scooter, actor)`, which writes an audit entry. The Directory page shows the limit as
  "from room leases" and does not let staff type it for that company.
- When a lease starts or ends (the day after its last day), the daily pass recomputes it. A
  lower limit never ends existing parking allocations; it only refuses new ones past it, and
  the page warns staff when a company holds more spaces than its new limit.

### 6. Rent is charged by day

- One rent line per lease per month:
  `amount = round_half_up(monthly_fee × days leased in the month ÷ days in the month)`, whole
  đồng. A full month is exactly `monthly_fee` (no rounding). Cowork: `monthly_fee` is already
  per seat × seats.
- VAT 10% per line, rounded half up, through billing's existing `calculate_line` (confirmed by
  Di, 3 Dec 2026).
- Billing reads the lines through `offices.service.list_rent_lines(month)` (company, room,
  lease, days, amount), like card fees. A new `line_type = 'office_rent'` (migration widens
  the check constraint; vehicle type and billing unit stay empty for it).
- A company with only a room lease and no parking now gets a notice too.
- The line text on the notice is in English and Vietnamese, for example
  "Office rent: Room 3.02, 1–31 Dec 2026" / "Tiền thuê văn phòng: Phòng 3.02, 1–31/12/2026",
  and for cowork "Cowork: Room 3.05, 4 seats, 15–31 Dec 2026" /
  "Chỗ ngồi chung: Phòng 3.05, 4 chỗ, 15–31/12/2026".
- Recheck (US-13) and corrections (US-14) recompute rent lines from the same function, so the
  rule is written once and tested once.

### 7. Private offices carry a monthly service charge per m²

- Confirmed by BeBee through Di, 3 Dec 2026: they charge it, as its own notice line.

- Offices in Vietnam usually charge a management fee (phí quản lý: cleaning, security, common
  areas) per m² per month on top of rent. A private office lease copies
  `service_fee = service_fee_per_m2 × area_m2` (whole đồng, half up). Left empty, no line.
- It is its own notice line, `line_type = 'office_service'`, worked out by day like rent, 10%
  VAT. "Service charge: Room 3.02, 25 m², 1–31 Dec 2026" /
  "Phí quản lý: Phòng 3.02, 25 m², 1–31/12/2026".
- Cowork seats have no service charge: it is included in the seat fee.
- Electricity and water by meter are not included. They need readings each month, which is a
  separate feature if BeBee wants it.

### 8. The deposit is recorded on the lease, never on the notice

- Confirmed by BeBee through Di, 3 Dec 2026: 2 months of fees, recorded on the lease, not billed
  on the notice.

- `deposit` is proposed as `monthly_fee × deposit_months` (plus the service charge for a
  private office) and staff can change it before saving. Staff tick the day it was received and
  the day it was returned.
- It is not a notice line: a deposit is held and returned, not earned, so it is not taxed and
  not part of the monthly charge. The lease page shows "Deposit not received" until it is.
  Billing the deposit on a notice can come later if BeBee asks.

### 9. Features are fixed codes shown in both languages

- `features` is a list from a fixed set: `window`, `furnished`, `air_conditioning`,
  `meeting_table`, `private_toilet`, `lockable`. Staff filter rooms by them. Codes, not free
  text, so the page can show them in English and Vietnamese. `notes` is free text for staff
  only and never goes to the AI or to customers.

### 10. Floor plans are images only, for now

- PNG, JPEG and WebP up to 10 MB (Di, 3 Dec 2026). The type is checked from the file's
  first bytes, not its name, and the width and height are read when it is saved. PDF and DWG
  can come later; a PDF would be turned into an image of its first page.
- The image is kept in PostgreSQL (`bytea`), so it is in the same backups and needs no new Azure
  resource. If plans become many or large (well over 100 images, or more than 10 MB each),
  Azure Blob Storage would be better and needs a Terraform change first.

### 11. Built in DC-77 (3 Dec 2026)

- A lease's fees are copied from the room when it is made (decision 1), so a later price change
  does not change it. A cowork lease keeps its seat fee; its monthly fee is seat fee × seats.
- Capacity is checked on every day of the lease, not only its first: on the first day and on
  each later start of another lease, the days use can go up. The refusal names the day ("On 15
  Jan 2027 3.05 would have 21 of 20 seats leased. 8 are free then.").
- A lease that has started is ended with its last day; only a lease that has not started can
  be voided (made by mistake). Seats and parking of a lease do not change after it is made:
  end it and make a new one, so billing history stays true.
- A room keeps what its current and future leases need: no new kind, no fewer seats or parking
  than leased on some day ahead, not inactive. A room that was ever leased is not deleted.
- Space limits (decision 5): the flag `space_limit_from_leases` on the company marks limits
  set from leases. When the company no longer leases a room, the flag is released and the last
  limits stay, so parking it still holds is not suddenly unlimited; staff may change them.
- The daily pass runs with parking's (hourly, `parking_daily_interval_seconds`), for the
  tenants the worker serves, until the job queue (#21).

### 12. Built in DC-78 (3 Dec 2026)

- `rules.prorate` (Office spaces) is the only by-day rule: generation and the recheck both
  call it, from the inputs kept in the notice's snapshot (`fee`, `days`, `days_in_month` per
  office line), so they cannot disagree.
- A notice with only office lines rechecks without rate cards: rates are needed only for
  parking allocation lines.
- The PDF invoice takes office lines from the stored notice lines, so it always shows what the
  notice charges; parking rows are still rebuilt from the allocations, as before.
- The line text is English then Vietnamese, split on " / ": the staff page shows the English
  half, the Vietnamese PDF the Vietnamese half, the email only the total.
- Migration 0035 widens `ck_billing_notice_lines_line_type`. On SQLite that check had been lost
  when 0030 rebuilt the table, so 0035 drops it only where present and its downgrade leaves
  each database as it was.

## Questions still open

None. BeBee confirmed the service charge (7), the deposit (8) and 2 m² per seat (2a) on
3 Dec 2026, so PR 4 has no open question left.

## Delivery: four PRs, each usable on its own

| # | PR | Backend | Staff app |
|---|---|---|---|
| 1 | Floors, plans, rooms | `offices` module, migration, upload/serve image, room CRUD with outline | Admin > Office spaces: floors list, floor page with the plan, drawing rectangles and polygons, room panel |
| 2 | AI room detection | `offices/detection.py` with structured outputs, mock answer, `LLM_MODEL_DETECT_ROOMS`, `offices_llm_calls` | "Detect rooms" button, suggestions shown dashed, keep / edit / discard each |
| 3 | Room leases | leases (private + cowork), locks, seat, parking and overlap checks, deposit dates, space limit from leases, daily pass | Leases on the room panel and on the company page; limit shown as "from room leases" |
| 4 | Rent on the notice | `list_rent_lines`, `office_rent` and `office_service` line types, recheck and correction support, EN/VI text | Rent and service lines on the notice detail |

## Shared code

Not shared, decided while building DC-76 (3 Dec 2026). The first plan was to move the core of
`channels/llm.py` (`call_structured`) to `shared/`. It does not fit room detection: it forces a
tool call, which current models such as Claude Opus 5.5 refuse (400), caps answers at 1,024
tokens, and sends text only. Room detection is one plain Messages call with an image and a JSON
schema, so `offices/detection.py` makes it itself with the SDK's own retries and logs to its
own `offices_llm_calls` table. Channels is unchanged. If a third module needs Claude, that is
the time to extract what the two have in common.
