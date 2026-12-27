# Module: directory

Owner: Vy. Companies, members and vehicles (#23, #26, #60).

## Owns

- Tables: `directory_companies`, `directory_members`, `directory_vehicles`,
  `directory_company_emails`, `directory_member_identities`.
- Files: `models.py`, `schemas.py`, `service.py`, `router.py`, `permissions.py`, `audit.py`,
  `seed.py`, `parking_list.py` (monthly parking list import, #26: every row without an error
  loads in its own savepoint, owners match ignoring case and accents; `imports` also runs it
  on a sheet of a whole workbook), `workbook.py` (the Companies, Members and Vehicles sheets
  of the data import, #79; `imports` runs it). The #60 member list import is now the Members
  sheet of `workbook.py`.
- Data import (#79): `workbook.check_sheets` checks the sheets against each other and the saved
  directory and returns a plan by company; `workbook.load_group` saves one company's good rows,
  each in a savepoint, and never commits (`imports` commits per company). It never overwrites:
  only blank fields are filled (`_fill_company`, `_fill_member_contact`, `_fill_vehicle_brand`,
  `_add_company_email`, all flush only). `_save` leaves a failed row to its savepoint instead
  of rolling back the whole transaction.
- Tax code (#73): `_check_tax_code` in `create_company` / `update_company` accepts 10 digits,
  or 10 digits, `-` and 3 digits for a branch, and refuses a code another company of the
  tenant has (active or deactivated, 409 naming it). It runs only when a code is entered or
  changed, so companies saved before the check keep their old code until staff change it.

- Bicycles have no plate: `VehicleCreate(bicycle=True)` saves a `scooter` whose `plate` is a
  reference made by code (`bicycle_reference`, `BIKE-3F9A2C`). The reference is what marks a
  bicycle (`is_bicycle_reference`); there is no column for it. The imports still need a plate.
- Space limits from room leases (DC-77, migration 0040): `space_limit_from_leases` on a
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
- Blocked senders (DC-82): `count_active_members_on_email_domain` (read only) tells Channels
  whether active members write from a domain, so it refuses to block it.
  `find_member_by_name` (read only) gives Channels the one active member of a company with
  the vehicle owner's name an email gives (case, spacing and accents aside; none when two
  members have it), so the owner's email is not asked for.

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
