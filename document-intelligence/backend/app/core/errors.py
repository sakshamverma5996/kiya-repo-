"""Canonical error types and FastAPI exception handlers matching error_response.schema.json."""

from datetime import datetime, timezone
import logging
from typing import Any
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.logging import request_id_ctx

logger = logging.getLogger(__name__)

CANONICAL_ERROR_CODES = frozenset(
    {
        "BAD_REQUEST",
        "NOT_FOUND",
        "CONFLICT",
        "PAYLOAD_TOO_LARGE",
        "VALIDATION_ERROR",
        "RATE_LIMITED",
        "INTERNAL_ERROR",
        "DEPENDENCY_UNAVAILABLE",
    }
)

HTTP_STATUS_TO_CODE: dict[int, str] = {
    400: "BAD_REQUEST",
    404: "NOT_FOUND",
    409: "CONFLICT",
    413: "PAYLOAD_TOO_LARGE",
    422: "VALIDATION_ERROR",
    429: "RATE_LIMITED",
    500: "INTERNAL_ERROR",
    503: "DEPENDENCY_UNAVAILABLE",
}


class AppError(Exception):
    """Base application exception rendered into the canonical error envelope."""

    def __init__(
        self,
        *,
        status_code: int,
        code: str,
        message: str,
        details: list[dict[str, Any]] | None = None,
    ) -> None:
        if code not in CANONICAL_ERROR_CODES:
            raise ValueError(f"Unsupported error code: {code}")
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details or []


class BadRequestError(AppError):
    def __init__(self, message: str, details: list[dict[str, Any]] | None = None) -> None:
        super().__init__(status_code=400, code="BAD_REQUEST", message=message, details=details)


class NotFoundError(AppError):
    def __init__(self, message: str, details: list[dict[str, Any]] | None = None) -> None:
        super().__init__(status_code=404, code="NOT_FOUND", message=message, details=details)


class ConflictError(AppError):
    def __init__(self, message: str, details: list[dict[str, Any]] | None = None) -> None:
        super().__init__(status_code=409, code="CONFLICT", message=message, details=details)


class PayloadTooLargeError(AppError):
    def __init__(self, message: str, details: list[dict[str, Any]] | None = None) -> None:
        super().__init__(status_code=413, code="PAYLOAD_TOO_LARGE", message=message, details=details)


class ValidationAppError(AppError):
    def __init__(self, message: str, details: list[dict[str, Any]] | None = None) -> None:
        super().__init__(status_code=422, code="VALIDATION_ERROR", message=message, details=details)


class RateLimitedError(AppError):
    def __init__(self, message: str, details: list[dict[str, Any]] | None = None) -> None:
        super().__init__(status_code=429, code="RATE_LIMITED", message=message, details=details)


class InternalAppError(AppError):
    def __init__(
        self,
        message: str = "An internal server error occurred.",
        details: list[dict[str, Any]] | None = None,
    ) -> None:
        super().__init__(status_code=500, code="INTERNAL_ERROR", message=message, details=details)


class DependencyUnavailableError(AppError):
    def __init__(self, message: str, details: list[dict[str, Any]] | None = None) -> None:
        super().__init__(
            status_code=503, code="DEPENDENCY_UNAVAILABLE", message=message, details=details
        )


def _resolve_request_id(request: Request) -> str:
    rid = getattr(request.state, "request_id", None)
    if isinstance(rid, str) and rid:
        return rid
    ctx_rid = request_id_ctx.get("-")
    if ctx_rid and ctx_rid != "-":
        return ctx_rid
    return f"req_{uuid4().hex[:12]}"


def build_error_payload(
    *,
    code: str,
    message: str,
    request_id: str,
    details: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Construct the exact error_response.schema.json payload."""
    error_obj: dict[str, Any] = {
        "code": code,
        "message": message or "Request failed.",
        "request_id": request_id,
        "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
    }
    if details is not None:
        error_obj["details"] = details
    return {"error": error_obj}


def _error_response(
    *,
    status_code: int,
    code: str,
    message: str,
    request: Request,
    details: list[dict[str, Any]] | None = None,
) -> JSONResponse:
    request_id = _resolve_request_id(request)
    payload = build_error_payload(
        code=code,
        message=message,
        request_id=request_id,
        details=details,
    )
    return JSONResponse(
        status_code=status_code,
        content=payload,
        headers={"X-Request-ID": request_id},
    )


def make_error_response(
    *,
    status_code: int,
    code: str,
    message: str,
    request: Request,
    details: list[dict[str, Any]] | None = None,
) -> JSONResponse:
    """Public helper to emit a canonical error envelope JSONResponse from middlewares."""
    return _error_response(
        status_code=status_code,
        code=code,
        message=message,
        request=request,
        details=details,
    )


def register_exception_handlers(app: FastAPI) -> None:
    """Register global exception handlers enforcing the canonical API error envelope."""

    @app.exception_handler(AppError)
    async def handle_app_error(request: Request, exc: AppError) -> JSONResponse:
        return _error_response(
            status_code=exc.status_code,
            code=exc.code,
            message=exc.message,
            request=request,
            details=exc.details if exc.details else None,
        )

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        details: list[dict[str, Any]] = []
        for err in exc.errors():
            loc_parts = [str(part) for part in err.get("loc", ()) if part != "body"]
            field_name = ".".join(loc_parts) if loc_parts else "request"
            details.append(
                {
                    "field": field_name,
                    "issue": str(err.get("msg", "Invalid value.")),
                }
            )
        return _error_response(
            status_code=422,
            code="VALIDATION_ERROR",
            message="Request validation failed.",
            request=request,
            details=details,
        )

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_exception(
        request: Request, exc: StarletteHTTPException
    ) -> JSONResponse:
        status = exc.status_code
        code = HTTP_STATUS_TO_CODE.get(
            status,
            "INTERNAL_ERROR" if status >= 500 else "BAD_REQUEST",
        )
        message = str(exc.detail) if exc.detail else f"HTTP error {status}"
        return _error_response(
            status_code=status,
            code=code,
            message=message,
            request=request,
        )

    @app.exception_handler(Exception)
    async def handle_unexpected_exception(request: Request, exc: Exception) -> JSONResponse:
        logger.exception("Unhandled server exception: %s", type(exc).__name__)
        return _error_response(
            status_code=500,
            code="INTERNAL_ERROR",
            message="An internal server error occurred.",
            request=request,
        )
