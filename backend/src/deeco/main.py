from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, status
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from deeco.core.config import Settings
from deeco.core.database import SessionDep, build_engine
from deeco.core.exceptions import register_exception_handlers
from deeco.modules.billing.router import router as billing_router
from deeco.modules.channels import offers
from deeco.modules.channels import service as channels_service
from deeco.modules.channels.adapters import gmail_http
from deeco.modules.channels.router import router as channels_router
from deeco.modules.directory.router import router as directory_router
from deeco.modules.imports.router import router as imports_router
from deeco.modules.offices.router import router as offices_router
from deeco.modules.parking.router import router as parking_router
from deeco.modules.platform.auth import build_sign_in
from deeco.modules.platform.router import auth_router
from deeco.modules.platform.router import router as platform_router
from deeco.modules.users.router import router as users_router
from deeco.modules.workspaces.router import router as workspaces_router


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.engine = build_engine(settings.database_url)
        # A Directory change that makes a sender known continues their waiting requests.
        stop_matching = channels_service.match_senders_on_directory_changes()
        # US-09: a staff action that holds or passes on a space emails the customer and
        # staff from here (the worker does it for its daily pass).
        stop_offers = (
            offers.register(app.state.engine, gmail_http.adapter_for(settings), settings)
            if gmail_http.gmail_configured(settings)
            else (lambda: None)
        )
        try:
            yield
        finally:
            stop_offers()
            stop_matching()
            app.state.engine.dispose()

    app = FastAPI(title=settings.app_name, lifespan=lifespan)
    app.state.settings = settings
    app.state.sign_in = build_sign_in(settings)
    register_exception_handlers(app)

    @app.get("/health", tags=["health"])
    def health() -> dict[str, str]:
        # Liveness only. It intentionally does not promise database readiness.
        return {"status": "ok"}

    @app.get("/health/ready", tags=["health"])
    def ready(session: SessionDep) -> dict[str, str]:
        try:
            session.execute(text("SELECT 1"))
        except SQLAlchemyError:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Database unavailable"
            ) from None
        # The deploy workflow checks the version to confirm the new build is serving.
        return {"status": "ready", "version": settings.app_version}

    # One router per module that has endpoints; add new module routers here.
    app.include_router(platform_router, prefix="/api/v1")
    app.include_router(auth_router, prefix="/api/v1")
    app.include_router(workspaces_router, prefix="/api/v1")
    app.include_router(users_router, prefix="/api/v1")
    app.include_router(directory_router, prefix="/api/v1")
    app.include_router(parking_router, prefix="/api/v1")
    app.include_router(channels_router, prefix="/api/v1")
    app.include_router(billing_router, prefix="/api/v1")
    app.include_router(imports_router, prefix="/api/v1")
    app.include_router(offices_router, prefix="/api/v1")

    # The staff app is a static export served from the same container. Mounted last so the
    # routes above win; API routes stay under /api/v1 and the app is served at /.
    if settings.static_dir and Path(settings.static_dir).is_dir():
        app.mount("/", StaticFiles(directory=settings.static_dir, html=True), name="web")
    return app


app = create_app()
