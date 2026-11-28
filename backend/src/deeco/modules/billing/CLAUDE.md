# Module: billing

Owner: Ti. Payment notices (#33, US-20 #61), recheck (US-13 #54), corrections (US-14 #55),
escalation to accounting (US-15 #56).

## Owns

- Tables: `billing_rate_cards`, `billing_notices`, `billing_notice_lines`,
  `billing_one_off_fees` (migrations 0008, 0022, 0024), `billing_dispute_escalations` (0026).
- Escalation (US-15): when the recheck says `cannot_tell`, `escalate_dispute`
  (`POST /billing/notices/{id}/escalation`) builds the holding reply (`holding_replies`, both
  languages, no amount, no judgment) and the accounting email, and calls Channels
  `assignment.assign_to_group` (sends the reply, assigns the request, emails accounting).
  One `open` escalation per request and notice; asking again sends nothing twice. Only
  accounting set the outcome (`resolve_escalation`: `mismatch`, `notice_correct`,
  `handed_back` with a note), which hands the request back to staff; the notice is not
  changed. Decisions: `docs/decisions/DC-56-us-15-escalate-dispute.md`.
- Corrections (US-14): `propose_correction` copies a notice with the recheck's recomputed
  amounts into a `proposed` notice that `corrects_notice_id` the old one; only accounting
  (`BILLING_ACCOUNTING_EMAILS`) approves it with `approve_correction`, which marks the old
  notice `superseded` (kept, "Replaced by ...") in the same transaction. A proposed notice
  cannot be sent. Second approver: `BILLING_CORRECTION_SELF_APPROVAL` and
  `BILLING_CORRECTION_SECOND_APPROVER_FROM` (2,000,000 VND). Only notices in force count for
  "one notice per company and month". Decisions:
  `docs/decisions/DC-55-us-14-correct-wrong-notice.md`.

## Calls

- `parking.service` for allocations and `directory.service` for companies, through public
  services and schemas only. `channels` for the tenant's mailbox and sending
  (`get_tenant_channel_account`, `outbound.send_new`).

## Rules

- All money is calculated in code, never by the AI. VND amounts are integers.
- Half-month and 10% VAT rules follow the architecture decisions; write each rule as a tested
  function.
- Notices shown to customers exist in English and Vietnamese.
- `tenant_id` on every table and query. Coverage target 80%.

## Test

`uv run --locked pytest tests/modules/billing` from `backend/`.
