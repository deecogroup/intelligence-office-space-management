# Payment notices: review of logic and defects (10 Dec 2026)

Branch `develop` at `118ad80`. Reviewed: `backend/src/deeco/modules/billing/` (service, router,
PDFs) and `frontend/src/features/billing/notices-page.tsx`. Nothing was fixed in this review.

- ✅ = reproduced on the local seed data (`backend/scripts/seed_local_demo.py`).
- Line numbers are those of `118ad80`; they move once fixes land.
- Tick a box when the defect is fixed **and** checked again with the "How to check" step.

---

## A. How payment notices work today

| Area | Rule | Where |
|---|---|---|
| Half month | Start on/after the 15th → half; end on/before the 15th → half; otherwise full | `service.fee_basis` |
| VAT | Rounded half up per line to a whole đồng. Parking: tenant VAT setting (default 10%). Card fee: Parking's own rate. Office: fixed 10% | `calculate_line`, `_add_office_lines` |
| Office rent | Part month charged by day (`offices.rules.prorate`), plus a service charge line | `_add_office_lines` |
| Generate | One notice per company and month, from allocations + card replacements + room leases. Missing rate → notice held. Generating again rebuilds drafts only (not hand-edited ones) | `generate_notices` |
| Statuses | `draft → approved → sent / failed`; correction `proposed → approved`, original `superseded`; `paid_at` is separate | `models.NOTICE_STATUSES` |
| Sending | Email with two PDFs (vehicle list + payment request). 400 per 24 h. "Approve and send all ready". Resend up to 5 times | `send_notice`, `send_ready`, `resend_notice` |
| Hand edit (A2) | Edit lines of a draft / approved / proposed notice; marks `manual_adjusted` | `update_notice_lines` |
| Correction | From Fee check (recheck mismatch, US-14), by hand from a sent notice (B1), or by Sync from parking. Only `BILLING_ACCOUNTING_EMAILS` approve; ≥ 2,000,000 VND difference needs a second approver | `propose_correction`, `create_manual_correction`, `sync_month_from_parking`, `approve_correction` |
| Export | XLSX "Danh sách đăng ký đậu xe tháng" | `export_monthly_list` |

---

## B. Defects

### 1. Invoice PDF and reprinting (critical)

- [x] **1.1 Invoice date is the day the PDF is built, not the send date.** ✅
  `build_notice_invoice_pdf` uses `date.today()` (`service.py:2520`). Every rebuild (every
  resend) gives a new invoice date and due date. It is also the server's date (UTC), so
  between 00:00 and 07:00 Vietnam time it is the day before. The list's issue/due dates come
  from `sent_at` (also UTC date, `_notice_to_read`, `service.py:260`), so one notice shows two
  sets of dates.
  *Seen:* `BEE-2026-11-001-C1` sent 05/12/2026, its invoice says Invoice Date 10/12/2026,
  Due 19/12/2026.
  *How to check:* build the invoice of a notice sent on an earlier day; the dates must be the
  send date and send date + 9, in Vietnam time, and stay the same on every rebuild.

- [x] **1.2 No way to view, download or reprint a notice's PDFs.** There is no endpoint for
  them; the only way to get them again is Resend, which rebuilds them (1.1, 1.3).
  *How to check:* staff can open the exact PDFs that were sent, for any sent notice.

- [x] **1.3 The vehicle list attachment is recomputed from today's parking data, not from the
  notice.** ✅ `build_notice_vehicle_list_pdf` (`service.py:2420`) uses
  `_priced_monthly_vehicles` (current allocations and rate cards).
  *Seen:* correction `BEE-2026-11-001-C1` charges 1 scooter (250,000 + VAT = 275,000) but its
  attached vehicle list shows 2 scooters, 500,000. Any later change to allocations, rates or
  VAT changes the list on a resend. The list also leaves out card fees and office rent.
  *How to check:* for a corrected or hand-edited notice, the vehicle list total equals the
  notice's allocation lines; resending after a rate change gives the same list.

- [x] **1.4 Card status column is always "Đang dùng"** (`service.py:2469`), even for a lost or
  locked card; the card code is today's card, not the one used in the billed month.

- [x] **1.5 Invoice grouping takes the unit price and VAT % of the first line of a group**
  (`service.py:2369`). If lines of one group differ (hand edit), qty × unit ≠ amount and the
  VAT % shown is wrong.

- [x] **1.6 "TOTAL VAT 10%" row holds every rate except 8%** (`vat10 = total_vat - vat8`,
  `service.py:2406`): 0% or 5% VAT is printed as 10%.

- [x] **1.7 Card fee description is English on the Vietnamese invoice**
  ("Lost/damaged card: 0002 → 0011", from `_computed_line_rows`).

- [x] **1.8 The invoice does not show the notice number.** ✅ `invoice_number` is passed to
  `render_payment_request_pdf` but does not appear on the PDF; the email asks customers to
  quote it.

- [x] **1.9 Money is printed as "250.000,0 VND"** ✅ (one decimal place on whole đồng).

- [x] **1.10 Due date contradicts the email.** The email says the VAT invoice is issued
  "trước ngày 07 hàng tháng" (`service.py:1192`); the PDF says due = send date + 9 days.

- [x] **1.11 The rules printed on the vehicle list differ from the code on the 15th.** ✅
  The PDF says "Đăng ký **sau** ngày 15 … 0,5 tháng"; the code charges half for a start
  **on** the 15th (`fee_basis`). Same question for "Huỷ xe trước ngày 15" vs "on or before".

### 2. Excel export (critical)

- [x] **2.1 Export is recomputed from today's parking and rates, not read from the notices**
  (`_priced_monthly_vehicles`, `service.py:1944`). Hand edits, corrections and rate changes are
  missing; the export total can differ from what was sent.
- [x] **2.2 No card fees and no office lines.** ✅ Cúc Trắng (office only) has no row; Sen Vàng
  shows 5,800,000 while its notice is 66,440,000.
- [x] **2.3 Column header "Thuế (10%)" is fixed** (`service.py:2046`) though VAT is a setting.
- [x] **2.4 No notice number, status or paid column**, so it cannot be used to reconcile.
- [x] **2.5 Dead code:** `export_monthly_list_pdf` has no route; `_build_invoice_lines`
  (`service.py:2193`) is unused. Remove or wire up, so nobody fixes the wrong one.

### 3. Resend

- [x] **3.1 A failed resend is not recorded.** `resend_notice` logs the send then raises
  (`service.py:3251`); the router never commits, so the `billing_notice_sends` row and the
  audit entry are lost, while `outbound` has already committed its own row. The next try
  reuses the same idempotency key (`notice:{id}:resend:{n}`).
  *How to check:* make a resend fail; the send history shows it as failed.
- [x] **3.2 "Resend to" addresses are not validated** (any text is accepted).
- [x] **3.3 Every resend rebuilds both PDFs** (see 1.1, 1.3): the customer gets different
  documents from the first email.

### 4. Sync from parking, "Out of sync" and corrections (critical: can lose money)

- [x] **4.1 "Out of sync" flags notices that did not change.** ✅ `notices_out_of_sync`
  (`service.py:2998`) ignores office lines and hand edits. With no data changed it flags
  `BEE-2026-09-004`, `BEE-2026-10-005`, `BEE-2026-10-006`, `BEE-2026-11-001-C1`,
  `BEE-2026-11-007`. Every notice with office rent is always "out of sync".
- [x] **4.2 Sync from parking drops office lines and hand edits.** ✅ (run in a rolled-back
  transaction on November) `sync_month_from_parking` (`service.py:2820`):
  - Sen Vàng's open correction `BEE-2026-11-007-C1` lost its office rent and service charge
    (−50,100,000 before VAT) and the 10% discount staff had entered.
  - It created `BEE-2026-11-001-C1-C1`, a correction of the correction accounting approved,
    putting back the line that correction removed.
  - `failed` notices are not synced, so "Send again" sends stale data.
- [~] **4.3 The original is superseded when the correction is approved, before it is sent**
  (`service.py:1565`). If sending the correction fails, the customer only has the old notice
  but the app treats it as replaced.
- [~] **4.4 Payment does not follow a correction.** ✅ A paid original becomes superseded and
  its correction shows "Unpaid" for the full amount.
- [x] **4.5 Manual correction (B1) does not copy `source_id`** (`create_manual_correction`);
  the recheck of its office lines then says "cannot tell". The module's CLAUDE.md says
  corrections copy it (only `propose_correction` does).
- [x] **4.6 The recheck only redoes the arithmetic.** It never checks the full/half choice or
  whether the vehicle parked that month; a hand-edited line always shows as a mismatch and
  "Propose correction" puts the rate-card amount back.
- [x] **4.7 Correction of a correction is numbered `…-C1-C1`.**

### 5. Hand editing (A2)

- [x] **5.1 Contradicts decision 13 of `docs/decisions/DC-61-us-20-payment-notices.md`**
  ("Lines are never edited by hand"; accounting answered "No"). Confirm the policy with
  BeBee / Ti, then either remove the feature or update the decision.
- [x] **5.2 Editing an approved notice keeps it approved** (no new approval, old approver kept).
- [x] **5.3 UI turns a 0% VAT line into 10% on save** (`notices-page.tsx:706`,
  `Number(vat_rate) || 0.1`). Save sends every line, so any save does it.
- [x] **5.4 "Add a line" always makes a `card_fee` line** (`notices-page.tsx:778`). A credit or
  discount is impossible (amounts must be ≥ 0) though the field hint says "credit".
- [x] **5.5 No validation of `line_type` / `vehicle_type` / `billing_unit` on edited lines.**
  The DB checks let NULL through, and `billing_notice_lines` has duplicated check constraints
  under two names.

### 6. Other

- [x] **6.1 Notice numbers come from a row count** (`_next_notice_number`, `service.py:237`):
  two generations at once can give the same number (no unique constraint); corrections are
  counted, so numbers skip ✅ (next November number is `-010` with 7 regular notices).
- [x] **6.2 Line order is not stable** ✅: lines are ordered by `created_at`, but all lines of a
  notice share one timestamp (`service.py:849`, `1234`).
- [x] **6.3 A same-month registration is billed automatically** (half month) ✅, while the
  `generate_notices` docstring says it is left out for staff to bill by hand.
- [x] **6.4 "Approve and send all ready" approves drafts in bulk** with nobody checking each.
- [x] **6.5 No overdue state in the UI**: an unpaid notice past its due date still shows
  "Unpaid" (`BEE-2026-10-006`).
- [x] **6.6 The 24-hour send quota counts by `sent_at`**, which a later successful "Send
  again" moves.

---

## C. Suggested order

1. Freeze what was sent: store invoice date, due date and the PDFs (or everything needed to
   rebuild them identically) at send time; add view/download; build the vehicle list and the
   Excel export from the stored notice lines (fixes 1.1–1.3, 2.1–2.2, 3.3).
2. Make Sync and Out of sync understand office lines, hand edits and corrections (4.1, 4.2).
3. Decide the hand-edit policy (5.1), then fix 5.2–5.5.
4. The rest.

## Fix status (10 Dec 2026)

Branch `fix/DC-61.payment-notice-defects`, migration 0044. `[x]` fixed, `[~]` partly fixed:
4.3 keeps supersede-on-approve but warns "Correction not sent"; 4.4 shows the paid original and
the difference on the correction instead of copying `paid_at`. Tests:
`tests/modules/billing/test_review_fixes.py`; billing suite 262 passed on PostgreSQL.
Before/after evidence: `review-artifact/`.
