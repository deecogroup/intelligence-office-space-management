# Module: directory

Owner: Vy. Companies, members and vehicles (#23, #26).

## Owns

- Tables: `directory_companies`, `directory_members`, `directory_vehicles`,
  `directory_company_emails`, `directory_member_identities`.
- Files: `models.py`, `schemas.py`, `service.py`, `router.py`, `permissions.py`, `audit.py`,
  `seed.py`.

## Calls

- `platform` for the current staff user. Other modules read directory data only through
  `directory.service` and its schemas.

## Rules

- `tenant_id` on every table and query.
- Personal data (names, emails, plates) never goes into logs or AI prompts beyond what the
  feature needs.
- Changes to members or vehicles go through `audit.py`.
- Never import another module's ORM models.

## Test

`uv run --locked pytest tests/modules/directory` from `backend/`.
