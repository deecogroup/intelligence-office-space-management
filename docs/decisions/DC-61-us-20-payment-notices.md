# DC-61 · US-20 Payment notices: decision log

| | |
|---|---|
| Story | US-20 Payment notices, issue #61 (deecogroup/poc-intelligence-office-space-management) |
| Owner | Ti Le (`quocti2003`) |
| Written | Fri 27 Nov 2026, UI first; the backend part is added to this log when it is built |
| Branch | `feature/DC-61.payment-notices` (from `origin/develop` at `19ebd4e`) |
| Read | #61, `frontend/ui-ux-design/ui-guide.md` (Payment notices), the "Admin > Payment notices (US-20)" board of `ui-ux-template.html`, `modules/billing/` (routes, service, schemas) |

## State of develop when this was written (27 Nov 2026, `19ebd4e`)

- The billing backend works: rate cards, `POST /billing/notices/generate`, list, detail with
  lines, approve, send (from the parking mailbox), recheck (US-13) and corrections (US-14).
- `GET /billing/notices` returns no company name, no line count and no total.
- Generation skips a line when its rate card is missing (it logs a warning); the notice is
  still made without that line.
- There is no batch send, no "send again" for a failed notice and no line editing.
- The staff app has no Payment notices page; the Admin menu comment says it joins later.

## Decisions

### 1. Build the UI for all of Ti's remaining stories first, then the backend

- Context: US-20, US-12 and US-15 all need screens and backend work. Ti wants to see and check
  every screen before the backend work starts.
- Options: (A) one story at a time, UI and backend together; (B) all UIs first, then all
  backends, one branch and one PR per story.
- Decision: B (Ti, 27 Nov 2026). Each branch gets a UI commit first and the backend commit
  later; nothing is pushed until Ti says so.

### 2. The page lives under Admin > Billing > Payment notices

- Context: the mock puts it in the Admin left menu, in a Billing group.
- Decision: a new Billing group in `ADMIN_GROUPS` with one link, `/admin/notices`.

### 3. The list reads each notice's detail to show line count and total (for now)

- Context: the mock's table has Company, Lines and Total with VAT; the list route returns
  none of them.
- Options: (A) change the list route now; (B) read the companies once and each notice's
  detail in the UI, and add the fields to the list route in the backend phase.
- Decision: B for the UI commit, marked `CONFIRM(#61)` in the code. One month has one notice
  per company (a few dozen), so the extra reads are acceptable until the backend phase adds
  `company_name`, `line_count` and `total` to the list.

### 4. Actions without a backend are shown, disabled, with the reason

- Context: ui-guide principle 6. The mock has "Approve and send all ready" and "Edit lines";
  sending a failed notice again is also needed.
- Decision: the buttons are visible and disabled, and their title says they come with the
  rest of US-20's backend. "Approve and send" works: it approves a draft, then sends it.
  An approved notice whose sending failed stays approved and can be sent again with "Send".

### 5. A missing car rate is a warning on the page

- Context: the mock says a notice with a car line and no car rate "stays here until then".
  Today the backend leaves the car line out and still makes the notice.
- Decision: the UI warns when the car full-month or half-month rate is missing, and says the
  car lines are left out. Holding the notice instead is a backend change for the backend
  phase (open point 2).

### 6. The half-month note follows the backend rule, not the mock's wording

- Context: the mock's note says "Start or end on the 15th or before: full month. After the
  15th: half month." The rule confirmed with BeBee on 26 Nov 2026 and coded in
  `billing/service.py` is: start before the 15th full, on or after the 15th half; end on or
  before the 15th half, after the 15th full.
- Decision: the panel shows the confirmed rule, so staff read what the code calculates.

## Open points for the backend phase

1. List route: add company name, line count and total with VAT.
2. Hold a notice that has a line without a rate (for example the car rate) instead of making
   it without that line.
3. "Approve and send all ready" in batches within Gmail's daily limit, and the "Gmail can
   send N more emails today" count from the mock.
4. Send a failed notice again.
5. Edit lines before approval (with audit).
6. Whole-VND amounts and the full input snapshot on each notice.

## Questions to ask

| # | Ask | Question | Until answered |
|---|---|---|---|
| 1 | BeBee | When a rate is missing (for example the car rate), should the whole notice be held until it is set (the mock), or sent without that line (today's code)? | The UI warns; the backend still leaves the line out. |
| 2 | BeBee | What is the parking mailbox's daily sending limit (the mock shows "Gmail can send 380 more emails today")? | Batch sending stays disabled. |
| 3 | BeBee (accounting) | May staff edit the lines of a draft notice before approval, and who may do it? | "Edit lines" stays disabled. |
| 4 | BeBee (accounting) | How is VAT rounded to whole VND: per line or on the total, and half up? | Today's calculation is kept. |
| 5 | BeBee | What is the car rate (full and half month)? | Car lines cannot be priced. |
