# DeeCo Frontend

Next.js App Router + TypeScript + Ant Design, khởi tạo bằng `create-next-app`
và tích hợp theo [hướng dẫn Ant Design chính thức](https://ant.design/docs/react/use-with-next/).
Không dùng Refine. Database và nghiệp vụ thuộc FastAPI trong `../backend/`.

## Cài đặt

Dùng Node.js 22 LTS (`.nvmrc`), npm và `package-lock.json`.
Chạy trong `frontend/`:

```bash
npm ci
test -f .env.local || cp .env.example .env.local
npm run dev
```

Mở <http://localhost:3000>. Khởi động FastAPI ở terminal riêng theo
[Backend README](../backend/README.md). Trang đầu có nút kiểm tra kết nối API.

## Cấu hình API

`BACKEND_URL=http://127.0.0.1:8000` là biến chỉ dùng phía server Next.js.
Không thêm `NEXT_PUBLIC_` vào biến này. Restart Next.js sau khi thay đổi; khi build
production, cung cấp URL của backend đích trong môi trường build.

- Trình duyệt gọi `/api/v1/*`, Next.js chuyển tiếp đến FastAPI `/api/v1/*`.
- `/api/health` chuyển tiếp đến FastAPI `/health` để kiểm tra liveness.
- Cấu hình trong `next.config.ts`; frontend không cần gọi chéo origin trực tiếp.
- `src/lib/api.ts` là HTTP helper **dành cho browser**, nhận đường dẫn như
  `/v1/users` và thêm prefix `/api`. Không dùng URL tương đối này trong Server Components.

Proxy không thay thế xác thực/phân quyền. Chưa có cơ chế auth trong backend mẫu.
Không đưa secrets vào biến `NEXT_PUBLIC_*` hoặc commit `.env.local`.

## Tổ chức code

```text
src/
  app/
    layout.tsx                 AntdRegistry và provider toàn ứng dụng
    (dashboard)/
      layout.tsx               Ghép AppShell
      page.tsx                 Ghép HomePage, URL vẫn là /
  components/app-shell.tsx     Layout dùng chung
  features/home/home-page.tsx  Màn hình khởi đầu và kiểm tra kết nối
  providers/antd-provider.tsx  ConfigProvider, Antd App, locale và theme
  lib/api.ts                  HTTP helper cho browser
public/                       Static assets
```

`app/` chứa route/layout, `features/<nghiep-vu>/` chứa màn hình và logic theo
nghiệp vụ, `components/` chứa UI dùng chung. Khi thêm users/workspaces, tạo
feature và route tương ứng lúc triển khai; chưa tạo sẵn màn hình CRUD.

`AntdRegistry` inject CSS vào HTML render đầu tiên. Các component tương tác dùng
`"use client"`; giữ route/layout làm Server Components khi có thể. Dùng Ant Design
cho UI; CSS thông thường cho bố cục, không có Tailwind.

## Kiểm tra và production

```bash
npm run lint
npm run typecheck
npm run build
npm run start
```

`npm run start` cần chạy build trước. `npm run typecheck` tạo route types rồi
kiểm tra TypeScript. CI dùng `npm ci` theo lockfile.

Tham khảo: [Next.js project structure](https://nextjs.org/docs/app/getting-started/project-structure).

## Ghi chú dependencies tại thời điểm setup

`npm audit --omit=dev` không phát hiện lỗ hổng. Audit đầy đủ còn 14 cảnh báo mức
high trong chuỗi ESLint liên quan `picomatch` (GHSA-fc5q-39xc-vjpf).
`npm audit fix` chưa giải quyết được; không dùng `--force` vì đề xuất downgrade
`eslint-config-next` sang major cũ. Rà soát lại khi upstream phát hành bản vá.
