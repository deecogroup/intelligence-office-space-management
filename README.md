# DeeCo Initiatives

Monorepo gồm frontend Next.js + Ant Design và backend FastAPI modular monolith.
PostgreSQL 16 chạy bằng Docker Compose. Mỗi ứng dụng có dependencies, lockfile
và quy trình kiểm tra riêng.

## Cấu trúc

```text
frontend/       Next.js App Router, TypeScript, Ant Design
backend/        FastAPI, SQLAlchemy, Alembic, API tests
docs/           Tài liệu kiến trúc và quy trình Git
.github/        CI và hướng dẫn Git
.agents/        Skills của dự án
compose.yaml    PostgreSQL local, giữ volume postgres_data
```

- [Frontend README](frontend/README.md): cài đặt, cấu hình và phát triển UI.
- [Backend README](backend/README.md): chạy API, migrations và kiểm tra.
- [Kiến trúc backend](docs/PYTHON_BACKEND.md).

## Chạy lần đầu

Cần Docker Desktop, uv và Node.js 22 LTS + npm (frontend yêu cầu tối thiểu
Node.js 20.9). Chạy các lệnh đầu tiên ở gốc repo:

```bash
test -f .env || cp .env.example .env
```

Đổi `POSTGRES_PASSWORD` trong file mới trước khi khởi tạo database.
`.env` ở gốc dành cho Docker Compose; `backend/.env` dành cho FastAPI.
Khi tạo cấu hình backend lần đầu, copy cấu hình gốc để URL kết nối khớp database:

```bash
test -f backend/.env || cp .env backend/.env
docker compose up -d --wait db
```

Giữ đồng bộ thông tin database giữa hai file khi thay đổi cấu hình. Không ghi đè
`.env` có sẵn. Các biến PostgreSQL chỉ khởi tạo user/database khi volume trống;
đổi file môi trường không đổi tài khoản đã tồn tại trong database.

Terminal backend:

```bash
cd backend
uv sync --locked
uv run --locked alembic upgrade head
uv run --locked fastapi dev
```

Terminal frontend:

```bash
cd frontend
npm ci
test -f .env.local || cp .env.example .env.local
npm run dev
```

- Frontend: <http://localhost:3000>
- Swagger UI: <http://127.0.0.1:8000/docs>
- Health: <http://127.0.0.1:8000/health> (liveness, không kiểm tra database).

Frontend gọi `/api/v1/*` qua Next.js proxy tới FastAPI. `BACKEND_URL` trong
`frontend/.env.local` mặc định là `http://127.0.0.1:8000`.

## Kiểm tra và Git hooks

```bash
# Ở gốc repository
uv run --project backend --locked pre-commit install

# Backend
cd backend
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked pytest
uv build
```

Trong terminal khác:

```bash
cd frontend
npm run lint
npm run typecheck
npm run build
```

Git hooks ở gốc dùng môi trường uv trong `backend/`. GitHub Actions kiểm tra
frontend và backend riêng. Chưa có auth/phân quyền ứng dụng; bổ sung trước khi
public dữ liệu nghiệp vụ. Không commit `.env`, dependencies hoặc build artifacts.

# Two-environment Git branching workflow (DEV + PROD)

**Starter template — team approval required before enforcing.**

## Files
- `.github/skills/git-branching-workflow/SKILL.md`: reusable AI Agent Skill.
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
 test commit to prod