# Module: billing

Owner: Ti. Payment notices (#33, US-20 #61), recheck (US-13 #54), corrections (US-14 #55),
escalation to accounting (US-15 #56). Office rent on the notice (DC-78, Di).

## Owns

- Tables: `billing_rate_cards`, `billing_notices`, `billing_notice_lines`,
  `billing_one_off_fees` (migrations 0008, 0022, 0024), `billing_dispute_escalations` (0026).
- Payment notices (US-20): the list carries company name, line count and total
  (`_with_summary`). A line without a rate holds its draft (`input_snapshot["missing_rates"]`;
  approve refuses it). Generating again makes every draft again from the source data, except a
  hand-edited one (`update_notice_lines`; decision 13 as amended 10 Dec 2026: editing an
  approved or failed notice sends it back for approval). VAT is rounded half up to a whole đồng per line. A failed
  notice is sent again with the same key. `send_ready` approves and sends a month's ready
  notices within `BILLING_DAILY_SEND_LIMIT` per 24 hours (`send_quota`), committing per
  notice. Decisions: `docs/decisions/DC-61-us-20-payment-notices.md`.
- Frozen documents (migration 0044): a notice's invoice and due dates are set at its first
  send (`issued_on`, `due_on`, Vietnam dates) and lines carry `details` (plates, owner, card,
  dates) and `position`. The invoice PDF, the vehicle list PDF (`GET /notices/{id}/invoice.pdf`,
  `/vehicle-list.pdf`) and the XLSX export are built from the stored notice, never from
  today's parking. Sync and Out of sync compare amounts (`_money_keys`), office lines included,
  and leave staff's own corrections alone (a correction is Sync's only while it carries
  `"source": "sync"`; a staff edit removes it). A notice is not sent or resent while a
  correction of it waits for approval; accounting check, edit and approve the latest
  correction, whatever it charges. The page's "All" lists every version of a notice,
  grouped; the export under "all" holds each notice's latest version only (a pending
  correction in place of the notice it corrects); each PDF is its own version's (13 Dec 2026). An approved correction edited again is approved again. Sync makes a hand-edited notice's next version
  from its latest one (BeBee, 13 Dec 2026): hand-set and hand-added lines
  (`details["manual"]`) are kept, lines staff deleted stay out
  (`input_snapshot["removed_sources"]`), the rest follow today's data; a draft changes in
  place, a sent or approved one gets a correction. `GET /notices/sync-preview` lists each
  notice's changes, and the page shows it before Sync runs. Generate alone still leaves a
  hand-edited draft as it is. Notice numbers are unique
  per tenant; corrections are `<root>-C<n>`.
- Office rent (DC-78, migration 0041): `generate_notices` adds, per room lease running in the
  month (`offices.leases.rent_lines`), an `office_rent` line and, where the lease has a service
  charge, an `office_service` line, each with 10% VAT (`calculate_line`). Amounts are worked
  out by day in Office spaces (`offices.rules.prorate`, half up; a full month is the fee).
  Lines carry `source_id` (the lease) and a bilingual description (`office_line_description`,
  English " / " Vietnamese). A company with only a lease gets a notice. The snapshot keeps each
  office line's inputs under `input_snapshot["office"]["<lease id>:<type>"]` (`fee`, `days`,
  `days_in_month`); the recheck works them out again with `prorate` and needs rates only for
  allocation lines. Corrections copy `source_id`. The PDF invoice takes office lines from the
  stored notice lines (Vietnamese half of the text), not from the leases again.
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
  services and schemas only. `offices.leases.rent_lines` and `offices.rules.prorate` for office
  rent (DC-78). `channels` for the tenant's mailbox and sending
  (`get_tenant_channel_account`, `outbound.send_new`).

## Rules

- All money is calculated in code, never by the AI. VND amounts are integers.
- Half-month and 10% VAT rules follow the architecture decisions; write each rule as a tested
  function.
- Notices shown to customers exist in English and Vietnamese.
- `tenant_id` on every table and query. Coverage target 80%.

## Test

`uv run --locked pytest tests/modules/billing` from `backend/`.
