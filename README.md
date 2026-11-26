# DeeCo Initiatives

Monorepo with a Next.js + Ant Design frontend and a FastAPI modular monolith backend.
PostgreSQL 16 runs via Docker Compose. Each application has its own dependencies,
lockfile and verification workflow. 

## Structure

```text
frontend/       Next.js App Router, TypeScript, Ant Design
backend/        FastAPI, SQLAlchemy, Alembic, API tests
docs/           Architecture and Git workflow documentation
.github/        CI and Git guidelines
compose.yaml    Local PostgreSQL, keeps the postgres_data volume
```

- [Frontend README](frontend/README.md): setup, configuration and UI development.
- [Backend README](backend/README.md): running the API, migrations and checks.
- [Backend architecture](docs/PYTHON_BACKEND.md).
- [CLAUDE.md](CLAUDE.md): rules and commands for Claude Code and developers; each module folder has its own.

## First run

Requires Docker Desktop, uv and Node.js 22 LTS + npm (the frontend requires at
least Node.js 20.9). Run the first commands from the repo root:

```bash
test -f .env || cp .env.example .env
```

Change `POSTGRES_PASSWORD` in the new file before initializing the database.
The root `.env` is for Docker Compose; `backend/.env` is for FastAPI.
When creating the backend config for the first time, copy the root config so the
connection URL matches the database:

```bash
test -f backend/.env || cp .env backend/.env
docker compose up -d --wait db
```

Keep the database credentials in sync between the two files when changing
configuration. Do not overwrite an existing `.env`. The PostgreSQL variables only
initialize the user/database when the volume is empty; changing the environment
file does not change accounts that already exist in the database.

Backend terminal:

```bash
cd backend
uv sync --locked
uv run --locked alembic upgrade head
uv run --locked fastapi dev
```

Frontend terminal:

```bash
cd frontend
npm ci
test -f .env.local || cp .env.example .env.local
npm run dev
```

- Frontend: <http://localhost:3000>
- Swagger UI: <http://127.0.0.1:8000/docs>
- Health: <http://127.0.0.1:8000/health> (liveness only, does not check the database).

The frontend calls `/api/v1/*` through the Next.js proxy to FastAPI. `BACKEND_URL`
in `frontend/.env.local` defaults to `http://127.0.0.1:8000`.

## Testing with real Gmail and the Claude API

By default nothing real is connected. Without Gmail settings the worker does not read a
mailbox, and with `MOCK_LLM=1` the AI answers come from a local rule-based mock. To test
the full flow (a real email comes in, Claude reads it and drafts a reply, staff send it from
the app), add these to `backend/.env`. That file is gitignored, so never commit it and
never paste the values into code, tickets or chat.

```bash
APP_ENV=local

# Claude API: a key from the Anthropic Console (console.anthropic.com > API keys).
MOCK_LLM=0
ANTHROPIC_API_KEY=<your key>
# Optional, default claude-haiku-5-5:
# LLM_MODEL=claude-haiku-5-5

# Gmail: the test parking mailbox, see docs/gmail-setup.md.
GMAIL_MAILBOX=<test mailbox address>
GMAIL_CLIENT_ID=<OAuth client ID>
GMAIL_CLIENT_SECRET=<OAuth client secret>
# Only mail received after this time is read (first run only), ISO time with an offset.
CHANNEL_POLL_START_AT=2026-11-26T09:00:00+07:00
```

1. **Gmail app, once per Google project.** Create the Google Cloud project, turn on the
   Gmail API and add the OAuth client as described in
   [docs/gmail-setup.md](docs/gmail-setup.md), steps 1 and 2. That gives you the client ID
   and secret.
2. **Approve the app, once per mailbox.** The mailbox owner runs this from `backend/` and
   signs in to the test mailbox in the browser that opens, allowing both read and send:

   ```bash
   uv run --locked python scripts/gmail_authorize.py --register
   ```

   It saves `GMAIL_REFRESH_TOKEN` in `backend/.env` and registers the mailbox for the sample
   tenant. For a plain `@gmail.com` app in Testing mode the token expires after 7 days; run
   this again when the worker logs `invalid_grant`.
3. **Start everything.** Start the database, API and frontend as in "First run", plus the
   worker in a third terminal. The worker reads the mailbox, sends the stale reminders and
   runs the AI steps:

   ```bash
   cd backend
   uv run --locked python -m deeco.worker
   ```

   Check that it logs `mailbox polling=True`. It polls every 30 seconds
   (`CHANNEL_POLL_INTERVAL_SECONDS`).
4. **Test.** From another address, send an email to the test mailbox. Within a minute it
   shows in **Service requests** with the AI label, the extracted details and a draft reply.
   Send the reply from the app and check that it arrives in the same thread.

Things to keep in mind:

- **Senders.** A sender who is not a member in Directory gets "Unknown sender", and no
  draft is made. Add the address to a member, or match it on the request.
- **Privacy.** Every email the mailbox receives after `CHANNEL_POLL_START_AT` becomes a
  request, and with `MOCK_LLM=0` its text goes to Claude. Use a test mailbox and made-up
  data only, not a real customer's (PDPL).
- **Cost.** Each email costs about $0.0004 with Haiku. Calls are logged in `llm_calls`;
  the Anthropic Console (Usage and Cost) shows the real bill.
- **Switching back.** Set `MOCK_LLM=1` and remove the `GMAIL_*` lines. To remove the
  app's access to the mailbox, see "Revoking access" in docs/gmail-setup.md.

## Checks and Git hooks

```bash
# At the repository root
uv run --project backend --locked pre-commit install

# Backend
cd backend
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked pytest
uv build
```

In another terminal:

```bash
cd frontend
npm run lint
npm run typecheck
npm run build
```

Git hooks at the root use the uv environment in `backend/`. GitHub Actions checks
the frontend and backend separately. There is no application auth/authorization
yet; add it before exposing business data publicly. Do not commit `.env`,
dependencies or build artifacts.

# Two-environment Git branching workflow (DEV + PROD)

**Starter template — team approval required before enforcing.**

## Files
- `git-branching-workflow` skill: installed from the Dee-Co plugins (`deecogroup/dee-co-claude-skills`), not stored in this repository.
- `.github/CODEOWNERS.example`: example only; rename and customize.

> macOS Finder hides `.github`. Press **Cmd + Shift + .** to show hidden folders, or run `ls -la`.

## Workflow

```text
feature/*, fix/*  -> PR -> develop -> CI -> DEV deployment / QA
                                   |
                              release/* (freeze candidate)
                                   |
                              PR -> main -> tag -> PROD deployment

hotfix/* (from production tag) -> PR -> main -> PATCH tag -> PROD
                                  \-> merge/cherry-pick fix back to develop
```

- `develop` is the DEV integration branch, `main` is the PROD branch.
- **Do not automatically deploy `main` to PROD after every merge.** Deploy approved release tags with protected environment gates.
- Require human approval and passing CI for both branches.
- Team must approve review counts, branch promotion procedure, and tag/deployment ownership first.

The branching policy, PR template and how-to live with the `git-branching-workflow` plugin in `deecogroup/dee-co-claude-skills`.
