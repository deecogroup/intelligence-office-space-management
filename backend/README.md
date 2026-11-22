# DeeCo Backend

FastAPI modular monolith, Python 3.12, synchronous SQLAlchemy, Alembic and PostgreSQL 16.
Existing modules: `users` and `workspaces`.

## Setup and run

Start PostgreSQL from the **repository root**:

```bash
test -f .env || cp .env.example .env
# Change POSTGRES_PASSWORD in the new config before creating the DB.
test -f backend/.env || cp .env backend/.env
docker compose up -d --wait db
```

The root `.env` is used by Compose; `backend/.env` is used by the API.
Both files must contain the same PostgreSQL connection details.
`backend/.env.example` is a template of the API config for a separate environment;
do not copy it over an existing config.

In the `backend/` directory:

```bash
uv sync --locked
uv run --locked alembic upgrade head
uv run --locked fastapi dev
```

- API: <http://127.0.0.1:8000>
- Swagger: <http://127.0.0.1:8000/docs>
- Health: `/health` only checks the process; it does not guarantee the database is ready.

When the port is busy: `uv run --locked fastapi dev --port 8001`, then change the
frontend's `BACKEND_URL` accordingly and restart Next.js.

## Structure

```text
src/deeco/
  main.py                 App, routers and HTTP error mapping
  core/                   Settings, database, application errors
  shared/                 Neutral shared helpers when needed
  modules/
    users/                router.py, schemas.py, service.py, models.py
    workspaces/           router.py, schemas.py, service.py, models.py
migrations/               Alembic revisions and model registration
tests/                    API tests and migration round-trip
scripts/smoke-users.sh     Checks users on a running API
```

Routers handle HTTP; services contain business logic and queries. Modules call
each other's public services and schemas. They must not import each other's ORM
models or query each other's tables.
Details: [backend architecture](../docs/PYTHON_BACKEND.md).

## Checks

Run from `backend/`:

```bash
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked pytest
uv run --locked alembic heads
uv build
```

Tests use a temporary SQLite database by default and do not touch the local
database. To run API tests on PostgreSQL with a separate schema per test:

```bash
uv run --locked python -c 'import os, subprocess; from deeco.core.config import Settings; raise SystemExit(subprocess.call(["pytest"], env={**os.environ, "TEST_DATABASE_URL": Settings().database_url}))'
```

Smoke test while the API is running: `sh scripts/smoke-users.sh`. The script
creates a sample user in the local DB. There is no authentication/authorization
yet; do not expose business data publicly.

## Migrations

```bash
uv run --locked alembic revision --autogenerate -m "describe schema change"
# Review upgrade/downgrade before applying.
uv run --locked alembic upgrade head
uv run --locked alembic check
```

Register new models in `migrations/env.py`; do not create tables at startup.
Only try downgrades on a temporary database. Do not delete revisions that have
been applied in a shared environment. Manage Docker Compose from the repo root;
do not use `down -v` if you need to keep the data.
