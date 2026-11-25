# Module: parking

Owner: Thuy. Zones, spaces, allocations and cards (#28), card replacement (#65, US-23).

## Owns

- Tables: `parking_zones`, `parking_spaces`, `parking_allocations`, `parking_cards`,
  `parking_card_events`, `parking_card_replacements` (migration 0009).
- A card replacement row is also the card fee line: billing (US-20) reads it through
  `service.list_card_fee_lines`, never from the table. One row per old card, so a double submit
  never makes a second fee.
- Files: `models.py`, `schemas.py`, `service.py`, `router.py`, `seed.py`.
- Approval (US-07) starts from a service request (channels `approval.py`), not from Admin.
  `create_allocation` takes `card_code` (the building's code: from stock, or added and
  issued) and `commit=False` for the caller's transaction; `list_request_allocations` lists
  what a request approved.

## Calls

- `directory.service` for companies, members and vehicles; `platform` for the staff user.
  Never import directory's ORM models.

## Rules

- Availability and overlap are decided in code, in `service.py`, never by the AI.
- An allocation is only created or approved by staff; anything the AI proposes is a suggestion.
- Dates and money are calculated in code. VND amounts are integers. The card fee (120,000 VND,
  VAT 10% pending BeBee's confirmation) and the 6-month chip warranty are in `service.py`.
- The replacement confirmation is built from the saved row in code, in English and Vietnamese;
  the AI may reword it later but never sets amounts or dates.
- `tenant_id` on every table and query.

## Test

`uv run --locked pytest tests/modules/parking` from `backend/`. Most tests need PostgreSQL:
set `TEST_DATABASE_URL` (they are skipped otherwise). Coverage target 80% once the module is
complete.
