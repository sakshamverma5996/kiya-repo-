"""FastAPI application entrypoint for the Document Intelligence Platform."""

from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from uuid import uuid4

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware

import logging

from app.api.v1.router import api_v1_router
from app.core.config import get_settings
from app.core.database import reset_db_engines
from app.core.errors import register_exception_handlers
from app.core.logging import configure_logging, request_id_ctx

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncGenerator[None, None]:
    """Initialize logging on startup and dispose database pools on shutdown."""
    settings = get_settings()
    configure_logging(settings.LOG_LEVEL)
    if settings.DEPLOYMENT_BOUNDARY == "trusted_local" and settings.APP_HOST == "0.0.0.0":
        logger.warning(
            "Service configured for trusted_local boundary without route auth while APP_HOST=0.0.0.0; bind to 127.0.0.1 or place behind an authenticated private-network proxy before exposing."
        )
    try:
        yield
    finally:
        await reset_db_engines()


def create_app() -> FastAPI:
    """Construct and configure the FastAPI application instance."""
    settings = get_settings()

    application = FastAPI(
        title="Document Intelligence Platform API",
        version=settings.APP_VERSION,
        description="Evidence-first multi-document ingestion, summarization, Q&A, and conflict analysis API.",
        docs_url="/api/docs",
        redoc_url="/api/redoc",
        openapi_url="/api/openapi.json",
        lifespan=lifespan,
    )

    application.add_middleware(
        CORSMiddleware,
        allow_origins=settings.CORS_ORIGINS,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @application.middleware("http")
    async def request_id_middleware(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        incoming = request.headers.get("X-Request-ID", "").strip()
        request_id = incoming if incoming else f"req_{uuid4().hex[:12]}"
        request.state.request_id = request_id
        token = request_id_ctx.set(request_id)
        try:
            response = await call_next(request)
        finally:
            request_id_ctx.reset(token)
        response.headers["X-Request-ID"] = request_id
        return response

    register_exception_handlers(application)
    application.include_router(api_v1_router)
    return application


app = create_app()
