# DC-52 · US-11 Adjust a space: decision log

| | |
|---|---|
| Story | US-11 Adjust a space, issue #52 (deecogroup/poc-intelligence-office-space-management) |
| Owner | Ti Le (`quocti2003`) |
| Written | Fri 27 Nov 2026, while completing the story after PR #45 |
| Branch | `feature/DC-52.adjust-space-complete`, from `origin/develop` at `19ebd4e` |
| Read | #52 (no comments), PR #45, `frontend/ui-ux-design/ui-guide.md` ("Change, adjust, cancel") |
| Reviewers needed | BeBee for decision 2 (the card); Vy for decision 5 (US-09 offers) |

## What the story asks

As a customer, switch my space type (for example car to scooter) so it matches what I now
drive. Acceptance criteria: code checks for a free space of the new type; if one is free,
staff approve the swap on an effective date; if none is free, the customer keeps the current
space, joins the waitlist for the new type and is told so. Test scenarios: a car-to-scooter
swap ends the car allocation and starts the scooter one on the same date; with no scooter
space the customer keeps the car space and is #N in the scooter queue; after the swap the car
space goes to the car queue; a withdrawn request leaves the queue and the car space is
unchanged.

## State of develop when this was written (27 Nov 2026, `19ebd4e`)

PR #45 had merged a backend for the swap: `swap_allocation`, `join_swap_waitlist`, their
routes, bilingual drafts and 8 tests. Checked against the story:

- **The new allocation kept the old vehicle**: a car was put on a scooter space, and a test
  asserted it ("Same vehicle moves over"). This breaks the story ("matches what I now drive")
  and #28's rule that the vehicle type matches the zone.
- With a past effective date and `keep`, the old allocation's end locked the card before it
  moved, so the new allocation had no card.
- `keep` changed the card's allocation without a card event or audit entry (US-22, US-10 do
  both).
- No company lease limit check (BeBee, 24 Nov: the limit blocks), unlike US-07 approvals.
- An effective date equal to the start date gave the vehicle two allocations on one day.
- An approved swap left the holder's swap waitlist entry open.
- No route to withdraw from the queue (scenario 4); no preview; no UI: the "Adjust space"
  tab of the Review change screen had a disabled "Approve new space" button.

## Decisions (Ti agreed to the recommendations on 27 Nov 2026)

### 1. The new space takes the holder's vehicle of the new type

- **Decision.** `SwapRequest.new_vehicle_id` is required: an active vehicle of the same
  member, of the new type, not on another space from the effective date. The review panel
  lists the holder's vehicles of that type and can add one to Directory (US-10's form).
  A swap waitlist entry records that vehicle and its plate when known, otherwise none.
- **Why.** The story's purpose, and #28's type rule; a member's vehicles are theirs (#23).

### 2. The card: replace by default, keep allowed

- **Context.** "A new card is needed if the card type differs by zone; open question."
- **Decision.** `card_action` defaults to `replace` (old card locked with its old plate, a
  card from stock for the new space); `keep` moves the same card to the new allocation and
  vehicle, with a `move_allocation` card event and audit. An empty stock refuses `replace`
  before anything changes. Card handling runs before the old allocation's end is processed,
  so a past date no longer loses the card.
- **Confirm.** `CONFIRM(#52, BeBee)` in `parking/schemas.py`.

### 3. Effective dates: future allowed, short notice and past need a confirmation

- **Decision.** The old allocation ends the day before the effective date, and the new one
  starts on it. A future date needs nothing more (both allocations carry their dates). A date
  before tomorrow needs `confirm_short_notice` (a card is registered a day ahead, as US-07);
  a past date needs `confirm_past_date`. The old space keeps at least one day: the effective
  date must be after its start (a wrong type from day one is voided and approved again).
- **Why.** Unlike a vehicle change (US-10), a swap needs no daily job: two dated allocations
  are exactly the billing input (the rate changes on that date).

### 4. The company's lease limit applies to the new type

> Removed on 28 Dec 2026 (DC-100): companies have no space limit any more.

- **Decision.** The same `_check_space_limit` as US-07, for the new type from the effective
  date. The old allocation ends before the new one starts, so it never counts with it. The
  preview shows the reason in advance.

### 5. The freed space goes to its queue with US-09

- **Context.** Scenario 3: after the swap, the car space goes to the car queue. Offers and
  holds (US-09) are not on develop.
- **Decision.** Not built here. The old allocation ends with `end_reason = 'swapped'` on the
  day before the effective date; US-09's "allocation ended" handling offers the space from
  the next day. A test checks the space is free for cars from the effective date.
- **Update, 28 Nov 2026 (merge of develop after US-09, PR #68).** US-09's
  `_process_ended` now calls `offer_space_to_queue`, so the old space is offered to its
  queue when the old allocation's end is processed: at once when the last day has passed,
  otherwise by the daily pass. A swap onto a space held for the waitlist is allowed only
  for the swap entry it is held for; the hold becomes the new allocation
  (`_convert_hold`), and that entry leaves the queue as `allocated`. In the merge, the
  swap keeps US-11's order (card first, then the end handling, so a kept card is not
  locked) and US-09's single "leave the queue" step for the new type.
  US-09's test `test_the_swap_entry_takes_its_held_space_and_frees_the_old_one` now sends
  the holder's scooter (`new_vehicle_id`) and `confirm_short_notice` for a swap from
  today, as US-11 requires (decisions 1 and 3).

### 6. Withdraw from the queue

- **Decision.** `POST /parking/waitlist/{entry_id}/withdraw` with a reason, reusing US-08's
  `leave_waitlist` (`withdrawn`); the others move up, the held space is untouched. An approved
  swap closes the holder's swap entry as `allocated`.

### 7. UI in the existing Review change screen

- **Decision.** The "Adjust space" tab gets a panel (`features/parking/space-swap.tsx`):
  allocation, new type, effective date, the preview (free spaces, lease limit, open queue
  entry), the vehicle of the new type, the space, the card choice, then Approve new space, or
  Join the queue when none is free, or Withdraw; the drafts are shown to copy into the reply.
  `GET /parking/allocations/{id}/swap` previews without saving.
- **Also.** Two outdated hints were corrected: the Change vehicle tab no longer says it
  "comes with US-10" (approve in the Vehicle change panel), and a fee dispute no longer says
  the fee check "comes with US-13 to US-15".

## Not in this change

- Offering the freed space to its queue (US-09).
- Reading the new type from an Adjust space email automatically: the AI reads `vehicle_type`
  and the panel preselects it; staff can change it.

## Questions to ask

Ti answered question 1 on Sat 28 Nov 2026. It was meant for BeBee; ask BeBee to confirm it
in the PR review or the next meeting. Question 2 is still open.

| # | Ask | Question | Answer, or what the code does until answered |
|---|---|---|---|
| 1 | BeBee | When a space changes type (car to scooter or back), can the customer keep their card, or is a new card always needed? | Answered (Ti, 28 Nov 2026): a new card by default, and staff may choose to keep it (`card_action`). The code already does this. |
| 2 | Vy (US-09) | The freed space of a swap goes to its queue: which function should the swap call to start the offer? | Answered by US-09's code (PR #68): none. The end handling (`_process_ended`) offers the space; see decision 5. |
