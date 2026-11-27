# DC-56 · US-15 Escalate an unclear dispute: decision log

| | |
|---|---|
| Story | US-15 Escalate an unclear dispute, issue #56 (deecogroup/poc-intelligence-office-space-management) |
| Owner | Ti Le (`quocti2003`) |
| Written | Fri 27 Nov 2026, UI first; the backend part is added to this log when it is built |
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
  working days" (marked `CONFIRM(#56, BeBee)`), because the mock's hint asks for "a date for
  the answer".

## Open points for the backend phase

1. A request assignment field (staff or accounting), with a note when it is handed back, and
   an "Assigned to accounting" filter on Service requests.
2. The email to the accounting addresses with the notice number, the claim and the recheck
   result.
3. The holding reply drafted by the backend in both languages, and the one-step "Send
   holding reply and ask accounting".
4. Accounting's manual outcome: "Mismatch" starts the US-14 correction, "Notice correct"
   leads to a reply.
5. A reminder to accounting when the dispute stays without action for the stale time (US-18).

## Questions to ask

| # | Ask | Question | Until answered |
|---|---|---|---|
| 1 | BeBee | The holding reply promises an answer "within two working days" (the mock). Is that the right time? | Kept, marked `CONFIRM(#56, BeBee)`. |
| 2 | BeBee | After how long without action should accounting get a reminder: the same stale time as other requests (US-18)? | Not built yet. |
| 3 | Bao (channels) | The assignment ("assigned to accounting") is a new field on requests, in the channels module. Do you agree, and where should the "Assigned to accounting" filter go? | Not built yet. |
| 4 | Di (platform) | Accounting is still a configured list of emails (DC-55 decision 1). Is that enough for assigning and notifying, until there are roles? | The configured list is used. |
