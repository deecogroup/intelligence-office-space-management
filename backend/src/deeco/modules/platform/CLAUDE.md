# Module: platform

Owner: Di. Tenants, staff users, authentication, audit log and background jobs (#19 to #21).

## Owns

- `auth.py`: the `current_staff_user` dependency (`StaffUserDep`). `APP_ENV=local`: the fixed
  dev user. Elsewhere: the signed session cookie set by sign-in; no or bad cookie, or a
  deactivated user, answers 401. Also refuses state-changing requests from another site
  (`Origin` check; the cookie is `SameSite=Lax`).
- Staff sign-in (#19): `providers.py` (one `AuthProvider` interface; Google now, Entra next),
  `cookies.py` (signed session and flow cookies, key rotation), `router.py`
  (`/api/v1/auth/login/{provider}`, `/callback/{provider}`, `/logout`, `/me`;
  `/api/v1/platform/me`), `service.py` and `staff_admin.py` (allowed list).
- Table `staff_users` (migration 0028): the allowed list, one row per email and tenant, forced
  row-level security. Until #20, sign-in uses one staff tenant (`AUTH_STAFF_TENANT_ID`).

## Calls

No other module. Other modules call platform only through its public dependency and schemas.

## Rules

- Never let the dev user run outside `APP_ENV=local`. Keep one test for each case.
- `STAGING_TEST_USER` (staging only; settings refuse it elsewhere) answers as the fixed
  staging tester where a request has no valid session. Only while staging ingress is limited
  to listed IPs (infra `api_allowed_ip_ranges`); remove it once sign-in works on staging.
- A staff user is matched by the provider's verified email only; one user per email whichever
  provider; no self-registration.
- Provider tokens are used once and dropped. Token checks use Authlib and joserfc, never
  hand-written JWT code. Failure redirects carry a fixed reason code, never provider text.
- No full email in logs (PDPL): log the user id on success and the email domain on refusal.
- Do not build tenant tables here before #20.
- Tenant context (#20) belongs in `core`, not copied into modules.

## Test

`uv run --locked pytest tests/modules/platform` from `backend/`.
