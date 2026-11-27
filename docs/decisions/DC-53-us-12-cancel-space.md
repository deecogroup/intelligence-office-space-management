# DC-53 · US-12 Cancel a space: decision log

| | |
|---|---|
| Story | US-12 Cancel a space, issue #53 (deecogroup/poc-intelligence-office-space-management) |
| Owner | Ti Le (`quocti2003`) |
| Written | Fri 27 Nov 2026, UI first; the backend part is added to this log when it is built |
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

### 3. The panel shows the effect before approval

- Context: the story asks for "review screen with end date and effect on the next notice".
- Decision: the panel shows when the space is free, the day the card is locked (the day after
  the last day of use) and whether the final month is half or full. Before approval the
  half or full basis is shown from the billing rule (marked `CONFIRM(#53)`); after approval
  the panel shows the backend's own `last_month`. The backend phase adds a preview route so
  the UI no longer applies the rule itself.

### 4. A past last day is blocked in the panel for now

- Context: the story says a past cancel date needs a staff reason; the end route takes none.
- Options: (A) let it through without a reason; (B) show a reason field that is not saved;
  (C) block it in the panel and say why.
- Decision: C. A reason that is shown but not saved would mislead staff. Until the backend
  records the reason, staff make a past cancel under Parking registration.

### 5. No date in the email: staff ask first

- Context: "if the date is missing, it drafts a question".
- Decision: the panel says the date is missing and the approve button stays disabled; staff
  ask in the reply on the right. The AI's question draft comes with the backend phase.

## Open points for the backend phase

1. A cancel route tied to the request: the reason for a past date, rejecting an allocation
   of another company with a staff alert, and the request's status.
2. A preview of the effect (final month basis and the next notice) so the UI shows the
   backend's answer before approval.
3. The confirmation draft with the last day in English and Vietnamese, and the question draft
   when the date is missing.
4. The daily job: lock the card the day after the last day and start the freed-space offer
   (US-09).
