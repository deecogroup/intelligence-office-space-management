# DC-61 · US-20 Payment notices: decision log

| | |
|---|---|
| Story | US-20 Payment notices, issue #61 (deecogroup/poc-intelligence-office-space-management) |
| Owner | Ti Le (`quocti2003`) |
| Written | Fri 27 Nov 2026: UI first (decisions 1 to 6), then the backend (7 to 11) |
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
- Decision: B for the UI commit (superseded by decision 7 in the backend commit). One month has one notice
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

### 7. The list returns company name, line count and total

- Context: decision 3 read every notice's detail to fill the table.
- Decision: `NoticeRead` gains `company_name`, `line_count` and `total` (with VAT), filled
  for the whole list in two queries (`_with_summary`: one grouped query on the lines, one
  `directory.service.get_companies` call). Every notice route returns them. The page reads
  the list once and a notice's lines only when it is opened.

### 8. A notice with a line that has no rate is held

- Context: open point 2. The mock says such a notice "stays here until then"; the code made
  the notice without the line, so it could be approved and sent short.
- Options: (A) keep leaving the line out; (B) do not make the notice at all; (C) make the
  draft, record the missing rate and refuse to approve it until the rate is set.
- Decision: C (Ti, 27 Nov 2026), until BeBee answers question 1. The missing rate cards are
  stored in `input_snapshot["missing_rates"]` (no migration), returned as `missing_rates`,
  and the page shows "Held: rate missing". `approve_notice` refuses a held notice with the
  missing rates in the message. "Make notices" again rebuilds the lines of a held draft with
  the rates set since; the notice keeps its number. Drafts made before this change have no
  `missing_rates` and are not rebuilt.

### 9. A failed notice is sent again with the same send route

- Context: open point 4.
- Decision: `POST /billing/notices/{id}/send` also takes a `failed` notice. The idempotency
  key stays `notice:{id}`; the outbound layer retries a failed message with it, checks an
  "unknown" one in the mailbox first, and never sends a sent one again. The page's button
  says "Send again".

### 10. "Approve and send all ready" within a daily limit set in the settings

- Context: open point 3. Gmail limits how much one mailbox sends in a rolling day; the real
  limit for BeBee's mailbox is not known (question 2), and channels has no count of the
  mailbox's mail.
- Options: (A) wait for the limit; (B) a setting for billing's share of the mailbox, counted
  over billing's own sent notices in the last 24 hours, plus stopping when Gmail refuses;
  (C) add a mailbox-wide count to channels (Bao's module).
- Decision: B. `BILLING_DAILY_SEND_LIMIT` (default 400, `CONFIRM(#61, BeBee)`).
  `GET /billing/notices/send-quota` gives the "can send N more" count;
  `POST /billing/notices/send-ready {period_year, period_month}` approves (in the caller's
  name) and sends every ready notice of the month in notice number order: drafts that are
  not held and have an address, and approved or failed ones. It commits after each notice,
  stops at the limit or at Gmail's `rate_limited`, and returns what was sent, failed, held,
  had no address or is left for the next batch. Each notice is locked while it is handled,
  so two batches at once never send one twice.

### 11. Not built yet

- Editing lines (open point 5) waits for question 3; the button stays disabled.
- VAT stays rounded per line to 0.01 (`calculate_line`) until question 4; with whole-VND
  rates and 10% VAT the amounts are whole VND.
- The snapshot keeps the rates only (open point 6); adding the allocation dates is left for
  later, the recheck (US-13) needs only the rates.

## Open points for the backend phase

Done in the backend commit: 1 (decision 7), 2 (decision 8), 3 (decision 10), 4 (decision 9).
Still open: 5 and 6 (decision 11).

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
| 1 | BeBee | When a rate is missing (for example the car rate), should the whole notice be held until it is set (the mock), or sent without that line? | Held, as in decision 8. |
| 2 | BeBee | What is the parking mailbox's daily sending limit (the mock shows "Gmail can send 380 more emails today")? | `BILLING_DAILY_SEND_LIMIT` = 400 notices in 24 hours (decision 10). |
| 3 | BeBee (accounting) | May staff edit the lines of a draft notice before approval, and who may do it? | "Edit lines" stays disabled. |
| 4 | BeBee (accounting) | How is VAT rounded to whole VND: per line or on the total, and half up? | Today's calculation is kept. |
| 5 | BeBee | What is the car rate (full and half month)? | Car lines cannot be priced. |
