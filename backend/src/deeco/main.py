from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from deeco.core.config import Settings
from deeco.core.database import build_engine
from deeco.core.exceptions import (
    BusinessRuleError,
    ConfirmationRequiredError,
    ConflictError,
    NotFoundError,
)
from deeco.modules.channels.router import router as channels_router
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

    @app.exception_handler(NotFoundError)
    async def not_found_handler(request: Request, exc: NotFoundError) -> JSONResponse:
        return JSONResponse(status_code=404, content={"detail": str(exc)})

    @app.exception_handler(ConflictError)
    async def conflict_handler(request: Request, exc: ConflictError) -> JSONResponse:
        return JSONResponse(status_code=409, content={"detail": str(exc)})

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

    app.include_router(workspaces_router, prefix="/api/v1")
    app.include_router(users_router, prefix="/api/v1")
    app.include_router(directory_router, prefix="/api/v1")
    app.include_router(parking_router, prefix="/api/v1")
    app.include_router(channels_router, prefix="/api/v1")
    return app


app = create_app()
