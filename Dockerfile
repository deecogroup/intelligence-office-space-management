# One image for the API, the worker and the staff web app.
# Build:  docker build -t deeco .
# API:    docker run -p 8000:8000 -e DATABASE_URL=... deeco
# Worker: docker run -e DATABASE_URL=... deeco python -m deeco.worker

# Stage 1: build the Next.js static export (frontend/out).
FROM node:22-slim AS web
WORKDIR /web
ENV NEXT_TELEMETRY_DISABLED=1
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

# Stage 2: Python dependencies.
FROM python:3.12-slim AS deps
COPY --from=ghcr.io/astral-sh/uv:0.13.8 /uv /usr/local/bin/uv
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy
COPY backend/pyproject.toml backend/uv.lock ./
RUN uv sync --locked --no-dev --no-install-project
COPY backend/src ./src
RUN uv sync --locked --no-dev --no-editable

# Stage 3: runtime image.
FROM python:3.12-slim
RUN useradd --system --create-home app
WORKDIR /app
COPY --from=deps /app/.venv /app/.venv
COPY backend/alembic.ini ./
COPY backend/model-db-sync ./model-db-sync
COPY --from=web /web/out /app/static
# Commit SHA, passed by deploy-staging.yml (docker build --build-arg APP_VERSION=...);
# /health/ready reports it.
ARG APP_VERSION=dev
ENV APP_VERSION=$APP_VERSION
ENV PATH="/app/.venv/bin:$PATH" \
    APP_ENV=production \
    STATIC_DIR=/app/static \
    PYTHONUNBUFFERED=1
USER app
EXPOSE 8000
CMD ["uvicorn", "deeco.main:app", "--host", "0.0.0.0", "--port", "8000"]
