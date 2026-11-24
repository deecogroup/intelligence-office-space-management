# Module: billing

Owner: Ti. Payment notices (#33). No code yet: only `__init__.py` and this file.

## Owns

- Payment notices and their amounts. Tables: none yet.

## Calls

- `parking.service` for allocations and `directory.service` for companies, through public
  services and schemas only.

## Rules

- All money is calculated in code, never by the AI. VND amounts are integers.
- Half-month and 10% VAT rules follow the architecture decisions; write each rule as a tested
  function.
- Notices shown to customers exist in English and Vietnamese.
- `tenant_id` on every table and query. Coverage target 80%.

## Test

`uv run --locked pytest tests/modules/billing` from `backend/`.
