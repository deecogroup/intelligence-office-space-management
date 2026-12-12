# DC-51 · US-10 Change vehicle: decision log

| | |
|---|---|
| Story | US-10 Change vehicle, issue #51 (deecogroup/poc-intelligence-office-space-management) |
| Owner | Ti Le (`quocti2003`) |
| Written | Wed 25 Nov 2026, while building the backend (due Thu 26 Nov) |
| Branch | `feature/DC-51.change-vehicle`, from `origin/develop` at `318e09f` |
| Specs read | #51 (US-10), #28 Parking data model (owner Thuy), #23 Directory data model (owner Vy) |
| Reviewers needed | Thuy for decisions 1 and 3 (her module and migration 0004), the team for 2 |

## Summary

Four decisions Ti took on 25 Nov 2026:

1. **Card on `replace`:** the database rule changes from "one active or locked card per
   allocation" to "one active card per allocation", so the old card is locked and keeps the
   old plate as the specs say. Why: the old rule blocked exactly what #28 and #51 ask for;
   this is the only option that keeps both specs. Thuy to review.
2. **Future effective dates:** not supported in version 1. A change is recorded today or
   for a past date (a past date needs staff confirmation). Why: quick and less error-prone;
   a daily job can come later if BeBee needs it. **Replaced on 12 Dec 2026 (#84):** a future
   date is booked and the daily pass applies it on that date (see decision 2).
3. **`move_card_to_vehicle` and `lock_card`:** Ti writes them in this PR and Thuy reviews.
   Why: #28 suggested Thuy builds them with US-07, but on 25 Nov no branch had them, and
   waiting would block US-10.
4. **Follow Thuy's code:** reuse the existing functions, put the US-10 code in `service.py`
   and `schemas.py` as the module's convention says, and change Thuy's code only where
   US-10 needs it (listed in decision 4 below). Why: US-10 depends on her module; fewer
   changes mean fewer conflicts and a quicker review.

Decisions 5 to 17 below were proposed by Claude while coding, within the specs. Each one
gives its reason for the team to review.

## State of develop when this was written (25 Nov 2026, `318e09f`)

- Merged: zones, spaces, allocations, cards and card events (#28, migrations 0004, 0007),
  card replacement (US-23, 0009), `create_allocation`, `end_allocation`, `void_allocation`,
  `take_card_from_stock`, card status changes (US-22). Directory (#23) with
  `find_vehicle_by_plate`, `check_plate_format`, `create_vehicle`, `check_permission`.
  Channels labels `change_vehicle` and extracts plate, brand and model and start date
  (US-03, US-06 asks for missing ones).
- US-07 approval (`feature/DC-48.approve-allocation`, Thuy) is merged (PR #8):
  `create_allocation` and `take_card_from_stock` come from it and are reused as they are.
- Not there: the `allocation_vehicles` table, `change_vehicle`, `move_card_to_vehicle`,
  `lock_card`. Checked every remote branch: none has the two card functions.
- Open branches on 25 Nov: none touches Parking, Channels or the migrations, and `0017` is
  free, so the branch merges into develop without conflicts today.
- No monthly notice calculation yet (US-20, billing has only `calculate_line`), so the
  "bills one full month" scenario is checked on the allocation (one allocation, first
  month `full`), not on a notice.

## Decisions taken by Ti

### 1. A replaced card stays locked next to the new one: one *active* card per allocation

- **Context.** #51 and #28 (decision 6) say: with `card_action='replace'` the old card is
  locked and keeps the old plate, and a new card from stock is issued, on the same
  allocation. Migration 0004 (Thuy) has the unique index
  `uq_parking_cards_allocation_id_current`: at most one card with status `active` **or
  `locked`** per allocation. The two cannot both hold: the database refuses the second card.
- **Options.** A: change the index to "one `active` card per allocation"; the old card is
  locked as written. B: the old card becomes `retired` (no index change, but differs from
  the spec and a retired card can never go back to stock). C: the old card goes back to
  stock (it no longer shows the old plate).
- **Decision: A.** Migration 0017 replaces the index with `uq_parking_cards_allocation_id_active`
  (`status = 'active'`). "One active card per vehicle" is unchanged.
- **Why.** It is the only option that does what both specs say. To keep the rule "an active
  card always has its allocation's current vehicle", code now refuses to unlock a card whose
  vehicle is no longer the allocation's (`change_card_status`), the space list joins only
  the current vehicle's card, and the US-23 replacement ignores the old locked card.
- **Confirm.** Thuy (owner of Parking and 0004). The downgrade of 0017 fails while such a
  pair exists; retire the old card first.

### 2. No future-dated vehicle changes in version 1

- **Context.** #51: "A future effective date is applied by a daily job on that date; to
  confirm with the team whether version 1 needs it or staff only record changes on the
  day." #28 open points: "Ti to confirm whether future-dated vehicle changes are needed in
  version 1."
- **Options.** A: only today or a past date; staff record the change on the day. B: store a
  scheduled change and apply it with a daily job.
- **Decision: A.** A date after today is refused with "record it on that day". A past date
  is allowed after staff confirm the warning (#51 scenario 9).
- **Why.** Simpler and less error-prone for the pilot: no schedule table, no job, no
  cancel flow. Changing the card early would lock out the old vehicle before the day.
- **Confirm.** The team and BeBee: if staff forget too often, build B later. Marked
  `CONFIRM(#51, team)` in `parking/service.py`.
- **Update, 12 Dec 2026 (#84): B.** Vy decided on the daily job after staging request #53:
  the customer gave 01/01/2027 and staff could not approve until that day, with nothing to
  remind them. A future date is booked when staff approve: the vehicle history gets its rows
  (no schedule table), and Parking's daily pass applies the vehicle and the card on the date.
  `replace` takes the lowest card in stock on that day, and keeps the card if none is left.
  One booked change per space; staff can cancel it before the date.

### 3. Ti writes `move_card_to_vehicle` and `lock_card` here

- **Context.** #28 open points: "Thuy and Ti to agree who writes the card handling in
  `change_vehicle`: suggest Thuy provides `move_card_to_vehicle` and `lock_card` with US-07,
  and Ti calls them." On 25 Nov neither existed on any branch.
- **Decision.** Both are public in `parking/service.py`, flush-only (the caller commits),
  each writing a card event and an audit entry. Thuy reviews.
- **Why.** Waiting would block US-10 on US-07.

### 4. Follow Thuy's Parking code and conventions; change it only where US-10 needs it

- **Context.** US-10 depends on Parking (#28, Thuy). Ti asked to reuse what exists and to
  keep the diff on Thuy's code as small as possible, accepting a merge conflict only where
  the story cannot avoid it.
- **Decision.** US-10 code goes in `parking/service.py` and `parking/schemas.py`, as the
  module's convention says (other modules call `parking.service`), with the function names
  #28 gives. Existing functions are reused as they are (`create_allocation`,
  `take_card_from_stock`, `list_vehicles`, card events, audit; Directory's lookups and
  `check_permission`). Thuy's existing code is changed only for:
  - the card index (decision 1), and what it implies: unlock refused for an earlier
    vehicle's card, the US-23 replacement and `list_vehicles` ignore that locked card;
  - the vehicle history kept in step in `create_allocation`, date corrections,
    `end_allocation` and `void_allocation` (#28: "first row written at creation");
  - the card search by an earlier plate (#51 scenario 3);
  - the seed's S1-03 history, which Thuy's seed docstring left "with US-10".
  Nothing else in her functions changes; `list_vehicles` keeps its signature (Channels
  filters its rows by member).
- **Why.** Fewer and smaller conflicts with Thuy's next changes, and a review that only
  needs to look at the lines US-10 needs.

## Implementation decisions (Claude, within the spec; for review)

5. **`voided_at` on the history table.** Not in #28's field list. Without it, a voided
   allocation's history would keep the plate "busy" in the exclusion constraint forever.
   Same pattern as `allocations.voided_at`.
6. **Backfill in migration 0017.** Every existing allocation gets its first history row
   (#28: "first row written at creation"), so the history and the "plate on two spaces"
   rule are complete from day one. The migration lifts the forced row-level security of
   `parking_allocations` for that one read and forces it again (checked by a test).
7. **The history always matches the allocation's dates.** `create_allocation` writes the
   first row; date corrections and `end_allocation` move the first and last row; voiding
   voids every row. A correction that would cut a vehicle change out (start after it, end
   before it) is refused with the change date.
8. **The effective date must be after the current vehicle's first day.** The old vehicle
   keeps at least one day. A wrong vehicle from day one is a wrong approval: void it and
   approve again (#28 decision 5). Consequence: an allocation that has not started yet
   cannot change vehicle before its start (with decision 2, the date can't be in the future).
9. **A new vehicle with an unverified plate needs `confirm_unverified_plate`** at approval,
   in addition to Directory's `plate_confirmed` at creation (#51 scenario 7: "staff must
   confirm").
10. **The vehicle must be free over the whole allocation, not only from the effective date.**
   The allocation's own exclusion constraint (0004) covers its full date range for the
   current vehicle, so a new vehicle that held another space earlier in the same period is
   refused, with the other space's number.
11. **The proposal is computed on request, never stored.** `GET /requests/{id}/vehicle-change`
    builds it from the request's checked details, Directory and Parking each time. Nothing
    to keep in sync and no new table; the AI never writes (CLAUDE.md hard rule).
12. **Whose space.** The new vehicle's owner, when the sender may ask for that vehicle (own
    vehicle, or an administrator for the company: #23 permissions); otherwise the sender.
    So "my space, a colleague's plate" is refused as a transfer, with the reason.
13. **The request status is not changed on approval.** It moves when the reply is sent
    (US-17), as for the other types.
14. **The confirmation email is a draft built in code** (EN and VI, the customer's language
    first, like US-23): plates, dates and card codes come from the saved change. Sending is
    US-17.
15. **Card search by an earlier plate.** #28: "search by plate matches the card's vehicle and
    the earlier vehicles of its allocation". A kept card is found by the old and the new
    plate; a card locked by a replace is found by the old plate only. `CardRead` now has
    `earlier_plates`.
16. **Submitting the same change twice returns the first result** (`already_saved: true`),
    like US-23, so a double click makes one change and takes one card.
17. **Seed.** S1-03 already modelled "changed vehicle and kept its card". Its allocation now
    starts 1 Oct 2026 with the old scooter until 31 Oct and the new one from 1 Nov, and card
    0007 has a `move_vehicle` event, so the history is real.

## Frontend (25 Nov 2026, Ti)

- **Context.** The staff app on develop has no Admin menu: the admin portal is the
  **Parking** menu (Parking registration, Parking cards). Each action on a registration is a
  modal opened from the row's "Actions" dropdown (`allocation-modals.tsx`, Thuy), card
  replacement is a modal with preview, reasons and a bilingual draft (`card-replacement.tsx`,
  Thuy), and the request detail has one card per request type ("Free space" for New space).
  `ui-guide.md` describes a "Change, adjust, cancel" screen with three tabs; its mockup is
  not in the repo's `ui-ux-template.html`.
- **Decision: follow the existing code pattern, no new page or menu.**
  - A **Change vehicle** modal (`features/parking/vehicle-change.tsx`), opened from
    **Parking registration → Actions → Change vehicle** (admin portal) and from a **Vehicle
    change** card on Change vehicle requests (**Review and approve**, prefilled with the
    proposal and the request id). This covers #51 AC 1 (approve the proposal, or make the
    same change in the admin portal).
  - **1A:** when the new plate is not in Directory, the modal adds it (Directory's
    `POST /directory/vehicles`, same owner, the space's vehicle type, prefilled from the
    email; an unusual plate asks staff to confirm).
  - **2A:** the bilingual draft reuses Thuy's `DraftTabs`, now exported (one word changed).
  - Warnings (past date, unverified plate) are confirmed in a dialog, as
    `CreateAllocationModal` does for a short-notice start. Reasons for refusal come from the
    API's preview, never computed on screen.
- **Changes to existing frontend files:** one menu item and the modal on the Parking
  registration page, the card in the request drawer, `export` on `DraftTabs`, and the
  `move_vehicle` label in `CARD_ACTIONS`. No new CSS: existing classes and inline styles.
- **Not done:** the three-tab screen (Adjust space and Cancel space belong to US-11 and
  US-12); `ui-guide.md` is not updated yet.

## Still open (not decided here)

- BeBee: keep or replace the card on a vehicle change. Both work through `card_action`, default `keep`.
- ~~Team: whether version 1 needs future-dated changes (decision 2).~~ Decided on 12 Dec 2026:
  yes, with the daily pass (#84).
- US-20: when the notice calculation lands, add a test on the notice itself for scenario 2.
