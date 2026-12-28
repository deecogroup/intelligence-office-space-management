# DC-55 · US-14 Correct a wrong notice: decision log

| | |
|---|---|
| Story | US-14 Correct a wrong notice, issue #55 (deecogroup/poc-intelligence-office-space-management) |
| Owner | Ti Le (`quocti2003`) |
| Written | Thu 26 Nov 2026, before and while building it (story due Tue 1 Dec) |
| Branch | `feature/DC-55.correct-wrong-notice`, on top of `fix/DC-61.billing-routes` (from `origin/develop` at `bb28a86`) |
| Read | #55 (no comments), #33 Billing data model, #34 and #35 (closed, merged into #55), `frontend/ui-ux-design/ui-guide.md` (Fee dispute), the "Fee dispute recheck and correction (US-13 to US-15)" board of `ui-ux-template.html` |
| Reviewers needed | Di for decision 1 (roles belong to Platform), Bao for nothing (Channels is not changed by US-14), BeBee for decisions 2, 3 and 8 |

## What the story asks

As BeBee accounting, approve a correction before it reaches the customer, so every amount
change is checked. Acceptance criteria: a mismatch produces a proposed corrected notice; once
accounting approves, it replaces the old notice and links to it, and the old notice is kept;
the reply with the corrected amount is drafted and staff send it. Test scenarios: approval
makes the new notice active and the old one superseded and linked; a user without the
accounting role is refused; sending is blocked while the correction is not approved; the
audit log has the approver and the old and new totals.

## State of develop when this was written (26 Nov 2026, `bb28a86`)

- Billing (US-20 #61, US-13 #54, PR #44) was merged but every `/billing` route answered 500
  (the routes read `tenant_id` from the staff user), notice generation read `company.email`
  (no such field) and the send route called a function that does not exist. Fixed first in
  `fix/DC-61.billing-routes` (decision 4).
- `billing_notices.corrects_notice_id` existed (#33), but the unique index "one notice per
  company and month" made a second notice for the same month impossible, and the statuses
  were only `draft`, `approved`, `sent`, `failed`.
- `recheck_notice` (US-13) recomputes each line from the rates saved on the notice and
  returns the stored and recomputed amounts per line.
- Platform has no roles: a staff user is `id`, `email`, `full_name`; locally one dev user.
- No billing page in the staff app; the request page has a disabled "Open fee check" button
  ("The fee check comes with US-13 to US-15").

## Decisions taken by Ti

### 1. Accounting is a configured list of BeBee staff emails

> **Changed 28 Dec 2026.** Any staff user may approve a corrected notice; the list no longer
> limits it. The second-approver rules (decisions 2 and 3) stay, with any other staff user as
> the second approver. `BILLING_ACCOUNTING_EMAILS` is still used for disputes (US-15).

- **Context.** "Only accounting role can approve", but Platform has no roles yet.
- **Options.** A: a list of accounting staff emails in the settings, checked by Billing,
  replaced by a Platform role later. B: wait for Platform roles.
- **Decision: A.** `BILLING_ACCOUNTING_EMAILS` (comma-separated, case-insensitive). Any
  other staff user is refused with "Only accounting can approve a corrected notice."
- **Why.** Accounting are BeBee employees who sign in as staff; a list covers the rule today
  without blocking on Platform, and changing people needs no code change.
- **Confirm.** `CONFIRM(#55, Di)` in `core/config.py`: move to a Platform role when it exists.

### 2. The proposer may approve their own correction (a setting, on by default)

- **Context.** Open question in the story: may the staff member who raised the correction
  approve it, or is a second approver required?
- **Decision.** `BILLING_CORRECTION_SELF_APPROVAL=true` by default. Turned off, the person
  who proposed a correction can never approve it.
- **Why.** BeBee has not answered; a setting lets them choose without a release.

### 3. A change of 2,000,000 VND or more needs a second approver

- **Context.** "Amount limit without second approver is open; build a configurable limit."
- **Decision.** `BILLING_CORRECTION_SECOND_APPROVER_FROM=2000000`. When the total changes by
  that much or more, in either direction (absolute difference), the approver must be a
  different accounting user from the proposer, whatever decision 2 says.
- **Why.** Ti set the limit at 2 million. Absolute value, because an increase and a decrease
  are both amount changes the story wants checked.

### 4. Fix the broken billing routes first, in their own PR

- **Context.** US-14 builds on the billing routes, which all failed (see State of develop).
- **Decision.** `fix/DC-61.billing-routes`: only the three faults (tenant from
  `TenantIdDep`, recipients from Directory `get_notice_recipients`, the tenant's mailbox and
  `SendResult.status`), with API tests that fail on the old code. US-14 sits on that branch;
  the fix PR merges first.
- **Why.** Workflow: one problem per PR, quick to review. The rest of US-20's gaps (whole VND,
  full snapshot, batch sending, missing-rate block, UI) stay with US-20.

### 5. The corrected notice is built from the recheck; no manual editing

- **Context.** "Create proposed correction from the recheck lines."
- **Decision.** Every line of the old notice is copied; a line the recheck found different
  takes the recomputed amounts. Accounting reviews and approves; there is no line editing in
  version 1.
- **Why.** The story's own words; money is calculated in code (CLAUDE.md hard rule); manual
  edits could not be checked by anyone.

### 6. The corrected notice goes out as its own notice email

- **Context.** The customer must receive the corrected notice; the story mentions "the
  corrected PDF or table".
- **Decision.** The approved correction is sent with the existing notice send route. Its
  email states the notice it replaces, the old and new totals and the difference
  ("the correction shows the difference only"). No PDF in version 1.
- **Why.** Ti chose a separate notice email. The project has no PDF library and the story
  allows a table.

### 7. A "Fee check" screen opened from the fee dispute request

- **Context.** "UI: accounting approval screen with old and new totals", and no billing page
  exists. The mock draws a Fee check screen under the service request (Service requests /
  SR-1042 / Fee check) with the recheck result, a Correction panel (Was, Should be, Credit,
  Accounting) and the reply.
- **Decision.** `/requests/fee-check?request=...`, opened by the existing "Open fee check"
  button, built like the US-07 approve screen (`/requests/approve`). Staff propose there;
  accounting approves on the same screen; the corrected notice is sent from it.
- **Why.** The mock and the existing review-screen pattern; no new menu.

### 8. The reply may go before approval; the corrected notice may not

- **Context.** The story's test says "when the correction is not approved, sending the reply
  is blocked", but the mock's primary action is "Ask accounting to approve and send reply",
  with a reply saying a corrected notice is coming after accounting approves. The two
  disagree.
- **Decision.** Follow the mock: staff may send the dispute reply at once (drafted in code:
  the mistake found, the old and corrected amounts, "accounting is approving the corrected
  notice"). What is blocked until approval is the corrected notice itself
  ("Accounting has not approved this corrected notice yet.").
- **Why.** The customer gets a quick answer (US-18 spirit), and the new amount still reaches
  them as a notice only after accounting approves (principle "staff approve before anything
  is sent"). Consistent with decision 6.
- **Confirm.** `CONFIRM(#55)`: the issue text says otherwise; update it with BeBee.

## Implementation decisions (Claude, within the decisions above; for review)

9. **Statuses.** `proposed` (waiting for accounting) and `superseded` (replaced, kept) join
   `draft`, `approved`, `sent`, `failed` (migration 0024). Approval sets the old notice
   `superseded` and the correction `approved` in one transaction.
10. **One notice in force per company and month.** The unique index of 0022 becomes partial:
    proposed and superseded notices do not count. A second partial unique index allows one
    open (proposed) correction per notice, so a double click cannot propose two; proposing
    again returns the existing proposal.
11. **Numbering.** A correction takes the old number with a suffix, `BEE-2026-11-001-C1`, so
    the monthly sequence keeps no gaps (US-20 rule).
12. **What can be corrected.** A notice that was approved, sent or failed. A draft is not
    corrected (it was never sent); a superseded notice is not either (correct its
    replacement).
13. **"Replaced by ...".** Derived, not stored: a superseded notice reads the number of the
    approved correction that points at it (`replaced_by_notice_number`).
14. **Audit.** `propose_correction` and `approve_correction` entries; the approval entry
    has the approver, the replaced notice, the old and new totals and the difference.
15. **Reply drafts.** Built in code in Vietnamese and English (company language first, as
    US-23), from the saved notices; the text changes once approved.
16. **Amounts.** Correction lines reuse `calculate_line` through the recheck, so a corrected
    notice rechecks as correct. Whole-VND rounding of every notice line is US-20's open item;
    with whole rates the amounts are whole anyway.
17. **No Channels change.** Because of decision 8 the reply path (US-17) is untouched.

## Not in version 1

- PDF of the corrected notice.
- Manual editing of correction lines.
- A Platform accounting role (the email list stands in).
- Holding the next month's notice while a dispute is open (mock footnote; US-15 and US-20).
