# Module: platform

Owner: Di. Tenants, staff users, authentication, audit log and background jobs (#19 to #21).

## Owns

- `auth.py`: the `current_staff_user` dependency. Today it is a stub: the fixed dev user when
  `APP_ENV=local`, 401 otherwise. #19 replaces its body with Google and Entra sign-in; routes
  keep using the dependency and do not change.
- `GET /api/v1/platform/me`. Tables: none yet (tenants arrive in #20, audit and jobs in #21).

## Calls

No other module. Other modules call platform only through its public dependency and schemas.

## Rules

- Never let the stub run outside `APP_ENV=local`. Keep one test for each case.
- Do not build real sign-in or tenant tables here before #19 and #20.
- Tenant context (#20) belongs in `core`, not copied into modules.

## Test

`uv run --locked pytest tests/modules/platform` from `backend/`.
