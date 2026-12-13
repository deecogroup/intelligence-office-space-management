# Module: parking

Owner: Thuy. Zones, spaces, allocations and cards (#28), card replacement (#65, US-23),
waitlist for a new space (#49, US-08, Vy).
Change vehicle (#51, US-10, Ti): decisions in `docs/decisions/DC-51-us-10-change-vehicle.md`.
Cancel a space (#53, US-12, Ti): decisions in `docs/decisions/DC-53-us-12-cancel-space.md`.

## Owns

- Tables: `parking_zones`, `parking_spaces`, `parking_allocations`, `parking_cards`,
  `parking_card_events`, `parking_card_replacements` (migration 0009),
  `parking_allocation_vehicles` (0017, the vehicle history of an allocation;
  `source_request_id` and `card_action` in 0043),
  `parking_waitlist_entries` (0021 with US-11; US-08 adds the plate and the one-entry
  indexes in 0023), `parking_space_holds` and `parking_settings` (0027, US-09).
  0044 (DC-98): `parking_zones.next_space_number`, `parking_spaces.legacy_number`; drops
  `parking_zones.capacity_only` (0033).
- Zones, spaces and usage (US-21 #62, Vy; Admin > Parking spaces and Parking usage):
  `list_zones` counts each zone's spaces on a day (held, free by the `check_availability`
  rule, booked from a later day, disabled); `list_spaces` / `get_space` give today's holder
  with plate and card (from `list_vehicles`); a space booked from a later day gives that
  registration as `booked`, since its card is issued on approval. `list_spaces` and `list_cards` take
  `company_id` (Ops Hub's company picker): spaces that company holds on the day, cards its
  vehicles hold. `add_zone` (DC-70, `POST /parking/zones`)
  adds an active zone for one vehicle type with its number of places (1 to
  `MAX_ZONE_PLACES`), its spaces `<zone>-001`... made at once and each offered to the
  queue; the name follows `ZONE_PREFIX` and is saved in capitals (DC-98, below), and a
  name the tenant already has is refused (case-insensitive). `update_zone` (`PATCH`)
  renames a zone any time but changes its vehicle type only while it has no spaces;
  `delete_zone` (`DELETE`, 204) deletes a zone while every space is free (no registration
  runs or starts later, no waitlist hold). Without history (no registration ever, voided
  included, nor hold) the zone and spaces go; with history the spaces are blocked and the zone
  turns `inactive`, renamed "<name> (deleted dd/mm/yyyy)": hidden from `list_zones`,
  `list_spaces` and every zone lookup, kept for registrations and billing. Both
  lock the zone row. `get_usage_by_day` reads one day (the spec's `from, to, zone_id` is not
  needed by the page); its plates are each registration's current vehicle.
- Zones only, numbers by code (DC-98, decisions in `docs/decisions/DC-98-zone-only-spaces.md`;
  migration 0044): staff manage zones and their number of places, never single spaces. The
  zone name is the number prefix (`ZONE_PREFIX`, `zone_prefix_problem` in `schemas.py`:
  letters without accents, digits and single `-`, at least one letter, at most 12
  characters, saved in capitals). A space number is `space_number(zone, n)` = `B1-001`
  (3 digits, more past 999); `parking_zones.next_space_number` is the zone's counter, read
  and raised only by `_set_capacity` under the zone row lock, so a number is never given
  twice. `add_zone` (`ZoneCreate.capacity` required, 1 to 500) makes the places;
  `update_zone` renames a zone and its spaces in one transaction (`_renumber_spaces`, one
  zone audit entry with `spaces_renumbered`), changes the type only while the zone has no
  spaces, and sets `capacity` (0 to 500) through `_set_capacity`: growing puts back the
  zone's disabled spaces first (lowest number first, any reason: a capacity cut, or a staff
  block from before DC-98), then adds numbers from the counter, each offered to the queue
  unless `offer=False` (the import); shrinking removes free spaces from the highest number
  (deleted without history, else blocked with `CAPACITY_REASON`) and is refused when too
  few are free. `ZoneRead.places` is the active space count. Spaces are read only: no route
  adds, blocks, unblocks or deletes one; `_disable`, `_enable`, `_delete_space` and
  `_in_use_reason` serve `_set_capacity` and `delete_zone`. `parking_spaces.legacy_number`
  keeps the number from before 0044, which `list_spaces` search also matches.
- Picking a space (DC-98): `first_free_space` (public) is the one rule: the first free space
  by `check_availability` order, within `zone_id`, leaving out `exclude`, the space held for
  `for_entry_id` or `for_request_id` first; it returns a `SpaceCandidate` or raises
  `ConflictError`. `free_space_counts` (`GET /parking/zones/free`) gives each zone of a type
  with its free count from a day, for the zone pickers. `create_allocation` takes
  `zone_id` (or nothing); `space_id` stays for callers that fixed the space already
  (Channels' approval, whose reply names it, and the import). `update_allocation` moves a
  registration only by `zone_id` (its own zone: no move). `swap_allocation` takes the space
  held for the holder's swap entry (in the zone picked, if any), else `first_free_space`;
  `SwapPreview.zones` feeds its picker.
- Correct a registration (DC-70, Admin > Registration "Edit"; staff also add one by hand
  with `POST /parking/allocations`): `update_allocation` (`PATCH`) takes `vehicle_id`,
  `zone_id` and `card_code` besides the dates. Owner and company always follow the vehicle
  (from Directory), and the new company's lease limit is checked. The vehicle is corrected
  only while the allocation has one history row (after a US-10 change use Change vehicle);
  its cards move with it. A zone move stays within the vehicle type and takes the zone's
  first free space. `_correct_card` returns a wrongly typed active card
  to stock (`return_to_stock`, no fee, unlike `replace_card`) and issues the new code; an
  empty code only takes the card back. All in one transaction.
- Change vehicle (US-10): `change_vehicle` swaps the vehicle inside the same allocation from
  the effective date (never ends it and starts another), closes the current history row the
  day before and opens one for the new vehicle; the card is kept (`move_card_to_vehicle`) or
  replaced (`lock_card`, then a card from stock) in the same transaction. The history always
  spans the allocation's dates (create, date fixes, end and void keep it in step). Since 0017
  an allocation may hold one active card plus locked ones of earlier vehicles: an active card
  always carries the allocation's current vehicle. A future effective date is booked (#84,
  #51's daily-job rule, decision on 12 Dec 2026): the history rows are written at approval,
  so the new vehicle is reserved and billing reads the new plate from that date, but
  `allocations.vehicle_id` and the card stay until the daily pass
  (`apply_booked_vehicle_changes`) applies it on the date. A booked change is the last
  history row whose vehicle is not the allocation's (`_booked_period`); one at a time, and
  staff cancel it with `cancel_booked_vehicle_change` (the row is voided). `replace` takes
  the lowest card in stock on the date, or keeps the card when none is left (logged).
  `preview_vehicle_change` gives `blocked_code` with `blocked_reason` (#95), so Channels
  tells the customer why without reading staff's text.
  The new history row keeps `source_request_id` (the request staff approved it from, NULL
  from the admin portal) and `card_action` (0043, DC-88); `list_request_vehicle_changes`
  (read only) gives Channels the changes of one request, voided allocations left out.
  `preview_vehicle_change` also returns the confirmation drafts (`drafts`, holder's language
  first) once the new vehicle is known and nothing blocks the change, naming the card that
  would be kept, or the one locked and the replacement (`new_card_id`, else the first card in
  stock), so Channels can show what approving will send (#94).
- Space type swap (US-11): `swap_allocation` ends the allocation the day before the effective
  date (`end_reason = 'swapped'`) and starts a new one on a space of the new type for the
  holder's vehicle of that type; card replaced by default or kept (moved, with an event);
  company lease limit checked without the allocation being left (it ends the day before, so
  a move within the same type, car to another car space, does not count it twice; DC-85);
  the holder's swap waitlist entry closes as `allocated`. `SwapPreview.limit_reason` is in
  English, `limit_reason_vi` in Vietnamese.
  `preview_swap` (free spaces, limit, card, open entry), `join_swap_waitlist`,
  `withdraw_waitlist_entry`. Decisions: `docs/decisions/DC-52-us-11-adjust-space.md`.
- Add cards by range (DC-70, Admin > Parking cards "A range"): `add_card_range`
  (`POST /parking/cards/range`, `first` and `last`) expands the run with `card_range_codes`
  (same prefix, ending in a number, the first code's width kept, at most 1000) and hands it
  to `add_cards`, so codes already in use are skipped and reported the same way.
- A card replacement row is also the card fee line: billing (US-20) reads it through
  `service.list_card_fee_lines`, never from the table. One row per old card, so a double submit
  never makes a second fee.
- Cancel a space (US-12): `preview_cancel` and `cancel_allocation` (company check, a reason
  for a past last day, `end_reason='cancelled'`, bilingual `cancel_draft`) share `_end_on`
  with `end_allocation`. The cancel, swap and vehicle change confirmations open with the
  generic greeting (`GENERIC_GREETING`, "Dear Customer," / "Kính gửi Quý khách,"), which
  Channels makes the request sender's name when it sends; the vehicle's owner, who may be
  someone else, is named in the text ("owner: ..." / "chủ xe: ..."). The final month is half when the last day is on or before the 15th
  (same as billing). The day after the last day, the daily pass (`daily.py`,
  `process_ended_allocations`, US-09) locks the card and offers the space to the queue.
- Files: `models.py`, `schemas.py`, `service.py`, `router.py`, `seed.py`, `daily.py`,
  `sheets.py`.
- Data import (#79, Vy; by zone since DC-98): `sheets.py` checks and loads the Parking
  spaces sheet for `imports`. No space number: Places is the zone's total (once per zone;
  without it a new zone gets one place per row, a saved zone keeps its places). A new zone
  is added with `service._add_zone` (name in capitals, prefix rule checked with the rows); a
  saved one is locked `FOR UPDATE`. Each holder plate gets a registration on the zone's
  next free place (`first_free_space`, leaving out the places earlier rows took; when none
  is free the zone grows by one through `_set_capacity(offer=False)`) through
  `create_allocation(commit=False, card_issued_on=...)` with the usual vehicle and lease
  checks (the start may be in the past; the card's warranty counts from the day the building
  gave it). Then the zone gets its Places (`_set_capacity(offer=False)`; a smaller one is
  refused when too few places are free, an error on the Places row). Matched = same vehicle,
  zone and start date. Each step is one savepoint; `offer_new_spaces` offers the places added
  and still free to the queue after the zone's commit. A file's old Space number column is
  ignored with one sheet warning (`RetiredColumn`). `_flush` keeps a clash inside a
  savepoint to that savepoint (the session stays usable); outside one it rolls back and
  re-raises as before.
- Lease limit: `_check_space_limit` refuses an allocation past the company's limit;
  `company_space_use` (read only, `SpaceUse`) gives the same count for Channels' free-space
  check, draft and approval screen. Both use `_space_use`, so they cannot disagree.
  `company_spaces_held` (#73, `GET /parking/companies/{id}/spaces-held`) gives the same
  count (`_most_held`) for both types whether or not a limit is set, for the company
  form's warning when a new limit is below it.
- Approval (US-07) starts from a service request (channels `approval.py`), not from Admin.
  `create_allocation` takes `card_code` (the building's code: from stock, or added and
  issued) and `commit=False` for the caller's transaction; `list_request_allocations` lists
  what a request approved. `next_card_codes(count)` (read only) gives the lowest codes in
  stock, one per vehicle when Channels approves several at once (DC-41).
- Waitlist (US-08, US-11): one queue per vehicle type, shared by new-space (`kind = 'new'`)
  and swap (`kind = 'swap'`, `join_swap_waitlist`) entries. The position is derived, never
  stored (`_waitlist_read`): rank among `waiting` and `offered` entries by
  `(queued_at, id)`, so others move up when one leaves. `join_waitlist` (US-08; flushes,
  caller commits) never queues a new-space customer twice: one active `new` entry per
  company + type + normalised plate, per member + type + `request_vehicle` while the plate
  is unknown, and per request + type + `request_vehicle` (partial unique indexes on
  `kind = 'new'` back this; 0032). `request_vehicle` numbers a request's entries of one
  type, so a request for several vehicles has one entry per vehicle (DC-81). The plate column goes
  beyond `parking-data-model.md`, which matched on the Directory vehicle only. It returns
  `joined`, `already_waiting` or `same_request`; a later plate is filled in (unless another
  active entry of the company has it). Leaving the queue when a request drops a vehicle or
  changes type is channels' (`leave_waitlist`). `get_waitlist_entry`,
  `get_waitlist_entries`,
  `get_waitlist_position`, `list_waitlist` (US-21), `leave_waitlist` (`allocated`,
  `withdrawn`, `removed`; a reason for the last two). Staff Waitlist page (US-21 #62):
  `list_waitlist_rows` (`GET /parking/waitlist?vehicle_type=`) adds company and member names
  from Directory and, for a swap entry, the space kept while waiting; `POST
  /parking/waitlist/{id}/remove` is `leave_waitlist(status="removed")` with the staff's
  reason. The page reads the request number from channels itself, since parking never
  imports channels. `join_waitlist(keep_place_from=)` gives a new entry the request's time
  (a vehicle added later or left for later), so it keeps the request's place. Staff reordering (open with BeBee) would change `queued_at` with an
  audit entry.
- Offer a freed space (US-09 #50, Vy): `offer_space_to_queue(space_id, held_from)` holds a
  space for the first `waiting` entry of its type (flushes; the caller commits). The entry
  becomes `offered` and keeps its place. The hold runs to the end of the
  `offer_hold_days`-th day (`parking_settings`, 3 by default, `GET`/`PUT /parking/settings`).
  It is called when an allocation's end is processed (`_process_ended`, from the day after
  the end), an allocation is voided, a zone grows (a place added or put back), and a hold
  is declined,
  expires or is released. An active hold (`offered`/`confirmed`) keeps the space out of
  `check_availability` except for `for_entry_id`. `create_allocation` takes a held space
  only for the entry's own request, and `swap_allocation` only for its swap entry; both
  convert the hold. Taking the space away (a zone shrinking) and stretching an allocation
  onto the held period are refused. `confirm_hold` (staff press "They accepted") stops the expiry. `decline_hold`
  ("Offer to next in line now") and `expire_holds` end the entry as `declined`/`expired`
  and offer the next. An entry leaving another way releases its hold. `on_hold_changed`
  tells listeners (channels emails) after each commit. `daily.run_once`
  (`process_ended_allocations`, `expire_holds`, then `offer_free_spaces`) runs hourly on a
  worker thread (`parking_daily_interval_seconds`) until the job queue (#21); it is the
  US-12 daily job's allocation-ended part too. `offer_free_spaces` (#72) is the safety net
  for spaces that became free without an event (free before US-09, rows changed outside
  this service, a missed trigger): each space free from today goes to the next `waiting`
  customer of its type until the queue or the spaces run out.
- Hold for a request (US-24 #70, Channels' `holds.py`): a `parking_space_holds` row has a
  `waitlist_entry_id` or a `request_id` with its `company_id` (0029).
  `hold_spaces_for_request` (flushes) holds the first free spaces per type until the
  caller's `expires_at`, refused past the lease or without enough free spaces;
  `get_request_holds`, `confirm_request_holds`, `release_request_holds` (each space goes to
  the queue). `check_availability(for_request_id=)` and `create_allocation` treat them as
  US-09 holds (converted on approval); `expire_holds` ends them too. Active request holds
  count in `_space_use` (open-ended from `held_from`) except the request's own
  (`ignore_request_id`).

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
