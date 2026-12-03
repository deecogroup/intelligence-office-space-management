# Module: offices

Owner: Di. Office spaces: floors with their plan images, private offices and cowork rooms
marked on them (#75, DC-75). Next: AI room detection (#76), room leases (#77), rent on the
payment notice (#78). Design and decisions: `docs/decisions/DC-75-office-spaces.md`.

## Owns

- Tables: `offices_floors`, `offices_floor_plans`, `offices_rooms` (migration 0032).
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
- Files: `models.py`, `schemas.py`, `service.py`, `router.py`.

## Calls

- `platform` for the staff user. Nothing else yet. Leases (#77) will call `directory.service`
  for companies and the space limit; billing (#78) will call `offices.service` for rent lines.

## Rules

- `tenant_id` on every table and query. Money is whole VND, worked out in code.
- The AI never saves a room: its outlines are suggestions staff keep or discard (#76).
- Never import another module's ORM models.

## Test

`uv run --locked pytest tests/modules/offices` from `backend/`. Runs on SQLite, and on
PostgreSQL with `TEST_DATABASE_URL`.
