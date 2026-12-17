"""FastAPI application entrypoint for the Document Intelligence Platform."""

from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
import inspect
import logging
import re
import secrets
from typing import Any
from uuid import uuid4

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware

from app.api.v1.router import api_v1_router
from app.core.config import get_settings
from app.core.database import get_sync_session_factory, reset_db_engines
from app.core.errors import make_error_response, register_exception_handlers
from app.core.logging import configure_logging, request_id_ctx

logger = logging.getLogger(__name__)

_ASSET_CONTENT_PATH_RE = re.compile(r"^/api/v1/documents/[^/]+/content$")
_ASSET_PAGE_IMAGE_PATH_RE = re.compile(r"^/api/v1/documents/[^/]+/pages/\d+/image$")


async def _maybe_await(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value


def _is_asset_query_token_route(method: str, path: str) -> bool:
    if method.upper() != "GET":
        return False
    return bool(
        _ASSET_CONTENT_PATH_RE.match(path) or _ASSET_PAGE_IMAGE_PATH_RE.match(path)
    )


def _call_with_optional_session_factory(fn: Any) -> Any:
    sig = inspect.signature(fn)
    if "session_factory" in sig.parameters:
        return fn(session_factory=get_sync_session_factory())
    return fn()


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncGenerator[None, None]:
    """Initialize logging, recover interrupted desktop jobs, and clean up on shutdown."""
    settings = get_settings()
    configure_logging(settings.LOG_LEVEL)
    if settings.DEPLOYMENT_BOUNDARY == "trusted_local" and settings.APP_HOST == "0.0.0.0":
        logger.warning(
            "Service configured for trusted_local boundary without route auth while APP_HOST=0.0.0.0; bind to 127.0.0.1 or place behind an authenticated private-network proxy before exposing."
        )

    if settings.DESKTOP_MODE and settings.effective_sync_database_url.startswith("sqlite"):
        try:
            from sqlalchemy import inspect as sa_inspect
            from app.core.database import ensure_sqlite_pages_fts, get_sync_engine
            from app.models import Base

            sync_engine = get_sync_engine()
            if not sa_inspect(sync_engine).has_table("workspaces"):
                Base.metadata.create_all(bind=sync_engine)
            ensure_sqlite_pages_fts(sync_engine)
        except Exception:
            logger.exception("Failed to initialize local SQLite schema on desktop startup.")

    local_manager: Any = None
    if settings.EXECUTION_MODE == "local":
        try:
            from app.workers import local_job_manager as ljm_mod

            if hasattr(ljm_mod, "get_local_job_manager"):
                local_manager = ljm_mod.get_local_job_manager()
            elif hasattr(ljm_mod, "LocalJobManager"):
                local_manager = ljm_mod.LocalJobManager()

            if local_manager is not None and hasattr(
                local_manager, "recover_interrupted_jobs"
            ):
                recovered = await _maybe_await(
                    _call_with_optional_session_factory(
                        local_manager.recover_interrupted_jobs
                    )
                )
                logger.info("LocalJobManager recovered %s interrupted job(s).", recovered)
        except ImportError:
            logger.exception(
                "EXECUTION_MODE=local but app.workers.local_job_manager failed to import; skipping recovery."
            )
        except Exception:
            logger.exception("Failed to recover interrupted local jobs on startup.")

    try:
        yield
    finally:
        if local_manager is not None and hasattr(local_manager, "shutdown"):
            try:
                sig = inspect.signature(local_manager.shutdown)
                if "wait" in sig.parameters:
                    await _maybe_await(local_manager.shutdown(wait=False))
                else:
                    await _maybe_await(local_manager.shutdown())
            except Exception:
                logger.exception("Failed to shut down LocalJobManager cleanly.")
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

    @application.middleware("http")
    async def desktop_ipc_auth_middleware(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        active_settings = get_settings()
        expected_token = active_settings.DESKTOP_IPC_TOKEN.strip()
        path = request.url.path

        if (
            expected_token
            and request.method != "OPTIONS"
            and path.startswith("/api/")
            and path != "/api/v1/health"
        ):
            header_token = request.headers.get("X-Desktop-Token", "").strip()
            authorized = bool(header_token) and secrets.compare_digest(
                header_token, expected_token
            )

            if not authorized and _is_asset_query_token_route(request.method, path):
                query_token = request.query_params.get("token", "").strip()
                authorized = bool(query_token) and secrets.compare_digest(
                    query_token, expected_token
                )

            if not authorized:
                return make_error_response(
                    status_code=401,
                    code="BAD_REQUEST",
                    message="Invalid or missing desktop IPC authentication token.",
                    request=request,
                )

        return await call_next(request)

    allow_regex = (
        settings.CORS_ORIGIN_REGEX
        if (settings.DESKTOP_MODE or settings.DEPLOYMENT_BOUNDARY == "trusted_local")
        else None
    )
    application.add_middleware(
        CORSMiddleware,
        allow_origins=settings.CORS_ORIGINS,
        allow_origin_regex=allow_regex,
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
