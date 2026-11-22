# DeeCo Backend

FastAPI modular monolith, Python 3.12, SQLAlchemy đồng bộ, Alembic và PostgreSQL 16.
Các module hiện có: `users` và `workspaces`.

## Cài đặt và chạy

Khởi động PostgreSQL từ **gốc repository**:

```bash
test -f .env || cp .env.example .env
# Đổi POSTGRES_PASSWORD trong cấu hình mới trước khi tạo DB.
test -f backend/.env || cp .env backend/.env
docker compose up -d --wait db
```

Cấu hình `.env` ở gốc dùng cho Compose; `backend/.env` dùng cho API.
Hai file phải có cùng thông tin kết nối PostgreSQL. `backend/.env.example` là
mẫu cấu hình API cho môi trường riêng; không copy đè cấu hình đã có.

Trong thư mục `backend/`:

```bash
uv sync --locked
uv run --locked alembic upgrade head
uv run --locked fastapi dev
```

- API: <http://127.0.0.1:8000>
- Swagger: <http://127.0.0.1:8000/docs>
- Health: `/health` chỉ kiểm tra tiến trình, không đảm bảo database sẵn sàng.

Khi cổng bận: `uv run --locked fastapi dev --port 8001`, rồi đổi `BACKEND_URL`
của frontend cho tương ứng và restart Next.js.

## Cấu trúc

```text
src/deeco/
  main.py                 App, routers và ánh xạ lỗi HTTP
  core/                   Settings, database, application errors
  shared/                 Helpers trung lập dùng chung khi cần
  modules/
    users/                router.py, schemas.py, service.py, models.py
    workspaces/           router.py, schemas.py, service.py, models.py
migrations/               Alembic revisions và model registration
tests/                    API tests và migration round-trip
scripts/smoke-users.sh     Kiểm tra users trên API đang chạy
```

Router xử lý HTTP; service chứa nghiệp vụ và truy vấn. Module gọi public service
và schemas của module khác. Không import ORM models hoặc query bảng của nhau.
Chi tiết: [kiến trúc backend](../docs/PYTHON_BACKEND.md).

## Kiểm tra

Chạy từ `backend/`:

```bash
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked pytest
uv run --locked alembic heads
uv build
```

Tests mặc định dùng SQLite tạm, không đụng database local. Để chạy API tests trên
PostgreSQL với schema riêng cho từng test:

```bash
uv run --locked python -c 'import os, subprocess; from deeco.core.config import Settings; raise SystemExit(subprocess.call(["pytest"], env={**os.environ, "TEST_DATABASE_URL": Settings().database_url}))'
```

Smoke test khi API đang chạy: `sh scripts/smoke-users.sh`. Script tạo user mẫu
trong DB local. Chưa có xác thực/phân quyền; không public dữ liệu nghiệp vụ.

## Migration

```bash
uv run --locked alembic revision --autogenerate -m "describe schema change"
# Review upgrade/downgrade trước khi áp dụng.
uv run --locked alembic upgrade head
uv run --locked alembic check
```

Đăng ký model mới trong `migrations/env.py`; không tạo bảng ở startup.
Chỉ thử downgrade trên database tạm. Không xoá revision đã áp dụng trên môi trường
chung. Quản lý Docker Compose tại gốc repo; không dùng `down -v` nếu cần giữ dữ liệu.

## Directory (#23) và Parking (#28)

Migration `0003` tạo `directory_companies`, `directory_members`, `directory_vehicles`
(bản tối thiểu; `company_emails`, `member_identities` và CRUD do owner #23 làm tiếp).
Migration `0004` tạo `parking_zones`, `parking_spaces`, `parking_allocations`,
`parking_cards`, có khoá ngoại sang Directory. Trên PostgreSQL migration bật `btree_gist` (Azure: thêm vào
`azure.extensions` trước), thêm exclusion constraint chống đặt trùng chỗ/xe và
row-level security theo `tenant_id` (`app.tenant_id`, xem `core/tenancy.py`).
Nạp dữ liệu mẫu Directory và Parking (chạy lại nhiều lần không bị trùng):

```bash
uv run --locked python -m deeco.modules.parking.seed
```

Test Directory/Parking cần PostgreSQL (`TEST_DATABASE_URL`); trên SQLite chúng được skip.
