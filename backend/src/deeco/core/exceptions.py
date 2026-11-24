from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse


class NotFoundError(Exception):
    """An application resource does not exist."""


class ConflictError(Exception):
    """The requested operation conflicts with existing data."""


class BusinessRuleError(Exception):
    """The request is well-formed but a business rule refuses it (HTTP 422)."""


class ConfirmationRequiredError(BusinessRuleError):
    """Refused unless staff confirm (HTTP 422 with code `confirmation_required`)."""


def register_exception_handlers(app: FastAPI) -> None:
    """Translate application errors into HTTP responses in one place."""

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
