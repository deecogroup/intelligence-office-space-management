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
- `docs/BRANCHING_STRATEGY.md`: branch, PR, promotion, hotfix policy.
- `docs/HOW_TO_USE_SKILL.md`: install, invoke, validate and example prompts.
- `.github/PULL_REQUEST_TEMPLATE.md`: PR checklist.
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

Start with `docs/HOW_TO_USE_SKILL.md`. 
