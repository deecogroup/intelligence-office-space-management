# DeeCo Frontend

Next.js App Router + TypeScript + Ant Design, bootstrapped with `create-next-app`
and integrated following the [official Ant Design guide](https://ant.design/docs/react/use-with-next/).
Refine is not used. The database and business logic belong to FastAPI in `../backend/`.

## Setup

Use Node.js 22 LTS (`.nvmrc`), npm and `package-lock.json`.
Run in `frontend/`:

```bash
npm ci
test -f .env.local || cp .env.example .env.local
npm run dev
```

Open <http://localhost:3000>. Start FastAPI in a separate terminal following the
[Backend README](../backend/README.md). The first page has a button to check the API connection.

## API configuration

`BACKEND_URL=http://127.0.0.1:8000` is a server-side-only variable for Next.js.
Do not add `NEXT_PUBLIC_` to this variable. Restart Next.js after changing it; for
production builds, provide the target backend URL in the build environment.

- The browser calls `/api/v1/*`, and Next.js forwards to FastAPI `/api/v1/*`.
- `/api/health` is forwarded to FastAPI `/health` for a liveness check.
- Configured in `next.config.ts`; the frontend does not need to call another origin directly.
- `src/lib/api.ts` is the HTTP helper **for the browser**; it takes paths such as
  `/v1/users` and adds the `/api` prefix. Do not use this relative URL in Server Components.

The proxy does not replace authentication/authorization. The sample backend has no
auth mechanism yet. Do not put secrets in `NEXT_PUBLIC_*` variables or commit `.env.local`.

## Code organization

```text
src/
  app/
    layout.tsx                 AntdRegistry and app-wide providers
    (dashboard)/
      layout.tsx               Composes AppShell
      page.tsx                 Composes HomePage, URL stays /
  components/app-shell.tsx     Shared layout
  features/home/home-page.tsx  Start screen and connection check
  providers/antd-provider.tsx  ConfigProvider, Antd App, locale and theme
  lib/api.ts                  HTTP helper for the browser
public/                       Static assets
```

`app/` holds routes/layouts, `features/<domain>/` holds screens and logic per
business domain, and `components/` holds shared UI. When adding users/workspaces,
create the matching feature and route at implementation time; CRUD screens are
not pre-created.

`AntdRegistry` injects CSS into the first rendered HTML. Interactive components use
`"use client"`; keep routes/layouts as Server Components when possible. Use Ant Design
for UI; plain CSS for layout, no Tailwind.

## Checks and production

```bash
npm run lint
npm run typecheck
npm run build
npm run start
```

`npm run start` requires a build first. `npm run typecheck` generates route types
and then checks TypeScript. CI uses `npm ci` per the lockfile.

Reference: [Next.js project structure](https://nextjs.org/docs/app/getting-started/project-structure).

## Dependency notes at setup time

`npm audit --omit=dev` found no vulnerabilities. The full audit still shows 14
high-severity warnings in the ESLint chain related to `picomatch` (GHSA-fc5q-39xc-vjpf).
`npm audit fix` could not resolve them; do not use `--force` because it suggests
downgrading `eslint-config-next` to an older major. Re-check when upstream
releases a fix.
