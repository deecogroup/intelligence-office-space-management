# DC-53 · US-12 Cancel a space: decision log

| | |
|---|---|
| Story | US-12 Cancel a space, issue #53 (deecogroup/poc-intelligence-office-space-management) |
| Owner | Ti Le (`quocti2003`) |
| Written | Fri 27 Nov 2026: UI first (decisions 1, 2 and 5), then the backend (3, 4, 6 to 9); Sun 29 Nov 2026: merge with US-09 (decision 10) |
| Reviewers needed | Thuy for decision 3 (a parking fee rule changes) and the new routes; the US-09 owner for decision 7 |
| Branch | `feature/DC-53.cancel-space` (from `origin/develop` at `19ebd4e`) |
| Read | #53 (no comments), #28 and #33 (data models), `frontend/ui-ux-design/ui-guide.md`, the "Change, adjust, cancel review (US-10 to US-12)" board of `ui-ux-template.html`, `modules/parking/` (`end_allocation`, `_process_ended`) |

## State of develop when this was written (27 Nov 2026, `19ebd4e`)

- `POST /parking/allocations/{id}/end` takes `end_date` and `end_reason` (`cancelled`,
  `ended_by_staff`, `swapped`), checks the date against the start and the vehicle history,
  and writes the audit row. When the end date has passed, the "allocation ended" handling
  runs at once and locks the card; otherwise the daily job is meant to run it.
- The response (`ParkedVehicle`) has `last_month`: `half` or `full`, calculated by the
  backend with the billing rule.
- The route takes no reason, makes no confirmation draft, does not link to the request and
  does not offer the freed space to the queue (US-09).
- The review screen's Cancel space tab only shows the allocations and the AI's end date; its
  button is disabled ("comes with US-12").

## Decisions

### 1. UI first for every remaining story, then the backend

Same decision as DC-61 decision 1 (Ti, 27 Nov 2026): a UI commit on this branch first, the
backend commit later, one PR; nothing is pushed until Ti says so.

### 2. The cancel is made from the review screen with the existing end route

- Context: the end route already does the real change (end date, history check, card lock
  for a past date, audit).
- Options: (A) keep the button disabled until the backend phase; (B) call the existing route
  with `end_reason: "cancelled"` now.
- Decision: B. Staff can cancel from the request today; the backend phase adds what the
  route lacks (open points).

Superseded for the backend commit by decision 4: the panel now calls the cancel route.

### 3. A last day on the 15th is billed as half a month (parking changed to match billing)

- Context: parking's `last_month_basis` billed an end on the 15th as a full month ("BeBee
  rule, 23 Nov 2026: the 15th counts as after"). Billing's `fee_basis` bills it as half
  ("confirmed with BeBee 26 Nov 2026"), and story #53 says the template's own example ends
  on the 15th and is charged half a month. The review screen (parking) and the notice
  (billing) could therefore disagree on the same allocation.
- Options: (A) half a month, change parking; (B) full month, change billing and the story;
  (C) leave both and ask BeBee.
- Decision: A (Ti, 27 Nov 2026), the newer confirmation and the story. `last_month_basis`
  now returns half for days 1 to 15; the two parking tests that fixed the old rule are
  updated. The start rule does not change (a start on the 15th is half a month).

### 4. A cancel route of its own, with a preview

- Context: the end route takes no reason and checks no company; the story needs both, plus
  the effect before approval and a confirmation.
- Decision: `GET /parking/allocations/{id}/cancel?end_date&company_id` (preview: final month
  basis, card lock day, whether a reason is needed; nothing saved) and `POST .../cancel`
  `{end_date, company_id, reason}`. The post ends the allocation with `end_reason='cancelled'`
  through the same steps as the end route (`_end_on`, shared), writes an audit row `cancel`
  with the reason, and returns the confirmation drafts. The plain end route is unchanged.
- An allocation of another company than the request's is refused with a message for staff
  ("belongs to another company"): that message is the staff alert of the story.
- A past last day without a reason is refused; with one, the card is locked at once.

### 5. No date in the email: the existing question

- Context: "if the date is missing, it drafts a question".
- Decision: nothing new. US-06 already lists `end_date` as required for `cancel_space`
  (`channels/analysis.py`), so such a request goes to "needs info" with a question draft.
  The panel says the date is missing and keeps the approve button disabled.

### 6. The confirmation is built in code, the customer's language first

- Decision: `cancel_draft` builds it in English and Vietnamese from the saved allocation:
  space, plate, last day, the card lock day, the final month basis and "return the card to
  the management desk". The language order follows the member, then the company, as in
  US-10. Staff check it and send it from the reply on the request.

### 7. The daily job locks the card and returns the freed spaces; US-09 makes the offer

- Context: "the freed space goes to the waitlist (US-09)", but offers (holds) are not built
  and belong to US-09.
- Options: (A) return the freed spaces for US-09 to use; (B) build a simple offer here.
- Decision: A (Ti, 27 Nov 2026). `process_due_endings` runs the "allocation ended" handling
  (the card is locked) once for every allocation whose last day is over and returns the
  freed spaces; `parking/jobs.py` has a `TODO(US-09)` where the offer starts.
- The card works through the last day: on the last day nothing happens, the next day the
  job locks it ("locked at the end date, not at approval").

Superseded by decision 10: US-09's daily pass does this and makes the offer.

### 8. The job runs hourly on a worker thread, over the tenants with a mailbox

- Context: there is no job queue yet (#21) and no tenant list (#20). The stale reminders use
  the active channel accounts as the tenant list.
- Decision: the same. `worker.py` (the entry point, not a module) passes the tenants of the
  active mailboxes to `parking.jobs.run_worker`, so parking does not import channels. Hourly,
  so a card is locked within an hour after midnight; one failing tenant does not stop the
  others. `SKIP LOCKED` keeps two workers from handling the same allocation.

Superseded by decision 10: the worker runs US-09's daily pass instead.

### 10. US-09's daily pass replaces US-12's own job (merge of develop, 29 Nov 2026)

- Context: US-09 (#68, Vy) added `parking/daily.py`. Its `process_ended_allocations` runs
  the same "allocation ended" handling once for every allocation whose last day is over
  (the card is locked) and also offers the space to the queue (`offer_space_to_queue`); the
  pass also expires holds. Its docstring calls this "the US-12 contract". `worker.py`
  starts it hourly over the tenants with a mailbox, as decision 8 did.
- Options: (A) keep both jobs; (B) keep US-12's job and call the offer from it; (C) drop
  US-12's job and use US-09's pass.
- Decision: C. Two jobs would handle each ended allocation twice and race on the same rows;
  US-09's pass already makes the offer, which US-12's job left as a `TODO(US-09)`. Removed:
  `parking/jobs.py`, `service.process_due_endings`, the `FreedSpace` schema and the
  `ended-allocations` worker thread (`worker.py` is now develop's). The two job tests now
  run `process_ended_allocations` and `daily.run_once` and check the same behaviour: nothing
  on the last day, the card locked the day after, once only, and one failing tenant does
  not stop the others.
- What changes: US-09's query takes plain `FOR UPDATE` row locks instead of
  `SKIP LOCKED`. A second worker waits instead of skipping, and PostgreSQL re-checks
  `ended_processed_at` after the wait, so an allocation is still handled once.

### 9. New staff messages are in English

- Context: older parking messages are in Vietnamese; the staff app and the project files
  are in English.
- Decision: the new cancel messages are in English, as in US-14. The shared checks moved to
  `_end_on` keep their old Vietnamese text, so the plain end route answers as before.

## Still open

1. The freed-space offer: done by US-09's daily pass (decision 10).
2. Notice period and whether billing stops at month end: answered by Ti (28 Nov 2026),
   question 2 below: no notice period, and the final month follows the 15th rule.
3. The request's status after the cancel follows the reply (US-17): staff send the
   confirmation and close the request as for other types.

## Questions to ask

Ti answered question 2 on Sat 28 Nov 2026. It was meant for BeBee; ask BeBee to confirm it
in the PR review or the next meeting. Questions 1, 3 and 4 are still open: Ti does not know
yet whether Thuy and Di agree. Question 3 is answered by US-09's code.

| # | Ask | Question | Answer, or what the code does until answered |
|---|---|---|---|
| 1 | Thuy (parking) | Do you agree with changing `last_month_basis` (a last day on the 15th is half a month, as in billing) and with the two new cancel routes? | Still open. Changed as in decision 3. |
| 2 | BeBee | Is there a notice period for a cancel, and does billing stop on the last day or at the end of the month? | Answered (Ti, 28 Nov 2026): no notice period; the final month is half when the last day is on or before the 15th, full after it. The code already does this. |
| 3 | Vy (US-09) | Is the freed-space list from `process_due_endings` enough to start the offer, or do you need more fields? | Answered by US-09's code (PR #68): its daily pass makes the offer itself, so US-12's list is removed (decision 10). |
| 4 | Di (platform) | Until #20's tenant list, is it fine that the daily job runs over the tenants that have an active mailbox? | Still open. US-09's daily pass does the same (decision 10). |
