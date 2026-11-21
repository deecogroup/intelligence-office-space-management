---
name: fastapi-modular-monolith
description: Add or review FastAPI features in this repository's modular monolith, including module boundaries, SQLAlchemy services, Alembic migrations and API tests.
---

# DeeCo FastAPI workflow

Read `docs/PYTHON_BACKEND.md` and the working example in
`backend/src/deeco/modules/workspaces`. Match APIs to versions in `backend/uv.lock`.

- Keep each business feature in `backend/src/deeco/modules/<name>` with router,
  schemas, service and models. Add files only when needed; no empty repository,
  interface or base-service layers. Do not scaffold fake auth/billing logic.
- Routers handle HTTP input, call services and return schemas. Database
  queries and business decisions belong in services.
- Modules call another module's public service and schemas, never import its
  ORM models or query its tables. Return schemas across boundaries. Migration
  metadata registration is an explicit infrastructure exception.
- Keep service imports acyclic. Put orchestration in a consuming module's
  service; do not move business logic into `shared` to hide cycles.
- `core` contains infrastructure; `shared` is only for domain-neutral helpers
  actually needed by multiple modules.
- Use request-scoped SQLAlchemy sessions and synchronous routes for sync DB
  calls. Never block an async route with a synchronous service call.
- The outer service owns the transaction. For atomic writes spanning modules,
  add flush-only service operations and commit once in the orchestrator; do
  not compose independently committing methods.
- Raise application errors; translate them into HTTP at the app boundary.
- Add reviewed Alembic revisions, register models in `backend/migrations/env.py`, and
  check for multiple heads. Never create tables at application startup.
- Test changed success/failure behavior and persistence using isolated DBs.
  PostgreSQL-specific changes need PostgreSQL tests; SQLite is not equivalent.

Run commands from `backend/`: `uv run --locked ruff check .`, `uv run --locked ruff format --check .`,
`uv run --locked pytest` and `uv build` before reporting success.
The sample endpoints have no auth; add agreed auth/authorization before exposing
business data publicly. Git publication and deployment are separate actions.

Project-specific guidance, not a vendored external skill. References:

- [Official FastAPI skill](https://github.com/fastapi/fastapi/blob/master/fastapi/.agents/skills/fastapi/SKILL.md)
- [Domain-oriented practices](https://github.com/zhanymkanov/fastapi-best-practices)
- [FastAPI routers](https://fastapi.tiangolo.com/tutorial/bigger-applications/)
- [SQLAlchemy sessions](https://docs.sqlalchemy.org/en/20/orm/session_basics.html)
