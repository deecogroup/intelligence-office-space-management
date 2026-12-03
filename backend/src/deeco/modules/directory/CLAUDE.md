# Module: directory

Owner: Vy. Companies, members and vehicles (#23, #26, #60).

## Owns

- Tables: `directory_companies`, `directory_members`, `directory_vehicles`,
  `directory_company_emails`, `directory_member_identities`.
- Files: `models.py`, `schemas.py`, `service.py`, `router.py`, `permissions.py`, `audit.py`,
  `seed.py`, `parking_list.py` (monthly parking list import, #26), `member_list.py` (member
  list import with emails, #60).
- Tax code (#73): `_check_tax_code` in `create_company` / `update_company` accepts 10 digits,
  or 10 digits, `-` and 3 digits for a branch, and refuses a code another company of the
  tenant has (active or deactivated, 409 naming it). It runs only when a code is entered or
  changed, so companies saved before the check keep their old code until staff change it.

- Space limits from room leases (DC-77, migration 0034): `space_limit_from_leases` on a
  company is set by Office spaces through `set_space_limits_from_leases` (flush only, audited,
  company row locked) while the company leases a room; its car and scooter limits are then the
  parking of its running leases, and `update_company` refuses typed limits. Released (limits
  kept, typing allowed) when it leases no room. `companies_with_limits_from_leases` lists them.

## Calls

- `platform` for the current staff user. Other modules read directory data only through
  `directory.service` and its schemas.
- Known senders (#60): a change that may make a sender known (member created, email set or
  filled by an import, address added, member reactivated) notes the channel and address on
  the session (`_sender_may_be_known`); after the commit `service.on_sender_known`
  subscribers get them, in their own session. Directory imports no other module for this.
  Channels subscribes in the API (`channels.service.match_senders_on_directory_changes`) and
  continues the requests waiting on that sender. A new path that makes a sender known: call
  `_sender_may_be_known` before the commit.

## Rules

- `tenant_id` on every table and query.
- Personal data (names, emails, plates) never goes into logs or AI prompts beyond what the
  feature needs.
- Changes to members or vehicles go through `audit.py`.
- Messages staff see are English, like the rest of the staff app. The Vietnamese words in the
  import files are column headers to match, not messages.
- Never import another module's ORM models.

## Test

`uv run --locked pytest tests/modules/directory` from `backend/`.
