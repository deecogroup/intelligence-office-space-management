# Module: channels

Owner: Bao. Requests, mailbox and the AI agent (#38, #41). US-01 (#42) is in: every email to
the parking mailbox becomes one request. The AI agent is not built yet.

## Owns

- Incoming requests (for example email to the parking mailbox) and the AI agent that reads them.
  Tables: `channel_accounts`, `requests`, `request_messages`, `request_status_history`,
  `channel_poll_state`, `inbound_ignored` (migration 0006).
- Adapters in `adapters/` turn provider messages into the channel-neutral `ChannelMessage`;
  provider-only fields go in `channel_data`, never in shared columns. Gmail parsing is in; the
  real Gmail client and sign-in are not (#41).
- `poller.poll_account` reads one account; `service.ingest` stores one message. Dedupe key is
  `(channel_account_id, external_message_id)`; the cursor is saved after each batch.
- US-02 (#43): a new request's sender is matched with `directory.service.find_member_by_identity`
  before `RequestCreated` is raised. A match fills `member_id` and `company_id`; no match (or a
  deactivated member) sets `unknown_sender` and raises `SenderUnknown`, and nothing downstream
  (labelling, AI draft) runs until `service.match_sender` (staff, `POST
  /requests/{id}/match-sender`) or `service.match_senders` (Directory changes) finds the member
  and raises `SenderMatched`.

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
