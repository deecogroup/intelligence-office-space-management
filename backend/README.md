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
model-db-sync/            Alembic revisions and model registration
tests/                    API tests and migration round-trip
scripts/smoke-users.sh     Checks users on a running API
scripts/usNN_demo.py       Manual checks of a user story (see each file's docstring)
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

Waitlist demo (US-08): `uv run --locked python scripts/us08_demo.py --fresh`, then run it
without options to send a scooter request when no space is free, and `--serve` to open it
in the staff app on port 8008. It uses its own database (`<your database>_us08`), because
the usual local data always has a free scooter space. Details in the script's docstring.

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

Register new models in `model-db-sync/env.py`; do not create tables at startup.
Only try downgrades on a temporary database. Do not delete revisions that have
been applied in a shared environment. Manage Docker Compose from the repo root;
do not use `down -v` if you need to keep the data.

## Directory (#23) and Parking (#28)

Migration `0003` creates `directory_companies`, `directory_members` and
`directory_vehicles`.
Migration `0005` creates `directory_company_emails` and `directory_member_identities`.
Migration `0014` adds each company's `car_space_limit` and `scooter_space_limit` (empty means
no limit). Parking reads them with `directory.service.get_space_limit(..., lock=True)` before
creating an allocation and refuses one past the limit.
Migration `0004` creates `parking_zones`, `parking_spaces`, `parking_allocations`
and `parking_cards`, with foreign keys to Directory. On PostgreSQL the migration
enables `btree_gist` (Azure: add it to `azure.extensions` first), adds exclusion
constraints that prevent double-booking a space/vehicle, and row-level security
by `tenant_id` (`app.tenant_id`, see `core/tenancy.py`).
Load the Directory and Parking sample data (safe to re-run, no duplicates):

```bash
uv run --locked python -m deeco.modules.parking.seed
```

Besides the sample allocations, this adds free zones for trying things out: C2 (10 car
spaces, C2-01 to C2-10) and S2 (15 scooter spaces, S2-01 to S2-15).

Directory/Parking tests need PostgreSQL (`TEST_DATABASE_URL`); on SQLite they are skipped.
