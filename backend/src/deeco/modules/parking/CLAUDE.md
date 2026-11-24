# Module: parking

Owner: Thuy. Zones, spaces, allocations and cards (#28).

## Owns

- Tables: `parking_zones`, `parking_spaces`, `parking_allocations`, `parking_cards`,
  `parking_card_events`.
- Files: `models.py`, `schemas.py`, `service.py`, `router.py`, `seed.py`.

## Calls

- `directory.service` for companies, members and vehicles; `platform` for the staff user.
  Never import directory's ORM models.

## Rules

- Availability and overlap are decided in code, in `service.py`, never by the AI.
- An allocation is only created or approved by staff; anything the AI proposes is a suggestion.
- Dates and money are calculated in code. VND amounts are integers.
- `tenant_id` on every table and query.

## Test

`uv run --locked pytest tests/modules/parking` from `backend/`. Most tests need PostgreSQL:
set `TEST_DATABASE_URL` (they are skipped otherwise). Coverage target 80% once the module is
complete.
