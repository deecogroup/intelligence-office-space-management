# FastAPI for a team of five

A modular monolith: one application and one database, split by business area. It uses
Python 3.12, uv, FastAPI, Pydantic 2, synchronous SQLAlchemy 2.0 and Alembic. `uv.lock`
keeps dependency versions identical on dev machines and in CI.

## First run

Install [uv](https://docs.astral.sh/uv/getting-started/installation/).
From the repository root, prepare `.env`, set a new password, then start PostgreSQL:

```bash
test -f .env || cp .env.example .env
test -f backend/.env || cp .env backend/.env
docker compose up -d --wait db
```

Keep the PostgreSQL settings the same in `.env` (Compose) and `backend/.env` (API).
Do not overwrite existing files. Then run the backend commands in `backend/`:

```bash
cd backend
uv sync --locked
uv run --locked alembic upgrade head
uv run --locked fastapi dev
```

All the `src/`, `tests/`, `model-db-sync/` and `scripts/` paths and `uv` commands below
are relative to `backend/`. Docker Compose commands run from the repository root.
uv downloads Python 3.12 if it is missing. Install the hooks from the repository root
with `uv run --project backend --locked pre-commit install`.

Open <http://127.0.0.1:8000/docs> to try the API. `/health` checks liveness only; it
does not promise database readiness. Never commit `.env` or a local database.

PostgreSQL 16 runs from the official `postgres:16` image in Docker Compose.
Database `deeco_initiatives`, user `deeco`, host `127.0.0.1`, port `5433`.
The local `.env` was created with a random password; do not copy over it.
For a fresh clone, copy `.env.example` and set a local password before creating the
database. `DATABASE_URL` is interpolated from the `POSTGRES_*` variables by
python-dotenv. FastAPI runs on the host, so the URL uses localhost; if the API moves
into Docker, the database host becomes the `db` service on port 5432.

The `postgres_data` volume keeps the data across restarts. `docker compose stop` stops
the database; `docker compose start` starts it again. Do not use `down -v` unless you
mean to delete the database. The POSTGRES_USER/PASSWORD/DB variables only apply when the
volume is empty; editing `.env` does not change the user or password of an existing
database.

Alembic creates the `users` and `workspaces` tables; there is no separate SQL init
script. The local database user has admin rights so it can run migrations; this is not
a production permission setup. The users table holds no application login password: it
is a user profile, and there is no authentication yet.

## Example: the current project structure

The tree below shows the backend as it is now, with two modules, `users` and
`workspaces`. `__init__.py` files are left out for readability; `.venv`, caches and
build artifacts are not shown.

```text
dee-co-group-initiatives/
├── README.md
├── frontend/                     # Next.js + Ant Design, own README
├── backend/
│   ├── README.md
│   ├── pyproject.toml
│   ├── uv.lock
│   ├── .python-version
│   ├── .env                      # private, API settings
│   ├── .env.example
│   ├── alembic.ini
│   ├── src/deeco/
│   │   ├── main.py
│   │   ├── core/
│   │   ├── shared/
│   │   └── modules/
│   │       ├── users/            # router, schemas, service, models
│   │       └── workspaces/       # router, schemas, service, models
│   ├── model-db-sync/
│   │   ├── env.py
│   │   └── versions/
│   ├── tests/
│   └── scripts/smoke-users.sh
├── .github/workflows/            # Python and frontend CI
├── .pre-commit-config.yaml
├── compose.yaml
├── .env                          # private, PostgreSQL Compose settings
├── .env.example
└── docs/
```

`src` holds the `deeco` package; `src` is not an import name. Auth, billing and
notifications are not scaffolded because there is no business logic for them yet.
`workspaces` and `users` have no authentication or authorization yet; add them before
exposing business data publicly.

### Example: which files does a create-user request go through?

The client sends `POST /api/v1/users` with this JSON:

```json
{"email": "Alice@Example.com", "full_name": "  Alice Nguyen  "}
```

1. `main.py` has registered the `users` router with the `/api/v1` prefix.
2. `users/schemas.py`: Pydantic validates the email, normalises it to
   `alice@example.com` and trims the spaces around the full name.
3. `users/router.py`: receives `UserCreate` and the session from `core/database.py`,
   and calls `users/service.py`; the router writes no SQL itself.
4. `users/service.py`: uses the `User` model in `users/models.py` to write to the
   `users` table with SQLAlchemy and commits the transaction. The table was created by
   the `0002_create_users.py` migration; it is never created per request.
5. The service turns the result into `UserRead`; FastAPI returns HTTP `201` with `id`,
   `email`, `full_name`, `is_active` and `created_at`. If the email already exists, the
   service rolls back and raises `ConflictError`; the handler in `main.py` returns
   HTTP `409`.

To add a feature such as `bookings`, create `modules/bookings/` and
`tests/modules/bookings/`. If it needs user data, call the public `users` service; do
not import `users/models.py` or query the users table from bookings.

## Module rules

1. Routers handle HTTP, call services and return schemas; queries and business logic
   live in services. Simple CRUD needs no repository, interface or base service.
2. A module never imports another module's models or reads its tables. Call the public
   service and use its schemas; for example, bookings calls
   `workspaces.service.get_workspace(session, workspace_id)`. Registering metadata for
   migrations is the one infrastructure exception. Ruff does not check this boundary;
   it is a rule for review and for the skill.
3. One session per request; the outermost service owns the transaction. Today's write
   use cases commit on their own because they are independent. When several modules
   must write atomically, add flush-only service functions and commit once in the
   orchestrating service; do not chain functions that each commit. Cross-module reads
   can share the same session.
4. Routes that make synchronous database calls use `def`. Use `async def` only when the
   I/O inside is async, or when you deliberately run the blocking call in a thread pool.
5. `core` holds infrastructure only. `shared` only takes neutral helpers used in
   several places. Avoid import cycles; orchestration belongs to the module that
   consumes the business logic.

Each person owns a module and its tests; agree on the schema and service contract
before working in parallel. Keep PRs small and avoid reformatting the whole repository
in a feature. Coordinate changes to `main.py`, dependencies, the lockfile and
migrations, because shared files can still conflict. Splitting into microservices later
still means redesigning transactions and data, not just moving folders.

## Adding a module

Create `src/deeco/modules/<name>/` following the `workspaces` example, adding only the
files you need. Register the router in `create_app` under `/api/v1`. Add tests in
`tests/modules/<name>/` for success, validation, business errors and persistence.

If there is a new model, import it in `model-db-sync/env.py`, then run:

```bash
uv run --locked alembic revision --autogenerate -m "create bookings"
# Review upgrade/downgrade before running it
uv run --locked alembic upgrade head
uv run --locked alembic check
```

Never edit a revision that has been applied to a shared environment. If two PRs create
two heads, check `alembic heads`, review the schema and add a suitable merge revision;
do not delete someone else's migration. Test downgrades only on a throwaway database,
never on a real one.

## Checks before a PR

```bash
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked pytest
uv build
# Run the hook command from the repository root, not backend/:
# uv run --project backend --locked pre-commit run --all-files
```

Pre-commit uses Ruff from `uv.lock` and needs uv on the PATH of your terminal or IDE.
Everyone installs the hooks from the repository root with
`uv run --project backend --locked pre-commit install`. Hooks can be skipped, so CI
checks lint, format, tests and build. CI does not block merges until branch protection
is set up. New untracked files are not covered by `pre-commit --all-files`: run Ruff on
them directly.

## Skills and references

The `fastapi-modular-monolith` skill is installed from the Dee-Co plugins
(`deecogroup/dee-co-claude-skills`); it is not stored in the repository.
Invoke `$fastapi-modular-monolith` when adding or reviewing FastAPI code. Do not install
outside skills into your personal setup; the links below are references, not templates
to copy wholesale:

- [Official FastAPI skill](https://github.com/fastapi/fastapi/blob/master/fastapi/.agents/skills/fastapi/SKILL.md):
  current framework conventions; check the version before using a new API.
- [FastAPI Best Practices](https://github.com/zhanymkanov/fastapi-best-practices):
  Markdown split by domain; this scaffold deliberately uses fewer files.
- [FastAPI routers](https://fastapi.tiangolo.com/tutorial/bigger-applications/),
  [sync/async](https://fastapi.tiangolo.com/async/).
- [uv + FastAPI](https://docs.astral.sh/uv/guides/integration/fastapi/),
  [uv + CI](https://docs.astral.sh/uv/guides/integration/github/),
  [Ruff hooks](https://docs.astral.sh/ruff/integrations/).
- [SQLAlchemy sessions](https://docs.sqlalchemy.org/en/20/orm/session_basics.html),
  [Alembic migrations](https://alembic.sqlalchemy.org/en/latest/tutorial.html).

## Users API and curl

Run the API with `uv run --locked fastapi dev`. Endpoints:

- `POST /api/v1/users`: create a user; a valid email is lower-cased and must be unique.
- `GET /api/v1/users/{id}`: get a user by ID.
- `GET /api/v1/users?offset=0&limit=20`: paginated, at most 100 records.
- A duplicate email returns 409, invalid data returns 422, an unknown ID returns 404.

```bash
curl -i -X POST http://127.0.0.1:8000/api/v1/users \
  -H 'Content-Type: application/json' \
  -d '{"email":"alice@example.com","full_name":"Alice Nguyen"}'
curl -i http://127.0.0.1:8000/api/v1/users/1
curl -i 'http://127.0.0.1:8000/api/v1/users?limit=20&offset=0'
sh scripts/smoke-users.sh
```

The smoke script uses curl to check health, create/get/list, a duplicate email, an
invalid email and an unknown user. Each run creates one sample user with a UUID email in
the local database. Postman and Newman are not needed.

## Tests on PostgreSQL

`uv run --locked pytest` runs on a temporary SQLite database. To run the same API suite
on the PostgreSQL database from `.env` without deleting local data, run:

```bash
uv run --locked python -c 'import os, subprocess; from deeco.core.config import Settings; raise SystemExit(subprocess.call(["pytest"], env={**os.environ, "TEST_DATABASE_URL": Settings().database_url}))'
```

Each API test creates its own UUID-named schema and drops exactly that schema
afterwards. Never point TEST_DATABASE_URL at production; use a local or test database.
The migration round-trip uses the same database: its own schema on PostgreSQL, or a
temporary SQLite file without TEST_DATABASE_URL. Migrations must run on both, so use
`op.batch_alter_table` to change an existing column. GitHub
Actions also runs the API suite on Postgres 16.
