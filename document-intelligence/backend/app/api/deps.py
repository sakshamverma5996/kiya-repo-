"""Shared API dependencies and guarded cross-service adapters to Agent 2 modules."""

import asyncio
from collections.abc import AsyncGenerator
from dataclasses import dataclass
import inspect
import logging
from typing import Any
from uuid import UUID

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.database import get_async_db, get_sync_session_factory
from app.core.errors import BadRequestError, DependencyUnavailableError, NotFoundError

logger = logging.getLogger(__name__)

ALLOWED_DOCUMENT_EXTENSIONS = frozenset(
    {"pdf", "docx", "xlsx", "csv", "txt", "png", "jpg", "jpeg", "tiff"}
)


@dataclass(frozen=True, slots=True)
class DetectedFormat:
    """Normalized format detection output from Agent 2's router."""

    mime_type: str
    extension: str


async def get_db_session(
    session: AsyncSession = Depends(get_async_db),
) -> AsyncGenerator[AsyncSession, None]:
    """FastAPI dependency yielding an async SQLAlchemy session."""
    yield session


def get_app_settings() -> Settings:
    """FastAPI dependency returning cached settings."""
    return get_settings()


async def _maybe_await(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value


def _get_document_router_module() -> Any:
    try:
        from app.services.document import router as document_router

        return document_router
    except ImportError as exc:
        raise DependencyUnavailableError(
            "Document format router service is not available."
        ) from exc


def _get_storage_module() -> Any:
    try:
        from app.services.document import storage as document_storage

        return document_storage
    except ImportError as exc:
        raise DependencyUnavailableError(
            "Document storage backend service is not available."
        ) from exc


async def detect_format_via_router(
    data: bytes,
    filename: str,
    claimed_mime: str | None,
) -> DetectedFormat:
    """Call Agent 2's detect_document_format and normalize validation errors to 400."""
    document_router = _get_document_router_module()
    try:
        raw_result = await _maybe_await(
            document_router.detect_document_format(data, filename, claimed_mime)
        )
    except BadRequestError:
        raise
    except ValueError as exc:
        raise BadRequestError(str(exc)) from exc
    except Exception as exc:
        exc_name = type(exc).__name__.lower()
        if any(tok in exc_name for tok in ("unsupported", "invalid", "format", "validation")):
            raise BadRequestError(str(exc)) from exc
        raise

    if isinstance(raw_result, tuple) and len(raw_result) >= 2:
        mime_type, extension = str(raw_result[0]), str(raw_result[1]).lower()
    elif isinstance(raw_result, dict):
        mime_type = str(
            raw_result.get("mime_type") or raw_result.get("detected_mime_type") or ""
        )
        extension = str(
            raw_result.get("extension") or raw_result.get("detected_extension") or ""
        ).lower()
    else:
        mime_type = str(
            getattr(raw_result, "mime_type", None)
            or getattr(raw_result, "detected_mime_type", "")
        )
        extension = str(
            getattr(raw_result, "extension", None)
            or getattr(raw_result, "detected_extension", "")
        ).lower()

    extension = extension.lstrip(".")
    if not mime_type or extension not in ALLOWED_DOCUMENT_EXTENSIONS:
        raise BadRequestError(
            f"Unsupported or invalid document format for '{filename}'."
        )

    return DetectedFormat(mime_type=mime_type, extension=extension)


def get_storage_backend_instance() -> Any:
    """Resolve the active storage backend from Agent 2's storage module."""
    storage_mod = _get_storage_module()
    return storage_mod.get_storage_backend()


async def check_storage_health() -> tuple[str, str | None]:
    """Run storage backend health_check() returning ('ok' | 'unavailable', detail)."""
    try:
        backend = get_storage_backend_instance()
        result = await _maybe_await(backend.health_check())
    except DependencyUnavailableError as exc:
        return "unavailable", exc.message
    except Exception as exc:
        logger.warning("Storage readiness check failed: %s", type(exc).__name__)
        return "unavailable", f"{type(exc).__name__}: {exc}"

    if isinstance(result, bool):
        return ("ok", None) if result else ("unavailable", "Storage health check failed.")
    if isinstance(result, tuple) and len(result) >= 1:
        ok = bool(result[0])
        detail = str(result[1]) if len(result) > 1 and result[1] is not None else None
        return ("ok" if ok else "unavailable"), detail
    if isinstance(result, dict):
        status = str(result.get("status", "ok")).lower()
        detail = result.get("detail")
        if status in {"ok", "ready", "healthy"}:
            return "ok", detail
        return "unavailable", str(detail or "Storage backend reported unhealthy status.")
    return ("ok", None) if result else ("unavailable", "Storage health check failed.")


def build_storage_key(
    *,
    workspace_id: UUID,
    document_id: UUID,
    filename: str,
    extension: str,
) -> str:
    """Call Agent 2's build_safe_storage_key matching its parameter signature."""
    storage_mod = _get_storage_module()
    fn = storage_mod.build_safe_storage_key
    sig = inspect.signature(fn)
    available_kwargs: dict[str, Any] = {
        "workspace_id": workspace_id,
        "document_id": document_id,
        "filename": filename,
        "extension": extension,
    }
    accepted = {k: v for k, v in available_kwargs.items() if k in sig.parameters}
    if accepted:
        return str(fn(**accepted))
    return str(fn(str(workspace_id), str(document_id), filename))


async def save_storage_bytes(
    *,
    storage_key: str,
    data: bytes,
    content_type: str,
) -> str:
    """Persist bytes via Agent 2's storage backend."""
    backend = get_storage_backend_instance()
    sig = inspect.signature(backend.save_bytes)
    if "content_type" in sig.parameters:
        result = await _maybe_await(
            backend.save_bytes(storage_key, data, content_type=content_type)
        )
    else:
        result = await _maybe_await(backend.save_bytes(storage_key, data))
    return str(result) if result else storage_key


async def delete_storage_uri(storage_uri: str) -> None:
    """Best-effort cleanup of a persisted object URI when a transaction rolls back."""
    backend = get_storage_backend_instance()
    deleter = getattr(backend, "delete", None)
    if deleter is None:
        return
    await _maybe_await(deleter(storage_uri))


async def read_storage_bytes(storage_uri: str) -> bytes:
    """Load bytes from Agent 2's storage backend, mapping missing objects to 404."""
    backend = get_storage_backend_instance()
    reader = (
        getattr(backend, "read_bytes", None)
        or getattr(backend, "get_bytes", None)
        or getattr(backend, "load_bytes", None)
    )
    if reader is None:
        raise DependencyUnavailableError(
            "Configured storage backend does not expose a byte reader method."
        )
    try:
        data = await _maybe_await(reader(storage_uri))
    except (FileNotFoundError, KeyError) as exc:
        raise NotFoundError("Stored document content could not be found.") from exc
    if data is None:
        raise NotFoundError("Stored document content could not be found.")
    return bytes(data)


async def dispatch_document_ingestion(
    *,
    document_id: UUID,
    job_id: UUID,
    workspace_id: UUID,
    force_ocr: bool = False,
) -> None:
    """Invoke Agent 2's in-process ingestion runner inside FastAPI BackgroundTasks."""
    try:
        from app.workers import ingestion_runner
    except ImportError:
        logger.exception("Ingestion runner module unavailable for document %s", document_id)
        return

    runner_fn = getattr(ingestion_runner, "run_document_ingestion", None)
    if runner_fn is None:
        logger.error("run_document_ingestion missing from app.workers.ingestion_runner")
        return

    try:
        sig = inspect.signature(runner_fn)
        candidates: dict[str, Any] = {
            "document_id": document_id,
            "job_id": job_id,
            "workspace_id": workspace_id,
            "session_factory": get_sync_session_factory(),
            "storage": get_storage_backend_instance(),
            "force_ocr": force_ocr,
        }
        kwargs = {k: v for k, v in candidates.items() if k in sig.parameters}
        if inspect.iscoroutinefunction(runner_fn):
            await runner_fn(**kwargs)
        else:
            await asyncio.to_thread(runner_fn, **kwargs)
    except Exception:
        logger.exception("In-process document ingestion failed for document %s", document_id)
