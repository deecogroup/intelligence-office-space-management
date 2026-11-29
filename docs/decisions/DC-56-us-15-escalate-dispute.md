# DC-56 · US-15 Escalate an unclear dispute: decision log

| | |
|---|---|
| Story | US-15 Escalate an unclear dispute, issue #56 (deecogroup/poc-intelligence-office-space-management) |
| Owner | Ti Le (`quocti2003`) |
| Written | Fri 27 Nov 2026, UI first (decisions 1 to 3); Sat 28 Nov 2026, the backend (decisions 4 to 10) after Ti answered the questions, then the UI on the backend (decision 11) |
| Reviewers needed | Bao for decisions 4 and 6 (new columns on requests, the filter, reminders to a group); Di for decision 9 (accounting is still the settings list) |
| Branch | `feature/DC-56.escalate-dispute` (from `origin/develop` at `19ebd4e`) |
| Read | #56 (no comments), #33 Billing data model, `frontend/ui-ux-design/ui-guide.md` (Fee dispute), the "Fee dispute recheck and correction (US-13 to US-15)" board of `ui-ux-template.html` ("Cannot tell" outcome) |

## State of develop when this was written (27 Nov 2026, `19ebd4e`)

- The recheck (US-13) returns `cannot_tell` with a reason, for example when no snapshot was
  saved with the notice.
- The Fee check page (US-14) shows "Cannot tell" and says "ask accounting (US-15)"; proposing
  a correction is refused for it.
- Requests have no assignment field and no "Assigned to accounting" view. Accounting is the
  configured list of staff emails from DC-55 decision 1.
- Nothing emails accounting.

## Decisions

### 1. UI first, with disabled buttons and their reason

- Context: Ti chose UI first for every remaining story (DC-61 decision 1), and for US-15,
  which has no backend yet, buttons that are disabled and say why (Ti, 27 Nov 2026).
- Decision: an "Ask accounting" card on the Fee check page, shown only for "Cannot tell". It
  has "Send holding reply and ask accounting" (the mock's button) and accounting's outcome
  buttons (Mismatch: propose correction, Notice correct, Hand back to staff), all disabled
  with "Comes with US-15's backend."

### 2. The holding reply can be copied now

- Context: the story's first goal is that disputes "don't sit unanswered". The reply panel
  on the request already sends for real (US-17).
- Decision: the card shows the holding reply in English and Vietnamese with a Copy button,
  so staff can send it from the request today. In the backend phase the draft is made by
  the backend and the button sends it and assigns the request in one step.

### 3. The holding reply has no amount and no promise about the notice

- Context: the rule says the holding reply must not state or imply that the notice is right
  or wrong. The mock's text ends with "You do not need to pay the difference until then",
  which implies there is a difference.
- Decision: that sentence is left out. The reply keeps the mock's answer time, "within two
  working days", because the mock's hint asks for "a date for the answer". Ti confirmed it on
  28 Nov 2026 (question 1), so the `CONFIRM(#56, BeBee)` marker is removed.

## Backend decisions (28 Nov 2026)

### 4. The assignment is a group on the request, not the old `assigned_to`

- Context: Ti chose "a new `assigned_to` column on requests plus an 'Assigned to accounting'
  filter" (question 3). `requests.assigned_to` already exists (migration 0006): a uuid for
  one staff user, never used. Accounting is not a user; it is the settings list of emails
  (decision 9).
- Options: (a) change `assigned_to` to text and store `accounting`; (b) a new
  `assigned_group` text column (`accounting` only, checked), next to `assigned_to`.
- Decision: (b). Migration 0026 adds `requests.assigned_group`, `assigned_at` and
  `handback_note`. `assigned_to` stays free for assigning a person later. This keeps Ti's
  intent (a column on requests, in Channels) without giving one column two meanings.
- `GET /requests?assigned=accounting` (or `none`) is the filter; `RequestListItem` and
  `RequestRead` carry `assigned_group`, and `GET /requests/counts` counts it apart. Bao
  still has to review it: Ti could not confirm Bao agrees.

### 5. One step: send the holding reply, assign, email accounting

- Context: the mock has one button, "Send holding reply and ask accounting".
- Decision: `POST /billing/notices/{id}/escalation` (`request_id`, `idempotency_key`)
  does it all. Billing checks the recheck says `cannot_tell` (otherwise it refuses and
  says to propose a correction or reply), builds the holding reply in the request's
  language (`holding_replies`, both languages, decision 3) and the accounting email, and
  calls Channels `assignment.assign_to_group`. That sends the reply (US-17, one email per
  key), assigns the request and emails accounting (event `assigned`). A failed reply
  assigns nothing. Asking again returns the open escalation and sends nothing twice.
  `GET /billing/notices/{id}/holding-reply?request_id=` gives the screen the text.
- Billing keeps the dispute in `billing_dispute_escalations` (status, recheck reason,
  outcome, who and when), because it is about a notice; Channels keeps the assignment,
  because it owns requests. Billing calls Channels only through `assignment` and
  `service`, as the module rule says.

### 6. The request stays with staff while accounting has it

- Context: a reply normally moves the request to `waiting_for_reply`, which stops the
  US-18 reminder clock. Ti wants accounting reminded with the same stale time and quiet
  hours as other requests (question 2).
- Decision: after the holding reply the request goes to `needs_review` (reason
  `assigned_to_group`), and the clock starts at the assignment. While `assigned_group` is
  set, `reminders.remind_tenant` sends the reminder (and the Overdue one) to accounting's
  addresses, saying "waiting for accounting"; the times are the ones in Admin > Settings
  for the request type. Without accounting addresses, staff get it.

### 7. The accounting email has the notice, the claim and the recheck result

- Decision: English (internal), to the accounting addresses: notice number, company,
  period, total, what the customer says (the AI's English summary), "Recheck: cannot
  tell" with its reason, and a link to the Fee check. Never the customer's address or the
  email text (PDPL). It is a `staff_notifications` row whose recipients are fixed when it
  is written, so a retry goes to the same people; the key prefix `assigned:` is in
  `STAFF_EMAIL_KEYS`, so an answer to it never becomes a request.

### 8. Accounting's outcome hands the request back with a note; nothing else changes

- Context: the story says accounting resolve it by hand. A US-14 correction needs the
  recheck's recomputed amounts, which "cannot tell" does not have.
- Decision: `POST /billing/escalations/{id}/outcome` with `mismatch`, `notice_correct`
  or `handed_back` (note required). Only accounting may set it (the settings list, as
  for approving corrections). Each one closes the escalation, clears the assignment,
  writes the hand-back note on the request ("Accounting: the notice is correct. Reply to
  the customer." and so on, with accounting's note) and starts the staff reminder clock
  again. Nothing is changed on the notice.
- Not built: a correction with amounts accounting type in. "Mismatch" tells staff to
  propose a corrected notice; for a notice without a snapshot that still needs a manual
  correction screen (a new story).

### 9. Accounting is still the settings list

- Context: question 4 (Di) is not answered.
- Decision: `BILLING_ACCOUNTING_EMAILS` (DC-55 decision 1) is used for the email, the
  reminders and who may set the outcome. Without it, escalating is refused with a message
  naming the setting.

### 11. The UI uses the backend (28 Nov 2026)

- Context: decision 1 shipped the card with disabled buttons. Ti asked for every story to
  be complete, UI and backend.
- Decision: on the Fee check, "Ask accounting" shows the backend's holding reply (the
  request's language first; the other language can be read and copied). "Send holding
  reply and ask accounting" asks for confirmation and calls the escalation route with one
  key per screen. Once the request is assigned, the card shows since when, and the three
  outcome buttons with a note field ("Hand back to staff" needs the note). The backend
  decides who is accounting, and its refusal is shown as the message. The button is off,
  with the reason, when no accounting address is set up.
- Service requests: a "With accounting" chip on the row, on the request and on the Fee
  check, and a "With accounting only" filter next to "Overdue only" (counts from
  `/requests/counts`). The request shows "Back from accounting" with the hand-back note.

### 10. Audit

- `assign_request`, `escalate_dispute`, `hand_back_request` and
  `resolve_dispute_escalation` are audit entries with the actor; notes are logged by
  length only.

## Questions to ask

| # | Ask | Question | Answer |
|---|---|---|---|
| 1 | BeBee | The holding reply promises an answer "within two working days" (the mock). Is that the right time? | Ti, 28 Nov 2026: keep "within two working days". Marker removed. |
| 2 | BeBee | After how long without action should accounting get a reminder: the same stale time as other requests (US-18)? | Ti, 28 Nov 2026: the same stale time and quiet hours as other requests (decision 6). |
| 3 | Bao (channels) | The assignment ("assigned to accounting") is a new field on requests, in the channels module. Do you agree, and where should the "Assigned to accounting" filter go? | Ti, 28 Nov 2026: a new column on requests plus an "Assigned to accounting" filter (decision 4). Bao still has to review the PR. |
| 4 | Di (platform) | Accounting is still a configured list of emails (DC-55 decision 1). Is that enough for assigning and notifying, until there are roles? | Waiting for Di. The configured list is used (decision 9). |
