# Module: channels

Owner: Bao. Requests, mailbox and the AI agent (#38, #41). US-01 (#42) is in: every email to
the parking mailbox becomes one request. `llm.py` and the AI test set (#41) are in; labelling
(US-03 #44), reply drafts in the customer's language (US-04 #45) and the free-space check
(US-05 #46) run after ingest.

## Owns

- Incoming requests (for example email to the parking mailbox) and the AI agent that reads them.
  Tables: `channel_accounts`, `requests`, `request_messages`, `request_status_history`,
  `channel_poll_state`, `inbound_ignored` (migration 0006), `llm_calls` (0010),
  `request_ai_results`, `label_corrections` (0011), `reply_drafts` (0012),
  `request_availability_checks` (0013).
- Adapters in `adapters/` turn provider messages into the channel-neutral `ChannelMessage`;
  provider-only fields go in `channel_data`, never in shared columns. Gmail parsing is in; the
  real Gmail client and sign-in are not (#41).
- `poller.poll_account` reads one account; `service.ingest` stores one message. Dedupe key is
  `(channel_account_id, external_message_id)`; the cursor is saved after each batch.
- `llm.py` is the only module that imports `anthropic`. `call_structured` makes one call with a
  forced tool, retries timeouts, 429 and 5xx (3 attempts), retries an invalid answer once, and
  adds one `llm_calls` row (flushed; the caller commits). It raises `LlmUnavailable` (reason
  `ai_timeout`) or `LlmInvalidOutput` (`ai_invalid`). `analyze_request` builds the input (latest
  message up to 8,000 characters, quoted history cut, up to 3 earlier thread messages, no
  sender name or address) and runs the checks in `analysis.py`.
- `analysis.py`: the tool output schema and the checks after the call: values not in the email
  are removed (grounding), dates are read day first and `03/04` is flagged ambiguous, plates go
  through Directory's normalise and format check, missing fields are the model's list plus
  `REQUIRED_FIELDS` (first cut; US-06 owns it).
- Labelling (`labelling.py`) also reads a customer reply on a labelled request again
  (trigger `reply`), so the language, summary and details follow the latest email.
- Drafts (US-04): `drafting.py` drafts after `RequestLabelled` and moves the request to
  `ai_draft_ready`; staff can draft again or switch the language, and the old draft stays as
  `replaced`. `replies.reply_language`: `vi` stays `vi`, anything but `vi`/`en` gets `en` and
  the note `language_not_supported`. `llm.draft_reply` gets placeholder names only (no values,
  names or addresses); the model writes `{{plate}}` and so on, and code fills the values from
  data (`replies.facts_for`, `format_date`, `format_vnd`). A digit outside a placeholder or an
  unknown placeholder fails validation. Instructions are keys in `replies.INSTRUCTIONS`.
- Free-space check (US-05): `availability.py` runs after `RequestLabelled` (New space only)
  and `RequestDetailsUpdated` (a reply or relabel read the details again), calls
  `parking.service.check_availability` for the vehicle type from the start date, and stores
  the snapshot (free count, up to 10 candidates, time) in `request_availability_checks`;
  staff can check again (`POST /requests/{id}/availability`). Without a vehicle type no
  check runs: `replies.instruction_for` makes the draft ask for it (`ask_vehicle_type`) and
  `RequestRead.availability_pending` is `vehicle_type`. Without a readable start date it uses
  `parking.service.earliest_start_date`. `AvailabilityChecked` (free count 0) is where the
  waitlist (US-08) starts. Spaces held for a waitlist offer (US-09) are Parking's to exclude.
- Emails sent without staff review use the fixed templates in `templates.py`, reached through
  `service.waitlist_email` (US-08) and `service.space_held_email` (US-09); no AI wording.
- `adapters/gmail.build_reply_raw` builds the UTF-8 MIME message for sending (NFC,
  quoted-printable, thread headers); the send call itself is US-17.
- Prompts are versioned files in `prompts/`; a change to one is a new version
  (`analyze_request.v2.md`) and `ANALYZE_PROMPT_VERSION` (or `DRAFT_PROMPT_VERSION`).
- `MOCK_LLM=1` uses the rule-based `mock_llm.MockTransport`; tests use `FixedTransport`.

## Calls

- `directory.service` and `parking.service` through public services and schemas only.

## Rules

- The AI returns suggestions only. It never writes data and never calls a write service; code
  applies a change after staff approve it.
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
the pull request that changes the prompt, model or checks, with the report attached.
