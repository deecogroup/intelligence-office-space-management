# Module: channels

Owner: Bao. Requests, mailbox and the AI agent (#38, #41). No code yet: only `__init__.py` and
this file.

## Owns

- Incoming requests (for example email to the parking mailbox) and the AI agent that reads them.
  Tables: none yet.

## Calls

- `directory.service` and `parking.service` through public services and schemas only.

## Rules

- The AI returns suggestions only. It never writes data and never calls a write service; code
  applies a change after staff approve it.
- Money and dates in a reply are calculated in code and passed in, never produced by the AI.
- Customer-facing replies exist in English and Vietnamese.
- Keep personal data out of prompts and logs beyond what the feature needs (PDPL). No secrets in
  prompts.
- `tenant_id` on every table and query.

## Test

`uv run --locked pytest tests/modules/channels` from `backend/`.
