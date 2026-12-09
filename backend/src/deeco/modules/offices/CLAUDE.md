# Module: offices

Owner: Di. Office spaces: floors with their plan images, private offices and cowork rooms
marked on them (#75, DC-75), AI room detection (#76, DC-76), room leases (#77, DC-77), rent
on the payment notice (#78, DC-78, built in billing). Design and decisions: `docs/decisions/DC-75-office-spaces.md`.

## Owns

- Tables: `offices_floors`, `offices_floor_plans`, `offices_rooms` (migration 0038),
  `offices_llm_calls` (0039), `offices_room_leases` (0040).
- Floors: unique name per tenant (case-insensitive, trimmed, inner spaces collapsed), listed
  by `sort_order` then name. `delete_floor` only for a floor with no rooms; its plan goes with it.
- Plan images: one per floor, the bytes in `offices_floor_plans.data`. `read_plan_image`
  checks the file from its own bytes (Pillow): PNG, JPEG or WebP, at most 10 MB and 100
  megapixels, not damaged. A new upload replaces the row and marks the floor's outlined rooms
  `outline_to_check`; drawing a room's outline again clears it. `GET .../plan` serves the
  bytes with `nosniff`. Plans hold no personal data.
- Rooms: `kind` is `private_office` (one company, fee per room) or `cowork` (by seat, fee per
  seat). `outline` is a polygon of 3 to 50 `[x, y]` points, each a fraction (0 to 1) of the
  plan's size, rounded to 4 decimals; stored as SQL NULL when absent (`none_as_null`).
  `outline_source` is `staff` or `ai` (an AI suggestion staff kept, #76). Name unique per
  floor (case-insensitive). The service charge per m² is for private offices only (a cowork
  seat fee includes it); `monthly_service_fee` is worked out in code, whole VND half up.
  `features` are fixed codes (`schemas.RoomFeature`) the page shows in English and
  Vietnamese. `notes` are for staff only: never in logs, AI prompts or customer text.
- Room detection (DC-76, `detection.py`, `POST /offices/floors/{id}/detect-rooms`): the plan,
  shrunk to 1568 px on the long side and flattened on white, goes to Claude
  (`LLM_MODEL_DETECT_ROOMS`, default `claude-opus-5-5`, effort `medium`) with the prompt in
  `prompts/detect_rooms.v2.md` (v1 kept for the log) and a JSON schema (`output_config.format`). No forced tool use
  (current models refuse it). Server-side refusal fallback (`fallbacks: "default"`). The SDK
  retries twice. `_suggestion` checks each room: 3 to 50 points within the plan (2% slack moved
  onto the edge), at least 0.05% of the plan, label trimmed to 60, printed area kept only when
  0 < area <= 100,000; `existing_room_id` when a room of that name is already on the floor.
  Seats: the AI's `desks` count (1 to 1,000, else ignored), otherwise
  `service.seats_for_area(area, OFFICES_M2_PER_SEAT)` (default 2, rounded down), with
  `seats_source` `desks` or `area`. `GET /offices/seat-rule` gives the page the same ratio.
  A suggestion only: staff confirm max seats in the room form.
  Nothing is saved; every call writes one `offices_llm_calls` row (ids, counts, error codes)
  and commits it. No usable answer raises `DetectionFailed` (422, a message telling staff to
  draw). `MOCK_LLM=1` answers two fixed rooms; tests replace `detection.default_transport`.
- Room leases (DC-77, `leases.py`): a private office leased whole to one company, or seats in
  a cowork room. A lease copies the room's fees when made (`rules.lease_fees`: private = room
  fee + service charge per m² × area; cowork = seat fee × seats, no service charge) and
  proposes `rules.proposed_deposit` (deposit months × fees, editable). Parking defaults to the
  room's for a private office, none for cowork. `_check_capacity`, with the room row locked:
  one company per private office on any day; a cowork room's seats and parking never past the
  room's on any day (checked at the window's first day and each later start). A later last day
  is checked again; a lease is voided only before its first day; never deleted. Status
  (`upcoming`, `running`, `ended`, `voided`) is derived from today (Vietnam). The room's own
  rules: kind, inactive, fewer seats or parking than leased ahead are refused
  (`check_room_change`); a room with any lease is not deleted. `occupancy` gives today's
  companies and use for the rooms list. `quote` gives fees, deposit and what is free.
- Space limits: after each lease change, and in the daily pass (`daily.py`, worker thread
  `offices-daily`), `refresh_space_limits` sets each company's car and scooter limits in
  Directory to the parking of its running leases (`directory.set_space_limits_from_leases`),
  and releases them (staff may type them again, last values kept) once it leases no room.
- Files: `models.py`, `schemas.py`, `service.py`, `router.py`, `rules.py`, `leases.py`,
  `daily.py`, `detection.py`, `prompts/`.

## Calls

- `platform` for the staff user, and Claude (Anthropic SDK) for room detection. Not
  `channels/llm.py`: see "Shared code" in the design log.
- `directory.service` for companies (`get_company`, `get_companies`) and their space limits
  (`set_space_limits_from_leases`, `companies_with_limits_from_leases`). The lease table has a
  composite foreign key to `directory_companies` (like parking's), never a query of it.
- Billing (DC-78) reads `leases.rent_lines(year, month)`: per lease running in the month
  (voided left out), its days in the month and `rules.prorate` of its copied rent and service
  charge. Billing makes the notice lines, VAT and text; Office spaces owns the by-day rule.

## Rules

- `tenant_id` on every table and query. Money is whole VND, worked out in code.
- The AI never saves a room: its outlines are suggestions staff keep or discard. It never sets
  seats, parking or money, and its prompt treats text on the plan as data, not instructions.
- Never import another module's ORM models.

## Test

`uv run --locked pytest tests/modules/offices` from `backend/`. Runs on SQLite, and on
PostgreSQL with `TEST_DATABASE_URL`.
