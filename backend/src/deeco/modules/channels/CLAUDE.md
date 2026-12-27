# Module: channels

Owner: Bao. Requests, mailbox and the AI agent (#38, #41). US-01 (#42) is in: every email to
the parking mailbox becomes one request. `llm.py` and the AI test set (#41) are in; labelling
(US-03 #44), reply drafts in the customer's language (US-04 #45), the free-space check
(US-05 #46) and the question for missing details (US-06 #47) run after ingest.

## One reply (DC-41, BeBee 22 Dec 2026)

BeBee asked for as few emails to the customer as possible, ideally one, and no confirmation
from the customer. The customer gets one automatic reply that either asks for missing
details or confirms the request: staff are reviewing it; for New space also the price, and
with free spaces and lease room for every vehicle (`holds.py`) when to collect the card at the staff room (3 working hours
after the reply, `service.CARD_READY_WORKING_HOURS`; the email gives the time only). Code holds the spaces and confirms the
hold itself, so approval is never blocked. After that confirmation a new
customer email gets no automatic reply (`drafting._told_before`, reason
`customer_told_before`; an ask still goes out). The reply has no paragraph on BeBee's free spaces and no
waitlist place; the fixed waitlist email is not sent (staff still get their notice).
Approving sends nothing (one vehicle, approve all, Change vehicle) and closes the request
(`replying.close_approved`, `closed` with reason `approved`); the review page calls `POST
/requests/{id}/close-approved` after Parking saves Adjust or Cancel space. The approve
inputs still accept `reply_body`/`idempotency_key` and ignore them; `sent` is always false.
Still sent: staff's own replies (`POST /requests/{id}/reply`), refusals and questions on the
review page, the waitlist offer (`offers.py`), "Close as withdrawn" (`withdrawal.py`) and
Billing's fee-dispute holding reply (`assignment.py`, US-15). Where a paragraph below says
otherwise, this section wins.

DC-100 (23 Dec 2026):
- The price does not depend on the hold. When no space can be held, the draft is `confirm_price`
  (`holds.quote`): the same paragraph without the card time. No price without a rate card.
  Too few free spaces at BeBee is not mentioned.
- Past the company's lease limit (`remaining.py`, 27 Dec 2026) the first reply says how many
  spaces the company has left and asks whether to register those first: next to the missing
  details, or on its own (`offer_remaining`, sent once, waits in `needs_info`). While a
  vehicle's type is unknown it counts against each type (`availability.lease_shortfall`). The AI
  reads the answer (`read_remaining_answer.v1`), code stores it (`Extracted.remaining_answer`).
  Agreed: the price and hold for the spaces that fit. Declined, unclear after the question was
  asked on its own, or no space left: a reply without a price, and staff take over.
- A hold code confirmed (`service.held_by_system`) lasts 2 working days from when it was placed
  (`service.hold_times`). The worker pass (`holds.end_unapproved`) reminds staff once after 1
  working day, then releases the spaces (status `released`) and tells staff once. The request
  stays open and the customer gets no email. A hold the customer or staff confirmed does not end.
- The waiting list is being removed: requests no longer join it by themselves
  (`availability.AUTO_JOIN_WAITLIST`, off). Existing entries, staff's own joins and vehicles left
  for later at approval still work until then.

## Owns

- Incoming requests (for example email to the parking mailbox) and the AI agent that reads them.
  Tables: `channel_accounts`, `requests`, `request_messages`, `request_status_history`,
  `channel_poll_state`, `inbound_ignored` (migration 0006), `llm_calls` (0010),
  `request_ai_results`, `label_corrections` (0011), `reply_drafts` (0012),
  `request_availability_checks` (0013); 0015 allows the `reply` draft trigger;
  `outbound_messages` (0016); `request_reminder_settings` and
  `requests.waiting_on_staff_since` (0018); `requests.waitlist_entry_id` (0023,
  replaced by `request_waitlist_entries` in 0032);
  `staff_notification_recipients` and `staff_notifications` (0025); `help_questions` (0037);
  `requests.assigned_group`, `assigned_at`, `handback_note` (0026);
  `reply_drafts.waitlist_position` (0031); `blocked_senders` (0034); `attachment_scans`
  (0046).
- Assignment to a group (US-15 #56, `assignment.py`): `assign_to_group` sends the holding
  reply (US-17, one email per key), sets `assigned_group` (`accounting` only), keeps the
  request with staff (`needs_review`, so the US-18 clock runs) and emails the group
  (notification event `assigned`, recipients fixed on the row, key `assigned:`).
  `hand_back` (flush-only) clears it, writes `handback_note` and restarts the staff clock.
  Billing calls both for fee disputes; the group's addresses are
  `assignment.group_recipients(settings)` (`BILLING_ACCOUNTING_EMAILS`). While assigned,
  reminders go to the group. Queue filter `assigned=accounting|none`; counts carry
  `assigned_group`. `requests.assigned_to` (a staff user, 0006) is still unused.
- Adapters in `adapters/` turn provider messages into the channel-neutral `ChannelMessage`;
  provider-only fields go in `channel_data`, never in shared columns.
  Gmail's body is the text/plain part, unless the text of the text/html part has more line
  breaks (DC-41: some mail apps write a plain part that runs the sender's lines together);
  then the HTML text is stored, with the HTML as `body_raw`.
- Gmail (#41, `docs/gmail-setup.md`): `adapters/gmail_http.GmailHttpApi` is the signed-in
  client behind `GmailApi`: OAuth for the one parking mailbox (`GMAIL_*` settings), scopes
  `gmail.readonly` and `gmail.send` only. It trades the refresh token for access tokens and
  checks each new token belongs to `GMAIL_MAILBOX`. Send errors map to `SendError` (refused or
  never connected), `SendRateLimited` and `SendOutcomeUnknown` (timeout after sending, 5xx).
  `scripts/gmail_authorize.py` gets the refresh token (the owner signs in once in the
  browser; the password is never used). The worker polls only when Gmail is configured, and
  `adapter_for` skips any other account (demo mailboxes). On Azure the mailbox is added as a
  channel account once with `python -m deeco.modules.channels.register_mailbox` inside the
  worker (`register_mailbox.py`, #19; `infra/README.md`, "Application secrets").
- `poller.poll_account` reads one account; `service.ingest` stores one message. Dedupe key is
  `(channel_account_id, external_message_id)`; the cursor is saved after each batch.
- Queue (staff app Service requests, `frontend/ui-ux-design/ui-guide.md`): `list_requests` takes
  several `status` and `type` values (`type=none`: not labelled yet) and `search` (request
  number, sender, company name); rows carry `company_name` and the AI summary.
  `count_requests` (`GET /requests/counts`) returns requests per status and type, so the
  filter buttons' counts follow the other filter without another call.
- US-02 (#43): a new request's sender is matched with `directory.service.find_member_by_identity`
  before `RequestCreated` is raised. A match fills `member_id` and `company_id`; no match (or a
  deactivated member) sets `unknown_sender` and raises `SenderUnknown`, and nothing downstream
  (labelling, AI draft) runs until `service.match_sender` (staff, `POST
  /requests/{id}/match-sender`) or `service.match_senders` (Directory changes) finds the member
  and raises `SenderMatched`; labelling listens to it like `RequestCreated`, so the flow
  continues from status `new`. `match_senders_on_directory_changes` (registered in the API
  lifespan, #60) runs `match_senders` after each Directory commit that may have made a
  sender known (`directory.service.on_sender_known`). `count_waiting_on_senders` (read only)
  tells the data import (#79) how many waiting requests a new member email will resume.
  The reason is `member_deactivated` when
  `directory.service.find_deactivated_member_by_identity` finds the address on a
  deactivated member or company, else `no_member_match`; a read works both out again
  from Directory and fills `RequestRead.deactivated_sender`. Stall buttons carry the
  `reasons` they are for: "Add as member" (`add_member`, the staff app opens the Add member
  form with the sender's name and email) or "Reactivate member" (`reactivate_member`,
  not shown when the company is deactivated); both then call `match-sender`.
- Staff help assistant (DC-85, `help_assistant.py`): the "How to fix" panel's follow-up
  question, `POST /requests/help-question`. The staff app holds the manual
  (`frontend/src/features/help/guides.ts`, English and Vietnamese) and sends the guide list
  `(id, title, why)` with the question; `llm.answer_help` (task `answer_help`, prompt
  `help_assistant.v2`, model `LLM_MODEL_ANSWER_HELP` or `LLM_MODEL`) picks one id or none and
  writes no text, so staff only read guides we wrote. The app answers common questions and
  clear keyword matches itself, without this call. Table `help_questions` (0037) keeps a hash
  of the cleaned-up question plus the guide ids (never the text) and the guide picked: the
  next staff member asking the same thing gets the saved answer without an AI call, and
  `created_by` counts new questions per staff user per day (`HELP_QUESTIONS_PER_DAY`, 30;
  `limited` in the answer). No AI answer: `ai_available` false and the app shows a fixed line.
- Blocked senders (DC-82, `blocked_senders.py`): "Block sender" on an `unknown_sender`
  request (`block_sender`, every reason; `POST /requests/{id}/block-sender`, `scope`
  `address` or `domain`, optional note) adds the address or its domain to
  `blocked_senders` and closes the request as handled manually ("Sender blocked[: note]",
  `replying.close_manually`, flush-only) in one transaction, with audit `block_sender`.
  Blocking, from a request or from Settings, also closes every other open request from the
  address or domain the same way (`blocked_senders._close_open_requests`; an active
  member's requests are skipped); `POST /requests/blocked-senders` returns
  `closed_request_ids`. Nothing is sent to the sender. Ingest checks the list before the thread lookup, so a new
  email and a reply in a request's thread are both stored in `inbound_ignored` (reason
  `service.BLOCKED_SENDER`): no request, no AI call, no staff email. Lower case; a domain
  (`example.com`) blocks every address at it, not subdomains. An active member's address,
  or a domain an active member writes from
  (`directory.service.count_active_members_on_email_domain`), cannot be blocked, and an
  active member's mail is never ignored (a member added after the block gets through).
  The closed request keeps `status_reason` `sender_blocked`. Admin > Settings > Blocked
  senders: `GET/POST /requests/blocked-senders`, `DELETE /requests/blocked-senders/{id}`.
  Unblocking lets new mail in (mail ignored meanwhile stays ignored) and puts the requests
  blocking closed for it, whose sender last wrote in the past 30 days
  (`blocked_senders.REOPEN_WITHIN`, `last_customer_message_at` else `created_at`), back in
  `unknown_sender` (`service.reopen_blocked_requests`, history reason `sender_unblocked`,
  note cleared; older ones stay closed), or
  continues them when the sender is an active member by now; not while another entry still
  blocks the sender (the domain after its address is unblocked);
  `GET /requests/blocked-senders/match?email=` lets the Add member form warn first. Audit
  entries carry the kind, never the address (PDPL).
- Stall guide (#38): `stall_guide.STALLS` is the fixed registry for the four stall statuses
  (`no_text`, `unknown_sender`, `not_labelled`, `not_authorised`): staff guide, a line per
  `status_reason`, buttons (existing endpoints) and the events that resolve it. It is
  `RequestRead.stall` and `GET /requests/stall-guide`. `resume.resume_request`
  (`POST /requests/{id}/resume`) continues a stalled request from the step that stopped it
  and labels it straight away; it does nothing when the request is not stalled. A customer
  reply with text resumes a `no_text` request (`resume.register`, in the worker).
  `not_authorised` has no resolver yet. New stall: add it to `STALLS` and to `resume_request`.
- `llm.py` is the only module that imports `anthropic`. `call_structured` makes one call that
  answers through a tool (forced for Haiku; `auto` plus a line naming the tool for every
  other model, since Claude Opus 5.5 refuses a forced `tool_choice` with a 400; an answer
  without the tool call is an invalid answer), retries timeouts, 429 and 5xx (3 attempts),
  retries an invalid answer once, and adds one `llm_calls` row (flushed; the caller commits). It raises `LlmUnavailable` (reason
  `ai_timeout`) or `LlmInvalidOutput` (`ai_invalid`). `analyze_request` builds the input (latest
  message up to 8,000 characters, quoted history cut, up to 3 earlier thread messages, no
  sender name or address) and runs the checks in `analysis.py`. Tools are `strict`: the API
  rejects a type list with an enum (write nullable enums as `anyOf`, see `_nullable`), every
  object needs `additionalProperties: false` and all properties required
  (`test_tool_schemas_are_valid_for_strict_tool_use`). The mocks never send the schema, so
  only a live run catches a schema the API refuses.
- `analysis.py`: the tool output schema and the checks after the call: values not in the email
  are removed (grounding), dates are read day first and `03/04` is flagged ambiguous, plates go
  through Directory's normalise and format check, missing fields are what the type needs
  and the email lacks: `REQUIRED_FIELDS`, plus the model's list for those fields only (the
  model also lists fields the type never needs). The vehicle owner and the brand and model (US-06) are grounded like
  the notice number. `FIELDS` is in the order of BeBee's monthly parking list template.
- Required details (US-06): `REQUIRED_FIELDS` per type (New space: owner, plate, car or
  scooter, start date; Change vehicle: plate, start date; CONFIRM with BeBee). The owner's
  email and the brand and model are read when given but never asked for (DC-41, 18 Dec
  2026), nor by the Adjust new-vehicle and #97 same-vehicle questions; staff screens do not
  block on them. `missing_required` is what a
  question asks for: only the type's fields, never the model's extras. `start_date_too_soon`
  flags a registration starting tomorrow or earlier for staff; the date is never moved.
- Labelling (`labelling.py`) also reads a customer reply on a labelled request again
  (trigger `reply`), so the language, summary and details follow the latest email. The
  details are merged (`analysis.merge`): the reply's values win, earlier values stay for
  anything the reply leaves out, missing fields are worked out again.
- Drafts (US-04): `drafting.py` drafts after `RequestLabelled` and moves the request to
  `ai_draft_ready`; staff can draft again or switch the language, and the old draft stays as
  `replaced`. `replies.reply_language`: `vi` stays `vi`, anything but `vi`/`en` gets `en` and
  the note `language_not_supported`. `llm.draft_reply` gets placeholder names only (no values,
  names or addresses); the model writes `{{plate}}` and so on, and code fills the values from
  data (`replies.facts_for`, `format_date`, `format_vnd`). A digit outside a placeholder or an
  unknown placeholder fails validation. Instructions are keys in `replies.INSTRUCTIONS`.
- Missing details (US-06): `replies.instruction_for` picks `ask_missing_details` (all
  missing template details in one email), or `ask_remaining_details` (shorter) once the
  request has been in `needs_info`. Code writes the list in the reply language
  (`replies.missing_details`) as `{{missing_details}}`, which the draft must contain.
  `drafting.mark_details_requested` (`POST /requests/{id}/details-requested`) moves an ask
  draft's request to `needs_info`; sending (US-17) will call it. A reply reopens the
  request (ingest), is read again, and `RequestDetailsUpdated(source="reply")` drafts again
  (trigger `reply`) and re-runs the free-space check. `RequestRead.details_required` and
  `details_missing` are the checklist on the request.
- Free-space check (US-05): `availability.py` runs after `RequestLabelled` (New space only)
  and `RequestDetailsUpdated` (a reply or relabel read the details again), calls
  `parking.service.check_availability` for the vehicle type from the start date, and stores
  the snapshot (free count, up to 10 candidates, time) in `request_availability_checks`;
  staff can check again (`POST /requests/{id}/availability`). Without a vehicle type no
  check runs: the draft asks for it with the other missing details (US-06) and
  `RequestRead.availability_pending` is `vehicle_type`. Without a readable start date it uses
  `parking.service.earliest_start_date`. Spaces held for a waitlist offer (US-09) are
  Parking's to exclude.
- Lease limit (DC-46): a company may hold only the spaces its lease allows per type
  (`car_space_limit`, `scooter_space_limit` in Directory). `parking.company_space_use` is
  that limit and the most the company holds from the start date, counted as Parking counts
  it when it refuses an allocation. The draft says the lease is full (or how many more fit)
  instead of offering the building's free spaces; a company with no room is not put on the
  waitlist; the approval screen blocks with a `space_limit` check; `AvailabilityCheckRead`
  carries `space_limit` and `space_used`, worked out when the request is read.
- Bicycles take a scooter space, count toward the scooter limit and queue, and cost the scooter
  rate. The model answers `bicycle` (`analyze_request.v8`); code stores `vehicle_type: scooter`
  with `bicycle: true` and never asks for a plate. `with_bicycle_references` puts Directory's
  reference (`BIKE-3F9A2C`, worked out from the request) in `plate`, so approval, waitlist and
  cards tell bicycles apart as they do plates; it is not shown to the customer. A "bike" with a
  real plate is a scooter. The reply adds `replies.BICYCLE_NOTE` beside the price or lease limit.
- Several vehicles in one email ("3 motorbikes and 2 cars"): `analyze_request.v3` returns
  `vehicle_counts` (type, count, the words), grounded by `analysis._vehicle_counts` (words in
  the email, digits equal to the count, one per type) into `Extracted.vehicle_counts`.
  `analysis.requested_vehicles` is (type, count) per type, or one of `vehicle_type`; with
  counts the type is not missing even when `vehicle_type` is null. The check stores one row
  per type; `RequestRead.availability_checks` is the newest per type with
  `requested_count`. The waitlist (US-08) is joined only for one vehicle; several are left
  to staff.
- Each vehicle's details (DC-41): `analyze_request.v4` returns `vehicles` (owner, plate,
  model, type per vehicle) when the email gives several. `analysis._arrange` keeps one
  vehicle in the single fields and lists two or more in `Extracted.vehicles` (single owner,
  plate and model then empty), adding empty vehicles up to the counts (at most
  `MAX_LISTED_VEHICLES`), each with its own `missing_fields`; a request field is missing
  when any vehicle lacks it. `duplicate_plates`: a plate written for two vehicles. A reply
  merges vehicle by vehicle in order, but a vehicle of another type fills the next one of
  its own type (a scooter never overwrites the car); a reply about one of several vehicles
  fills it by type. Counts merge per type: a type the reply does not name keeps its count.
  A reply giving other vehicles than asked (one missing or more) sets `count_check`, and
  the draft asks the customer to confirm the number, once. The draft's
  `{{missing_details}}` is `replies.questions`: the number to confirm, a line per vehicle
  ("Xe số 2: Số xe", with the type when cars and scooters are mixed: "Xe số 1 (ô tô)"), the
  duplicate plate, the request's other gaps, and a start date to confirm;
  `analysis.needs_asking` decides the ask.
- Approve all (DC-41, `approval_all.py`): a request with `Extracted.vehicles` is approved
  on one screen (`POST /requests/{id}/approval-all` reads with staff's choices per line;
  `POST /requests/{id}/approve-all` approves). One start date; each line is
  `approval.proposal(vehicle_index=...)`, with the spaces and cards other lines take kept
  out of its defaults (`taken_spaces`, `taken_cards`, `parking.next_card_codes`). A line's
  choice is a `zone_id` (DC-98); the spaces code takes in the zones staff picked are worked
  out first and kept out of the other lines. The lease
  check counts every vehicle together. Approving creates every allocation in one
  transaction (all or none, `approval._allocate`), then sends one confirmation
  (`templates.allocations_confirmation`) and closes the request as Sent; lines already
  approved are kept (retry after a failed send). A vehicle is approved when an allocation
  from the request holds its plate. A plate written twice blocks. A line the email gave no
  plate for (`ApprovalLine.removable`: "3 cars", plates for two) can be taken off
  (`removed` on both calls, one line kept at least): no space or card, left out of the lease
  check and the confirmation, not waiting, so the request closes as Sent; audit
  `remove_vehicle_lines`. A line with no space it could take now (`ApprovalLine.can_wait`:
  no type yet, or every free space of its type is on another line; only with another open
  line) can be left for later (`later` on the read call; the approve call simply leaves
  it out). The others are approved, the confirmation adds `templates.waiting_text` (vi/en:
  the rest is not confirmed yet), and the request stays Needs review. A line left for
  later that has a space again is put back. Each line uses the space held for its own
  waitlist entry (`request_waitlist.entry_for_vehicle`, DC-81), and approving takes only the
  approved vehicles' entries off the queue (`approval.leave_waitlist`). After a part
  approval the vehicles left for later keep their entries, or join their type's queue at
  the request's time (`approval_all._queue_waiting` → `request_waitlist.sync`, audit
  `join_waitlist` reason `left_for_later`); lines taken off do not. Not queued when the
  lease is full after the approval.
- A part of a month ("giữa tháng sau", "early next month", "cuối tháng 12") is read by code
  (`analysis._month_part`): early the 1st, mid the 15th, late the last day, `source`
  `period`; the draft asks the customer to confirm it until an exact date comes.
- Dates that read two ways (`03/04/2027`): a reading already past is dropped (`01/12/2026`
  in late 2026 is 1 December). Still two readings: the draft asks the customer to confirm
  the date as day/month/year (`analysis.ambiguous_start`, `replies.questions`), and
  approval is blocked
  (`start_date_ambiguous`) until the customer answers or staff pick the date. Every ask
  about the start date says dd/mm/yyyy, so a reply after one is read day first
  (`analysis.day_first`, in `merge`) and not asked again. `DateValue.problem`: `invalid`
  (no such day, "31/02/2027") or `past` (also when both readings are past: read day
  first); the draft tells the customer and asks for the date again
  (`analysis.start_problem`), and the past date is not offered as `{{start_date}}`.
- Greeting (`greeting.py`): the AI and the templates write "Dear Customer," / "Kính gửi
  Quý khách,"; code makes it "Dear <sender name> - <company>,", so the name never goes into
  a prompt. The name is the From display name of the request's latest inbound email (one
  address may be shared by several people), else the member's full name; the company is the
  matched member's. Done when a draft is stored, on the approval screens and
  offer preview, and in `outbound.send_reply` for every customer reply (templates too). A
  sender who is not a member, or a greeting staff wrote themselves, is left as it is.
  Previews show the same greeting: the Change vehicle refusal and question replies
  (`vehicle_change._greeted`), and `RequestRead.greeting_name` for the staff app to put in
  Parking's confirmations (`frontend/src/lib/greeting.ts`).
- Attachments (US-32 #99, `attachment_files.py`, `attachments.py`): metadata is in
  `request_messages.attachments`. A customer email's PNG, JPEG, CSV, Excel (.xlsx) or PDF
  file gets a pending `attachment_scans` row at ingest (`attachment_files.add_pending`, the
  same transaction; at most `MAX_FILES` 5 per email, the rest `too_many_files`). The worker
  (`attachments.register`, subscribed before labelling, Gmail only) downloads each file
  (`ChannelAdapter.fetch_attachment`, Gmail `messages.attachments.get`; never stored) and
  lists every vehicle: owner name, plate, start date, brand, and car or scooter when the
  file says. CSV and .xlsx are read by code (header found by its text, English and
  Vietnamese, the monthly list's tick columns, total rows skipped); images and PDFs by the
  AI (`llm.read_attachment`, prompt `read_attachment.v1`, tool `record_attachment`, model
  `LLM_MODEL_READ_ATTACHMENT` or `LLM_MODEL`, timeout
  `LLM_TIMEOUT_READ_ATTACHMENT_SECONDS`; the file only, no email text). Code checks every
  row (`check_row`: Directory's plate format, dates day first, `date_past`,
  `date_invalid`). `.xls`, files with a password, damaged files and files over 10 MB are
  `unreadable`; a failed download or AI call stays `pending` and is tried again
  (`run_worker`, 3 attempts in a day), then `failed`. A scan with rows is `found`, and code
  puts the rows in the details without staff (`attachments.apply_scans`, decided by
  `system`, audit `attachment_used`; decided 22 Dec 2026) once the request has a
  type: straight after the scan (`RequestDetailsUpdated(source="attachment")`, so the
  free-space check and the draft follow) or in `labelling.label_request`. The rows merge
  like a reply (`analysis.check` then `analysis.merge`: what the file gives wins, the
  earliest start date, owners from Directory). A row whose plate is not Vietnamese format
  or whose start date is not a real day is still added; the reply asks the customer to check
  it (`attachment_files.flagged_rows`, `replies.file_row_line`: file name, row number, the
  values as written), only for the files of the email it answers. Once a file's rows are in
  the details, the draft is written from a summary code makes from them
  (`attachment_files.used_files`, `replies.details_summary`), not the email's ("see the
  attached list"), so the reply reads as it does for an email giving the vehicles in its
  text; the staff app still shows the email's summary. Approving stays with staff. A scan with
  nothing to use raises `AttachmentsSettled`. While a scan is pending (up to `SCAN_WAIT`
  30 min), or found rows wait for a type, no automatic draft is written
  (`attachment_files.holds_reply`, checked in `drafting.draft_request`), so the reply does
  not ask for what the file gives; `drafting.draft_after_files` writes it once they
  settle, only if the latest customer email has no draft yet. `RequestRead.attachment_scans`
  is read by the staff app only for its notice naming the files not used (other types,
  unreadable, failed; open in Gmail); `ai_pending` `scanning` while a scan holds the draft. Logs carry ids,
  kinds and codes only.
- (Not since DC-41's one reply: the paragraph is no longer put in a draft; the check and the
  waitlist join still run.) The draft tells the customer about free spaces (New space with a known type): drafting
  asks Parking itself (`availability.free_spaces`, reads only, so the order of the
  handlers does not matter), code writes `replies.availability_sentence` (enough or not per
  type; the free count only when short; ends with "staff confirm") as `{{free_spaces}}`.
  The model only places it (`replies.task_for`): right after confirming what was asked,
  before any question; validation refuses it after `{{missing_details}}` or twice. The AI
  never states it.
- Waitlist (US-08 #49, one entry per vehicle DC-81): the check runs
  `request_waitlist.sync` in the same transaction. Per type, the vehicles still without a
  space (`waiting_vehicles`: the email's vehicles less those an allocation from the request
  holds) beyond the free count join its queue (`parking.join_waitlist` with
  `request_vehicle`, the entry's number in the request), at the request's time (its first
  entry's `queued_at`, a microsecond per number), within the lease room; each entry is
  linked in `request_waitlist_entries` (also an entry the customer was already on from
  another request). Entries pair with vehicles by plate, then in order (`pair`). An entry
  with no vehicle left (a reply drops one, or changes its type) is withdrawn
  (`VEHICLE_DROPPED_REASON`, `TYPE_CHANGED_REASON`), a held space last; a freed space never
  takes an entry out. Not for a type whose entry staff removed, the customer declined or
  let expire, or that another request's approval took (staff decide); DC-80's
  `SEVERAL_VEHICLES_REASON` withdrawals join again. Skipped without a member.
  `WaitlistJoined` (raised whenever the request has an entry in the queue) then runs
  `waitlist.notify`: the fixed "you are #N" email (`service.waitlist_email`; with several
  vehicles waiting `templates.waitlist_positions`, each one's place) as a reply
  in the request's thread, and an English staff notice (to the staff
  recipient list through `notifications.notify`, US-16). One email to the customer, not
  two: an automatic draft joins the queue itself (`availability.waitlist_for_draft`,
  committed before the AI call) and its `{{free_spaces}}` paragraph carries the place
  (`replies.availability_sentence(waitlist_position=)`, stored on
  `reply_drafts.waitlist_position`, 0031); the fixed email is then skipped (customer
  status `in_reply`) when that draft was sent, or is current with `AUTO_SEND_AI_REPLIES`
  on (one vehicle only). With it off the fixed email still goes out at once. One key per
  request and newest queued entry (`waitlist-joined:<request>[:<entry>]`,
  `waitlist-staff:`; no entry part while the newest is the request's first link), so a
  repeat never sends twice and a vehicle joining later sends both again with every place;
  the status is left as it is. `waitlist.run_worker` retries failed sends for two days
  (until #21). `RequestRead.waitlist` is the list of linked entries with their positions.
  Approval (US-07) takes the approved vehicle's own entry off the queue (`allocated`). The
  DC-80 staff notice (`waitlist_several`) is no longer sent; the event type stays for old
  rows.
- Change vehicle (US-10 #51): `vehicle_change.propose` (`GET /requests/{id}/vehicle-change`)
  builds the proposal from the request's checked details, on request and never stored: new
  plate looked up in Directory (or the vehicle to create), the holder's space (staff choose
  with `allocation_id` when there are several), `check_permission`, and Parking's
  `preview_vehicle_change`; `steps` lists what is left. Staff approve and send in one step
  (#94, as New space does, US-07): `vehicle_change.approve_and_send`
  (`POST /requests/{id}/vehicle-change/approve`) checks the space is one this request's
  proposal offers, saves Parking's `change_vehicle` with `source_request_id`, then (before
  DC-41's one reply; now it closes the request and sends nothing) sent the confirmation
  staff checked through `replying.send_staff_reply` (outcome `sent` by default,
  one email per `idempotency_key`). A failed send keeps the change and returns `sent: false`
  with `send_error`; approving again with the same key changes nothing twice and sends once.
  The confirmation is Parking's `vehicle_change_draft`, built by code and shown before
  approving (`preview_vehicle_change(...).drafts`), never written by the AI. The review page
  approves each vehicle through Parking, then sends one reply with every confirmation.
  A change from the admin portal (no request) sends nothing.
- Adjust space and Cancel space (US-11, US-12, #96; since DC-41 "Approve" saves and calls
  `close-approved`, no email) sent the same way on the review page:
  "Approve and send reply" saves each vehicle through Parking (`swap`, `cancel`, which return
  the confirmation drafts, written by code), then sends one reply with every confirmation in
  the language staff pick beside the button ("Reply in", the request's language by default:
  `vi`, else `en`; all three change tabs) through `POST /requests/{id}/reply` (outcome
  `sent`, one key per send). A failed send keeps the changes and shows the confirmation,
  editable, with the language choice (switching writes it again) and "Send reply" (same
  key, so it sends once). Parking's confirmations start with the generic greeting, so the
  send greets the sender, not the vehicle's owner (named in the text); with several
  vehicles the page keeps one greeting and one sign-off around each one's text. Joining or
  leaving the waitlist
  from the Adjust panel sends nothing (staff reply as before), nor does the admin portal.
  A new plate not in Directory is for the owner the email names (`owner_email`, else the
  full name), when that is an active member of the sender's company: their space, and the
  vehicle to create under them (#85). The permission is checked on the vehicle now on that
  space (CONFIRM #44): an administrator may, a member may not. A named owner who is not
  such a member is an `owner_unknown` step (ask the customer), never the sender's space.
  An administrator naming a colleague's vehicle when that colleague has no space gets a
  `blocked` step saying it would be a transfer (DC-84). Approving does not change the
  request's status; the change records the request instead (DC-88): `change_vehicle` saves
  `source_request_id` on the vehicle history row, and the proposal's `done_changes`
  (`parking.list_request_vehicle_changes`) lists what was approved from this request (space,
  old and new vehicle, card action, date, who, when). The staff app shows those as done; a
  change made in the admin portal or from another request is never listed.
  A refused change (#95) carries `refusal`: the first reason the customer must hear
  (`not_in_company` from the permission check, `not_allowed`, `not_holders_vehicle` from the
  DC-84 transfer step or Parking's `other_owner`, `other_type` from Parking's `blocked_code`)
  and a reply in both languages from `vehicle_refusal.py`, the customer's first. It names
  only the customer's plate and space, never the other member or company (PDPL). Staff's
  own blocks (a date, card stock, a vehicle on another space) are not a refusal. The review
  page reads the proposal for the space staff picked (one vehicle only): its red steps block
  Approve, and "Refuse and send reply" sends the edited reply (`/reply`, outcome `sent`).
  A vehicle in Directory never moves to someone else's space (#97, decided 2026-12-11),
  whoever asks, an administrator included: when the newest email that names spaces names
  only spaces of the sender's company that are not the holder's (by number or by the plate
  on them, `vehicle_questions.written_vehicles`), or staff pick such a space, the proposal
  is a `blocked` step with the `not_holders_vehicle` refusal naming that space, never
  `same_vehicle`. `approve_and_send` refuses any proposal that carries a refusal.
  When the "new" plate is the vehicle on the holder's space now (`same_vehicle`) and this
  request has no change of its own (`done_changes` empty), the proposal carries `question`
  (#97): a reply by code, both languages, customer's first, that says so and asks for the
  new vehicle's plate, brand and model (`vehicle_refusal.same_vehicle_drafts`). The review
  page's "Ask and send reply" sends it with outcome `waiting_for_reply`; the box shows only
  while the request needs staff, and a note replaces it after.
- Which vehicle a change is about (`vehicle_questions.py`, DC-51): the plates parked now and
  the space numbers (#87: "C1-02", "c1 02" or "C102"; a number with no letter is not looked
  for) in the emails, else an owner's name, else, for a sender who is a member (not an
  administrator) with exactly one space, that space, but only when the emails name no one
  (DC-84). Otherwise the reply asks for the current plate (never the space number since
  DC-98: code numbers the spaces, so customers rarely know theirs), and the
  owner's name only when no one at the company holds two spaces (`which_vehicle`). The Change
  vehicle proposal uses the same matching to pick one of the holder's spaces.
  Cancel and Adjust space: a plate of the company's that
  is in Directory but holds no space (DC-53, `named_without_space`) is told instead ("no
  space for 59G2-129.97, send the plate that holds it"), and such an email names a
  vehicle, so the sender's own space is not assumed.
  `RequestRead.member_role` gives the staff app the sender's role for the same rule
  (`vehicle-match.ts`).
- Staff replies (US-17 #58, `replying.py`): `send_staff_reply` (`POST /requests/{id}/reply`)
  sends the text staff wrote or edited to the sender of the latest customer email, in the same
  thread, through `outbound.send_reply` (one email per idempotency key; the editor makes one
  key). After a send the request moves to `waiting_for_reply` (default), `sent` (final), or
  `needs_info` when the draft asked for details. The draft is marked `sent` and
  `outbound_messages.reply_draft_id` links it (migration 0017); `MessageRead` shows `sent_by`
  and `edited_from_draft`. A failed send changes nothing. The API gets the mailbox client from
  `router._mailboxes` (Gmail when configured; tests set `app.state.mailboxes`).
  `handle_manually` closes a request with a required note (`handled_note`).
- Automatic replies (DC-41, `auto_reply.py`): an automatic draft (trigger `auto` or `reply`)
  raises `DraftWritten` after commit; the worker sends it with `replying.send_staff_reply`
  (actor `system`, key `ai-reply:<draft id>`), with the fixed notice
  `templates.AI_NOTICE` (en, vi) added by code under the text. An ask draft moves the
  request to `needs_info`; any other to `needs_review`, so it stays with staff until they
  approve the allocation (or the other change). Only while the request is `ai_draft_ready`, the draft
  answers the latest customer email, and no reply to that email was sent yet. Staff drafts
  (draft again, switch language) are staff's to send. A failed send leaves the draft for
  staff; `run_worker` retries it for two days (5 attempts). `AUTO_SEND_AI_REPLIES=false`
  turns it off.
- Reply tone and layout (DC-71, US-25): prompt `draft_reply.v3` (formal, the reply goes
  straight to the customer, one point per paragraph, no line breaks inside a sentence). No
  request number in customer emails: `{{request_number}}` is not a placeholder.
  `{{vehicle_model}}` is (the brand and model, not personal data). `ReplyView.spaces_asked`
  (`one`, `several`, `unknown`, by code) tells the model "space" or "spaces"; code
  paragraphs (`availability_sentence`, `holds.details`, the hold templates) pick it from the
  counts. Missing details are "Label: what to send" lines (`MISSING_DETAIL_HINTS`), an empty
  line between them. Emails are written in light markup (`rich_text.py`): an empty line
  between paragraphs, `- ` list lines, `**bold**` for the main point (free space or not,
  monthly total, first month, end of a hold) and `*italic*` for notes (release warning, AI
  notice). `adapters/gmail.build_reply_raw` sends a text/plain part (marks removed) and a
  text/html part, and joins a line broken mid-sentence; the staff app shows the marks as
  bold and italic (`frontend/src/features/requests/rich-text.tsx`).
- Hold until confirmed (US-24 #70, `holds.py`, `working_hours.py`; since DC-41's one reply
  the hold is confirmed by code when placed, the text is staff reviewing, price and card time,
  the request goes to `needs_review`; the rest applies to holds placed before): an automatic draft
  (with `AUTO_SEND_AI_REPLIES` on) for a New space request with every detail, free spaces
  and lease room for every vehicle, and a billing rate card for the fee, holds one space per
  vehicle in Parking (`parking.hold_spaces_for_request`, in the draft's transaction) and is
  the `confirm_hold` instruction with `{{hold_details}}` (code: spaces, monthly fee + VAT
  from `billing.list_rate_cards`, the half first month, 8 working hours and the end time,
  confirm or be released). Sent, the request is `space_held` (Waiting on customer; status
  and `requests.hold_answer*` in 0029). Working hours: Vietnam time, Mon-Fri 08-12 and
  13-17, `working_hours.DAYS_OFF` (Vietnamese holidays, CONFIRM with BeBee each year). The
  customer's reply is read once per email by `llm.read_hold_answer` (`confirm`, `decline`,
  `unclear`; drafting reads it first, a `RequestMessageAdded` listener too); `confirm`
  confirms the hold in Parking, and the next draft is `hold_confirmed`. Staff `POST
  /requests/{id}/hold/confirm` and `/hold/release` (reason). Approval (one and all) is
  blocked (`hold_not_confirmed`) until confirmed, proposes the held spaces, and releases
  unused ones once every vehicle is approved. Closing the request (`handle_manually`)
  releases its held spaces, confirmed or not; the staff app has no Release spaces
  button once the customer confirmed, and Customer confirmed opens Approve allocation. `run_worker`: a friendly reminder 4 working
  hours before the end (`hold-reminder:`), Parking's `expire_holds` at the end, then
  `templates.hold_released` (`hold-released:`) and `closed_no_reply` if still `space_held`.
- Customer withdraws (US-31 #91, `withdrawal.py`): `analyze_request.v6` returns
  `withdrawn` (the latest email takes back what the thread asked for: "không cần nữa",
  "please cancel my request"); `llm.analyze_request` drops it without a thread, so a first
  email that says "cancel" stays `cancel_space`. It follows the latest email
  (`Extracted.withdrawn`, not kept by `merge`). A hold `decline` (US-24) while spaces are
  held counts too (`service.customer_withdrew`, `RequestRead.withdrawn`, open requests
  only). On a Cancel space request, asking to cancel is the request itself (`analyze_request.v7`):
  only keeping the space after all is a withdrawal, and code drops `withdrawn` when the reply
  gives the date the space stops (`llm.analyze_request`). Drafting writes no automatic draft for it and moves it to `needs_review` (history
  reason `customer_withdrew`); staff may still draft by hand. Staff "Close as withdrawn"
  (`POST /requests/{id}/withdraw`, `close_withdrawn`; `GET` the same path,
  `preview_withdrawn`, gives the email as sent for the confirm dialog) sends `templates.request_withdrawn`
  (thank you, closed, email the mailbox — the request's channel account address — to ask
  again; key `withdrawn:<request>:<message>`), then in one transaction releases held spaces
  (`declined`), takes the request's entries off the waitlist
  (`request_waitlist.leave_all`, reason `CUSTOMER_WITHDREW_REASON`, not automatic: a
  request that asks again is left to staff; an entry another request links stays) and
  closes it (`closed`, `status_reason` `customer_withdrew`, audit `close_withdrawn`). A
  failed send changes nothing; a closed request is refused.
- Vehicle owner (DC-41, `analyze_request.v5`): the AI reads the owner's email
  (`owner_email`, grounded, lower case) and `owner_is_sender` (the email says the vehicle is
  the sender's own: "for me", "my car", "xe của tôi"), per vehicle too. New space needs the
  owner's name unless `owner_is_sender`; the draft asks for it. The email is not asked for
  (DC-41, 18 Dec 2026; `replies._owner_email_line` stays for an ask that lists it). A named
  owner without an email is looked up by full name (DC-82, `owners.fill_from_directory`,
  after labelling and each reply merge, `directory.service.find_member_by_name`): when
  exactly one active member of the requesting company has the name (case, spacing and
  accents aside; the accented name wins), code fills in their email, so the draft does
  not ask for it; none or two such members leave it asked for. A plate that is already an
  active vehicle of the requesting company takes its brand and model from Directory there
  too (DC-84), so the draft does not ask for them. A reply that corrects the plate and
  gives no model drops the earlier model (`analysis.merge`), which belonged to the old
  plate. The
  owner check's text starts with "Owner:" and names who is meant. On approval
  `approval.owner_of` finds the owner: the active member of the requesting company with
  that email (an email wins over "for me" and over the name; an email no member has falls
  back to the name), else the one member with the owner's name (a member staff added after
  the email was read too), else the sender when it is their own vehicle, else none. A
  named owner not found asks staff to add them in Directory, never for the email. A new vehicle is added for that member, never for the sender by default; the
  `owner` check blocks approving when the owner is unknown, not a member, or in another
  company, and notes a registered vehicle whose Directory owner differs. `_allocate` works
  the owner out again from the request, never from the screen. Change vehicle keeps the
  space holder as the new vehicle's owner. `ApprovalProposal.owner_name`/`owner_email` is
  whose the vehicle is (Directory's owner of the vehicle picked, or the known owner of a new
  one; None while unknown): the screens show the name on an Owner line, and both
  confirmations write it (`templates.owner_text`, "Vehicle owner" / "Chủ xe"), the name
  only (DC-41: no screen or confirmation shows the owner's email).
- Approve allocation (US-07 #48, `approval.py`): starts on Service requests from a New space
  request ("Review and approve", page `/requests/approve?request=`). `GET
  /requests/{id}/approval` is the screen, worked out by code: the company's vehicle matched by
  the plate in the email, the start date (or the earliest a card can be ready), the first free
  space from Parking, the next card in stock, the checks and the confirmation
  (`templates.allocation_confirmation`, English and Vietnamese, with space, start date, card
  code and first-month fee basis). Query values carry staff's choices. `POST
  /requests/{id}/approve` creates the allocation through `parking.service.create_allocation`
  (`commit=False`, `source_request_id`, the card code staff entered), records the
  `approve_allocation` audit entry and commits, then (before DC-41's one reply) sent the
  confirmation with `replying.send_staff_reply` (outcome `sent`); now it closes the request
  with `replying.close_approved` and sends nothing. A failed send keeps the allocation (`sent`
  false); approving again sends only the reply. Once approved, the screen shows the saved
  allocation, not a new proposal. `RequestRead.allocations` lists what was approved.
  DC-98: staff pick a zone, never a space (`?zone_id=`, none for any zone; a zone of another
  type or deleted counts as none). The proposal returns `zones` (`parking.free_space_counts`:
  each zone of the type with its free count), `zone_id` and `space` (the `SpaceCandidate`
  code took with `parking.first_free_space`, the held space first), and `space_id`, which
  the approve call sends back unchanged so the reply names the space that is saved; a space
  taken meanwhile is refused by Parking (409). A picked zone with nothing free while others
  have space gives the `zone_full` block. `spaces` and `space_taken` are gone.
  US-09 (#50): when Parking holds a space for the request's waitlist entry
  (`parking.get_entry_hold`), the screen checks availability `for_entry_id` that entry,
  proposes the held space and adds the "held" check. Approving it converts the hold in
  `create_allocation`.
  #72: `GET /requests/{id}/offer-email?vehicle_type=` (`offers.preview_offered`) returns
  the "space held for you" email an offer would send now (same template, language and
  deadline as `notify_offered`), for the Waitlist page's confirmation. Saves nothing.
- Stale reminders (US-18 #59, `reminders.py`): a request with staff (group `needs_staff`,
  stalls included) and no staff action for the set time gets a staff email; the same
  time after it a second and last one, and the request is Overdue (`reminder_count` 2,
  `service.is_overdue`, `list_requests(overdue=)`, `RequestCount.overdue`). The clock is
  `waiting_on_staff_since`: set on arrival and when the request comes back to staff
  (`set_request_status`), restarted by `service.record_staff_action` (reply, Gmail reply,
  approve, relabel, handle manually, staff sender match), cleared while waiting on the
  customer or closed. Customer follow-ups never move it. Times per tenant and type
  (`GET/PUT /requests/reminder-settings`, `default` row, code defaults 4 h + 4 h, CONFIRM
  with BeBee), calendar time with a quiet period at night (`REMINDER_QUIET_*`). The send
  key is request + wait start + reminder number, so no repeat sends twice. Runs on a worker
  thread (`run_worker`) until #21; `remind_tenant` is the per-tenant task. Mail goes to
  `notifications.recipients_for` (US-16). New staff action: call `record_staff_action`.
- Staff emails (US-16 #57, `notifications.py`): English, one per event, each a
  `staff_notifications` row (key, subject, body, recipients, `outbound_messages` row) sent
  through `outbound.send_new`. Needs staff: a request stalled on arrival (`no_text`,
  `unknown_sender`) at once, or after `RequestNotLabelled` ("Not labelled"), naming the
  stall and reason (`notify_new_request` sends nothing for a request not in a stall). Key
  per request (`staff-new-request:`), so a fixed stall sends nothing more. An ordinary new
  request and customer follow-ups send no email (DC-57: they crowded the mailbox; Service
  requests refreshes by itself); `follow_up` and `staff-follow-up:` stay for old rows and
  threads. Number, type, company, status, summary (customer's language plus `summary_en`)
  and link only; never the sender's address.
  Recipients: `staff_notification_recipients` per tenant (`GET/PUT
  /requests/staff-recipients`, Admin > Settings > Staff notifications), read at each send;
  none active: the parking mailbox. `run_worker` (until #21) retries `pending` rows for two
  days (5 attempts, then `failed`) and emails a stalled request from the last hour whose
  handler never ran. New event (offer ready, dispute): add it to `EVENT_TYPES` with its own key.
  A reply in a staff email's thread (staff answering a notification) is ignored at ingest
  (`reply_to_staff_email`): the thread's `outbound_messages` row has a key in
  `service.STAFF_EMAIL_KEYS`. Customer notices (US-20) use other keys, so a reply to one is
  still a request. A new kind of staff email: add its key prefix there.
- Emails sent without staff review use the fixed templates in `templates.py`, reached through
  `service.waitlist_email` (US-08), `service.space_held_email` (US-09) and `holds.py` (US-24
  reminder and release), except the automatic AI reply (DC-41, `auto_reply.py`). The
  closing email for a withdrawn request (US-31) is a fixed template too, sent when staff
  close it.
- Sending (#41): `outbound.send_reply` (US-17) and `outbound.send_new` (US-16, US-20) send
  one email per idempotency key (`outbound_messages`). The key is claimed and committed
  before the provider call; `sent` is final, `failed` may be sent again, `unknown` (answer
  lost) and a `sending` row older than `STALE_SENDING` are first looked up with
  `adapter.find_sent` (by the `X-Parking-Send-Key` header) and only sent when not found. A
  reply goes to the answered message's sender only, in its thread, and is stored as `out`
  with `sent_by` and `outbound_message_id`; the poller's dedupe key discards it later.
  `send_new` adds `X-Parking-Platform: notice`, so it never becomes a request. Status
  changes after a send are the caller's (US-17). The adapter raises `SendError` (not sent),
  `SendRateLimited` or `SendOutcomeUnknown`. `adapters/gmail.build_reply_raw` builds the
  UTF-8 MIME message (NFC, quoted-printable, thread headers). The signed-in Gmail HTTP
  client (`GmailApi`) is not built yet; `FakeMailbox` implements sending for tests.
- Catch-up (`catch_up.py`, until #21): only the worker has the AI handlers, so an event
  raised in the API (a sender matched from the Directory, "Ask the AI again") reached no
  handler and the request waited in `new`. Each `channel_poll_interval_seconds` the worker
  labels matched `new` requests with no type, and checks and drafts labelled `new` ones
  with no draft at all, once they have not moved for `GRACE` (2 min); at most `BATCH` per
  tenant, none older than `MAX_AGE`. A failed label or draft is a stall or a failed row and
  is never picked again. `service.ai_pending` (`reading`, `drafting`) on `RequestRead` and
  `RequestListItem` is the "AI checking" chip and row; the staff app checks back meanwhile.
- Prompts are versioned files in `prompts/`; a change to one is a new version
  (`analyze_request.v2.md`) and `ANALYZE_PROMPT_VERSION` (or `DRAFT_PROMPT_VERSION`).
- `MOCK_LLM=1` uses the rule-based `mock_llm.MockTransport`; tests use `FixedTransport`.

## Calls

- `directory.service` and `parking.service` through public services and schemas only.

## Rules

- The AI returns suggestions only. It never writes data and never calls a write service; code
  applies a change after staff approve it. Its reply text is sent without review
  (`auto_reply.py`, DC-41); the values in it are still filled by code.
- Money and dates in a reply are calculated in code and passed in, never produced by the AI.
- Customer-facing replies exist in English and Vietnamese.
- Keep personal data out of prompts and logs beyond what the feature needs (PDPL). No secrets in
  prompts.
- `tenant_id` on every table and query; row-level security on every table except
  `channel_accounts` (the poller reads it to find the tenant).
- A message joins a request only if its thread is known and it is a reply; otherwise it is a
  new request. Automatic replies are stored in `inbound_ignored`, never as requests.
- Events (`events.py`) are published after commit, in process until the job queue (#21).

## Test

`uv run --locked pytest tests/modules/channels` from `backend/`.

AI test set: `tests/ai/cases.jsonl` (one JSON case per line, fictional or masked data only).
`uv run --locked python tests/ai/run.py --mock` checks the runner and the code checks (also
run by pytest); `--live` makes real calls (needs `ANTHROPIC_API_KEY`, costs a few cents) and
fails below the thresholds or `baseline.json`. Raise the baseline with `--update-baseline` in
the pull request that changes the prompt, model or checks, with the report attached. The live
run also runs in CI (`.github/workflows/ai-test-set.yml`): on pull requests touching
`llm.py`, `analysis.py`, the prompts or the cases, nightly, and by hand; it needs the
`ANTHROPIC_API_KEY` repository secret and is skipped without it.
