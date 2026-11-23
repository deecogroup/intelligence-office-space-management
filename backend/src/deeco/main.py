from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, status
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from deeco.core.config import Settings
from deeco.core.database import SessionDep, build_engine
from deeco.core.exceptions import register_exception_handlers
from deeco.modules.platform.router import router as platform_router
from deeco.core.database import build_engine
from deeco.core.exceptions import (
    BusinessRuleError,
    ConfirmationRequiredError,
    ConflictError,
    NotFoundError,
)
from deeco.modules.directory.router import router as directory_router
from deeco.modules.parking.router import router as parking_router
from deeco.modules.users.router import router as users_router
from deeco.modules.workspaces.router import router as workspaces_router


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.engine = build_engine(settings.database_url)
        try:
            yield
        finally:
            app.state.engine.dispose()

    app = FastAPI(title=settings.app_name, lifespan=lifespan)
    app.state.settings = settings
    register_exception_handlers(app)

    @app.exception_handler(BusinessRuleError)
    async def business_rule_handler(request: Request, exc: BusinessRuleError) -> JSONResponse:
        return JSONResponse(status_code=422, content={"detail": str(exc)})

    @app.exception_handler(ConfirmationRequiredError)
    async def confirmation_handler(
        request: Request, exc: ConfirmationRequiredError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=422, content={"detail": str(exc), "code": "confirmation_required"}
        )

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
        return {"status": "ready"}

    # One router per module that has endpoints; add new module routers here.
    app.include_router(platform_router, prefix="/api/v1")
    app.include_router(workspaces_router, prefix="/api/v1")
    app.include_router(users_router, prefix="/api/v1")
    app.include_router(directory_router, prefix="/api/v1")
    app.include_router(parking_router, prefix="/api/v1")
    return app


app = create_app()
