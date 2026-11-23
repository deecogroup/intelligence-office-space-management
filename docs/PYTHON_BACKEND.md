# FastAPI cho team 5 người

Modular monolith: một ứng dụng và một database, chia theo nghiệp vụ. Dùng Python
3.12, uv, FastAPI, Pydantic 2, SQLAlchemy 2.0 đồng bộ và Alembic. `uv.lock` giữ
phiên bản dependencies thống nhất cho máy dev và CI.

## Chạy lần đầu

Cài [uv](https://docs.astral.sh/uv/getting-started/installation/).
Từ gốc repo, chuẩn bị `.env`, đổi password mới rồi khởi động PostgreSQL:

```bash
test -f .env || cp .env.example .env
test -f backend/.env || cp .env backend/.env
docker compose up -d --wait db
```

Giữ thông tin PostgreSQL đồng bộ giữa `.env` (Compose) và `backend/.env` (API).
Không ghi đè file có sẵn. Sau đó chạy lệnh backend trong `backend/`:

```bash
cd backend
uv sync --locked
uv run --locked alembic upgrade head
uv run --locked fastapi dev
```

Tất cả đường dẫn `src/`, `tests/`, `model-db-sync/`, `scripts/` và lệnh `uv` trong
các phần bên dưới đều tính từ `backend/`. Lệnh Docker Compose chạy ở gốc repo.
uv tự tải Python 3.12 nếu thiếu. Cài hook từ gốc repo bằng
`uv run --project backend --locked pre-commit install`.

Mở <http://127.0.0.1:8000/docs> để thử API. `/health` kiểm tra liveness, không
đảm bảo database readiness. Không commit `.env` hay database local.

PostgreSQL 16 chạy bằng image chính thức `postgres:16` trong Docker Compose.
Database `deeco_initiatives`, user `deeco`, host `127.0.0.1`, port `5433`.
`.env` local đã được tạo với mật khẩu ngẫu nhiên; không copy đè lên file này.
Với clone mới, copy `.env.example` rồi đặt password local trước khi khởi tạo DB.
`DATABASE_URL` được nội suy từ các biến `POSTGRES_*` bằng python-dotenv.
FastAPI chạy trên host nên URL dùng localhost; nếu chuyển API vào Docker thì
host DB phải đổi thành service `db`, port 5432.

Volume `postgres_data` giữ dữ liệu khi restart. `docker compose stop` dừng DB;
`docker compose start` bật lại. Không dùng `down -v` trừ khi chủ động muốn xoá DB.
Các biến POSTGRES_USER/PASSWORD/DB chỉ khởi tạo khi volume trống; sửa `.env`
không tự đổi user/password trong database đã có.

Alembic tạo bảng `users` và `workspaces`, không chạy SQL init song song. User DB
local có quyền admin để chạy migration, không phải cấu hình phân quyền production.
Không có mật khẩu đăng nhập ứng dụng trong bảng users: đây là hồ sơ người dùng,
chưa có cơ chế xác thực.

## Ví dụ cấu trúc hiện tại của project

Cây thư mục bên dưới phản ánh backend hiện tại, gồm hai module `users` và
`workspaces`. Các file `__init__.py` được lược bớt cho dễ đọc; `.venv`, cache và
build artifacts không nằm trong cây này.

```text
dee-co-group-initiatives/
├── README.md
├── frontend/                     # Next.js + Ant Design, README riêng
├── backend/
│   ├── README.md
│   ├── pyproject.toml
│   ├── uv.lock
│   ├── .python-version
│   ├── .env                      # private, cấu hình API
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
├── .github/workflows/            # Python và frontend CI
├── .pre-commit-config.yaml
├── compose.yaml
├── .env                          # private, cấu hình PostgreSQL Compose
├── .env.example
└── docs/
```

`src` chứa package `deeco`, không dùng `src` làm tên import. Chưa tạo sẵn auth,
billing hay notification vì chưa có nghiệp vụ. `workspaces` và `users` hiện chưa có
xác thực/phân quyền; bổ sung cơ chế đó trước khi public dữ liệu nghiệp vụ.

### Ví dụ: một request tạo user đi qua những file nào?

Client gửi `POST /api/v1/users` với JSON:

```json
{"email": "Alice@Example.com", "full_name": "  Alice Nguyen  "}
```

1. `main.py` đã đăng ký router `users` với prefix `/api/v1`.
2. `users/schemas.py`: Pydantic kiểm tra email, chuẩn hoá thành
   `alice@example.com` và bỏ khoảng trắng đầu/cuối của họ tên.
3. `users/router.py`: nhận `UserCreate` cùng session từ `core/database.py`, gọi
   `users/service.py`; router không tự viết truy vấn SQL.
4. `users/service.py`: dùng model `User` trong `users/models.py` để ghi bảng
   `users` bằng SQLAlchemy và commit transaction. Bảng đã được tạo bởi migration
   `0002_create_users.py`, không được tạo lại trong mỗi request.
5. Service chuyển kết quả thành `UserRead`; FastAPI trả HTTP `201` với `id`,
   `email`, `full_name`, `is_active` và `created_at`. Nếu email đã có, service
   rollback và raise `ConflictError`; handler trong `main.py` trả HTTP `409`.

Khi thêm tính năng mới như `bookings`, tạo `modules/bookings/` và
`tests/modules/bookings/`. Nếu cần thông tin user, gọi public service của `users`,
không import trực tiếp `users/models.py` hoặc truy vấn bảng users từ bookings.

## Quy tắc module

1. Router xử lý HTTP, gọi service và trả schema; query/logic nghiệp vụ ở service.
   Không cần repository/interface/base service cho CRUD đơn giản.
2. Module không import model hay truy cập bảng của module khác. Gọi public
   service và dùng schema; ví dụ booking gọi
   `workspaces.service.get_workspace(session, workspace_id)`. Đăng ký metadata
   trong migration là ngoại lệ hạ tầng. Ruff không tự kiểm tra ranh giới này;
   đây là quy tắc cho review và skill.
3. Session theo request; service ngoài cùng quản lý transaction. Các use case
   ghi hiện tại tự commit vì độc lập. Khi cần ghi nhiều module nguyên tử, thêm
   hàm service chỉ flush và commit một lần ở service điều phối; không ghép các
   hàm tự commit. Đọc chéo module vẫn dùng chung session được.
4. Route gọi DB sync dùng `def`. Chỉ dùng `async def` khi I/O bên trong async,
   hoặc chủ động chạy blocking call trong thread pool.
5. `core` chỉ chứa hạ tầng. `shared` chỉ nhận helper trung lập có nhiều nơi dùng.
   Không tạo vòng import; service điều phối thuộc module tiêu thụ nghiệp vụ.

Mỗi người phụ trách module và tests tương ứng; chốt schema/service contract trước
khi làm song song. PR nhỏ, tránh format toàn repo trong một feature. Thống nhất
khi cùng sửa `main.py`, dependencies, lockfile và migrations vì các file chung
vẫn có thể conflict. Tách microservice sau này vẫn cần thiết kế lại transaction
và dữ liệu, không chỉ chuyển thư mục.

## Thêm module

Tạo `src/deeco/modules/<name>/` theo ví dụ `workspaces`, chỉ thêm file cần dùng.
Đăng ký router tại `create_app` với `/api/v1`. Thêm tests vào
`tests/modules/<name>/` cho thành công, validate, lỗi nghiệp vụ và persistence.

Nếu có model mới, import nó trong `model-db-sync/env.py`, rồi chạy:

```bash
uv run --locked alembic revision --autogenerate -m "create bookings"
# Review upgrade/downgrade trước khi chạy
uv run --locked alembic upgrade head
uv run --locked alembic check
```

Không sửa revision đã áp dụng lên môi trường chung. Nếu hai PR tạo hai head,
kiểm tra `alembic heads`, review schema rồi tạo merge revision phù hợp; không
xoá migration của người khác. Chỉ kiểm tra downgrade trên DB tạm, không phải DB thật.

## Kiểm tra trước PR

```bash
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked pytest
uv build
# Chạy lệnh hook từ gốc repo, không phải backend/:
# uv run --project backend --locked pre-commit run --all-files
```

Pre-commit dùng Ruff từ `uv.lock`, cần uv trong PATH của terminal/IDE. Mỗi người
cài hook từ gốc repo bằng
`uv run --project backend --locked pre-commit install`. Hook có thể bị bỏ qua nên CI kiểm tra lint,
format, tests và build. CI không tự chặn merge nếu chưa có branch protection.
File mới chưa track không thuộc `pre-commit --all-files`: chạy Ruff trực tiếp.

## Skill và nguồn tham khảo

Skill `fastapi-modular-monolith` cài từ plugin Dee-Co (`deecogroup/dee-co-claude-skills`), không lưu trong repo.
Gọi `$fastapi-modular-monolith` khi thêm/review code FastAPI. Không cài skill
bên ngoài vào cấu hình cá nhân; nội dung dưới đây là tham khảo, không sao chép
nguyên bộ template:

- [Official FastAPI skill](https://github.com/fastapi/fastapi/blob/master/fastapi/.agents/skills/fastapi/SKILL.md):
  quy ước framework hiện hành; đối chiếu phiên bản trước khi dùng API mới.
- [FastAPI Best Practices](https://github.com/zhanymkanov/fastapi-best-practices):
  Markdown chia theo domain; scaffold này chủ động dùng ít file hơn.
- [FastAPI routers](https://fastapi.tiangolo.com/tutorial/bigger-applications/),
  [sync/async](https://fastapi.tiangolo.com/async/).
- [uv + FastAPI](https://docs.astral.sh/uv/guides/integration/fastapi/),
  [uv + CI](https://docs.astral.sh/uv/guides/integration/github/),
  [Ruff hooks](https://docs.astral.sh/ruff/integrations/).
- [SQLAlchemy sessions](https://docs.sqlalchemy.org/en/20/orm/session_basics.html),
  [Alembic migrations](https://alembic.sqlalchemy.org/en/latest/tutorial.html).

## Users API và curl

Chạy API: `uv run --locked fastapi dev`. Các endpoint:

- `POST /api/v1/users`: tạo user, email hợp lệ được chuyển về lowercase, unique.
- `GET /api/v1/users/{id}`: xem user theo ID.
- `GET /api/v1/users?offset=0&limit=20`: phân trang, tối đa 100 bản ghi.
- Email trùng trả 409, dữ liệu sai trả 422, ID không tồn tại trả 404.

```bash
curl -i -X POST http://127.0.0.1:8000/api/v1/users \
  -H 'Content-Type: application/json' \
  -d '{"email":"alice@example.com","full_name":"Alice Nguyen"}'
curl -i http://127.0.0.1:8000/api/v1/users/1
curl -i 'http://127.0.0.1:8000/api/v1/users?limit=20&offset=0'
sh scripts/smoke-users.sh
```

Smoke script dùng curl kiểm tra health, create/get/list, email trùng, email sai
và user không tồn tại. Mỗi lần chạy tạo một user mẫu với email UUID trong DB local.
Không cần Postman hoặc Newman.

## Test trên PostgreSQL

`uv run --locked pytest` chạy trên SQLite tạm. Để chạy cùng API suite trên DB
PostgreSQL trong `.env` mà không xoá dữ liệu local, chạy:

```bash
uv run --locked python -c 'import os, subprocess; from deeco.core.config import Settings; raise SystemExit(subprocess.call(["pytest"], env={**os.environ, "TEST_DATABASE_URL": Settings().database_url}))'
```

Mỗi API test tạo schema UUID riêng rồi xoá đúng schema đó sau test. Không cấu hình
TEST_DATABASE_URL trỏ tới production; dùng database local/test. Migration round-trip
vẫn chạy riêng trên SQLite tạm. GitHub Actions cũng chạy API suite trên Postgres 16.
