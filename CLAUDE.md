# CLAUDE.md

Office-space management for BeBee. Used by BeBee staff only (no customer sign-in). One FastAPI
API plus one worker (same Python package, same image), a Next.js static export served by the API,
PostgreSQL 16, Terraform for Azure.

Seven modules in `backend/src/deeco/modules/`: `platform` (tenants, staff users, auth, audit, jobs),
`directory` (companies, members, vehicles), `parking` (zones, spaces, allocations),
`billing` (payment notices), `channels` (requests, mailbox, AI agent), `imports` (Excel data
import across modules; owns no tables), `offices` (floors, floor plans, rooms, leases).
Each has its own
`CLAUDE.md`; read it before editing that module. `users` and `workspaces` are example modules,
removed when the first real module replaces them.

## Hard rules

- Every table has `tenant_id` and every query filters by it.
- The AI never writes data. It returns suggestions; code makes the change after staff approve.
  Its reply text is the exception: code sends it to the customer without review (DC-41,
  `AUTO_SEND_AI_REPLIES`); approving an allocation or any other change stays with staff.
  Holding spaces (US-24 #70) is also decided by code, not the AI. Since BeBee asked for one
  reply (DC-41), code confirms the hold itself and it waits for staff (no customer
  confirmation) for 2 working days, then code releases the spaces (DC-100); the allocation is still staff's to approve, and approving sends no email.
- Money and dates are calculated in code, never by the AI. VND amounts are integers.
- All customer-facing text exists in English and Vietnamese.
- No secrets in code, logs or prompts. No customer personal data in logs or prompts beyond what
  the feature needs (PDPL).
- Modules call each other only through public services and schemas. Never import another module's
  ORM models or query its tables.
- The outer service owns the transaction. Schema changes are Alembic migrations only; never
  create tables at startup. Keep a single Alembic head.
- Auth: routes depend on `current_staff_user` (`modules/platform/auth.py`). The dev user works
  only with `APP_ENV=local`; everywhere else it answers 401. One exception, until staff sign-in
  is set up on staging: `STAGING_TEST_USER` (APP_ENV=staging only, refused elsewhere) answers
  as a fixed tester, and only while the staging address is limited to listed IP addresses.

## Commands

Backend, from `backend/` (after `docker compose up -d --wait db` at the repo root, see README):

```bash
uv sync --locked
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked pytest        # set TEST_DATABASE_URL for the PostgreSQL tests
uv build
uv run --locked fastapi dev
```

Frontend, from `frontend/` (read [frontend/AGENTS.md](frontend/AGENTS.md) first):

```bash
npm ci
npm run lint
npm run typecheck
npm run build                 # static export in frontend/out
```

Image: `docker build -t deeco .` (frontend export + API + worker in one image).

## Where things are

- `backend/src/deeco/core/` config, database, exceptions. `shared/` only for domain-neutral
  helpers used by two or more modules. `main.py` app factory, `worker.py` worker entry point.
- `backend/model-db-sync/` Alembic. `backend/tests/` mirrors the module layout.
- `frontend/` staff app. `infra/` Terraform (filled in #18 and #19). `docs/` specs and workflow.
- Backend design: [docs/PYTHON_BACKEND.md](docs/PYTHON_BACKEND.md).

## Git workflow

- Branches `type/DC-<n>.description` from `develop`; PR into `develop`; squash merge.
  `main` is production; release PRs go `develop` to `main` with a merge commit.
- Commit subjects and PR titles start with `[DC-<n>]`, then a Conventional Commit subject.
- Never push or commit directly to `develop` or `main`. One non-author reviewer per PR.
- Details: the `git-branching-workflow` plugin in `deecogroup/dee-co-claude-skills`.
