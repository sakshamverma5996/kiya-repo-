"""Shared API dependencies and guarded cross-service adapters to Agent 2 modules."""

import asyncio
from collections.abc import AsyncGenerator
from dataclasses import dataclass
import inspect
import logging
from pathlib import Path
import shutil
from typing import Any
from uuid import UUID

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.database import get_async_db, get_sync_session_factory
from app.core.errors import BadRequestError, DependencyUnavailableError, NotFoundError
from app.models.base import utc_now
from app.models.entities import ProcessingJob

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


async def delete_document_storage_artifacts(
    *,
    workspace_id: UUID,
    document_id: UUID,
    storage_uri: str | None,
    page_image_uris: list[str],
) -> None:
    """Best-effort cleanup of original document, rendered pages, and local document folder."""
    if storage_uri:
        try:
            await delete_storage_uri(storage_uri)
        except Exception:
            logger.warning("Failed deleting document storage URI for %s", document_id)

    for uri in page_image_uris:
        if uri:
            try:
                await delete_storage_uri(uri)
            except Exception:
                logger.warning("Failed deleting page image URI for %s", document_id)

    backend = get_storage_backend_instance()
    base_dir = getattr(backend, "base_dir", None)
    if base_dir is not None:
        resolved_base = Path(base_dir).resolve()
        ws_str = str(workspace_id)
        doc_str = str(document_id)
        for rel in (
            Path("workspaces") / ws_str / "documents" / doc_str,
            Path("workspaces") / ws_str / doc_str,
        ):
            candidate = (resolved_base / rel).resolve()
            try:
                candidate.relative_to(resolved_base)
            except ValueError:
                continue
            if candidate != resolved_base and candidate.is_dir():
                shutil.rmtree(candidate, ignore_errors=True)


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


def _get_local_job_manager() -> Any:
    try:
        from app.workers import local_job_manager as ljm_mod
    except ImportError as exc:
        logger.exception("Failed to import app.workers.local_job_manager")
        raise DependencyUnavailableError(
            "Local desktop job manager is not available."
        ) from exc

    if hasattr(ljm_mod, "get_local_job_manager"):
        return ljm_mod.get_local_job_manager()
    if hasattr(ljm_mod, "LocalJobManager"):
        return ljm_mod.LocalJobManager()
    raise DependencyUnavailableError("Local desktop job manager factory is missing.")


def _build_optional_vision_ocr_fn() -> Any | None:
    """Return a Grok Vision OCR callback only when PaddleOCR is absent and an API key is set."""
    try:
        from app.ai_providers.grok_provider import GrokProvider
        from app.ai_providers.provider_config import CredentialStore
        from app.services.ocr.paddle_adapter import is_paddleocr_available
    except ImportError:
        return None

    if is_paddleocr_available():
        return None

    if not CredentialStore().get_api_key():
        return None

    def _vision_ocr(image_bytes: bytes, page_number: int) -> tuple[str, float]:
        provider = GrokProvider()
        text, confidence, _usage = asyncio.run(
            provider.extract_text_from_image(image_bytes, page_number=page_number)
        )
        return text, confidence

    return _vision_ocr


async def dispatch_document_ingestion(
    *,
    document_id: UUID,
    job_id: UUID,
    workspace_id: UUID,
    force_ocr: bool = False,
    allow_reprocess: bool = False,
) -> str | None:
    """Dispatch ingestion via LocalJobManager (`local`) or in-process `ingestion_runner`."""
    settings = get_settings()
    vision_ocr_fn = _build_optional_vision_ocr_fn()

    if settings.EXECUTION_MODE == "local":
        manager = _get_local_job_manager()
        enqueue_fn = getattr(manager, "enqueue_ingestion", None)
        if enqueue_fn is None:
            raise DependencyUnavailableError(
                "LocalJobManager.enqueue_ingestion is not configured."
            )
        sig = inspect.signature(enqueue_fn)
        candidates: dict[str, Any] = {
            "document_id": document_id,
            "job_id": job_id,
            "workspace_id": workspace_id,
            "force_ocr": force_ocr,
            "allow_reprocess": allow_reprocess,
            "session_factory": get_sync_session_factory(),
            "storage": get_storage_backend_instance(),
            "vision_ocr_fn": vision_ocr_fn,
        }
        kwargs = {k: v for k, v in candidates.items() if k in sig.parameters}
        result = await _maybe_await(enqueue_fn(**kwargs))
        return str(result) if result is not None else None

    try:
        from app.workers import ingestion_runner
    except ImportError:
        logger.exception("Ingestion runner module unavailable for document %s", document_id)
        return None

    runner_fn = getattr(ingestion_runner, "run_document_ingestion", None)
    if runner_fn is None:
        logger.error("run_document_ingestion missing from app.workers.ingestion_runner")
        return None

    try:
        sig = inspect.signature(runner_fn)
        candidates = {
            "document_id": document_id,
            "job_id": job_id,
            "workspace_id": workspace_id,
            "session_factory": get_sync_session_factory(),
            "storage": get_storage_backend_instance(),
            "force_ocr": force_ocr,
            "vision_ocr_fn": vision_ocr_fn,
        }
        kwargs = {k: v for k, v in candidates.items() if k in sig.parameters}
        if inspect.iscoroutinefunction(runner_fn):
            await runner_fn(**kwargs)
        else:
            await asyncio.to_thread(runner_fn, **kwargs)
    except Exception:
        logger.exception("In-process document ingestion failed for document %s", document_id)
    return None


async def cancel_processing_job(
    *,
    job_id: UUID,
    db: AsyncSession,
) -> tuple[str, bool]:
    """Cancel a QUEUED or RUNNING processing job across execution modes."""
    job = await db.get(ProcessingJob, job_id)
    if job is None:
        raise NotFoundError(f"Processing job {job_id} not found.")

    terminal_statuses = {"COMPLETED", "PARTIAL_SUCCESS", "FAILED", "CANCELLED"}
    if job.status in terminal_statuses:
        return job.status, False

    settings = get_settings()
    cancelled = False

    if settings.EXECUTION_MODE == "local":
        try:
            manager = _get_local_job_manager()
            cancel_fn = getattr(manager, "cancel_job", None)
            if cancel_fn is not None:
                sig = inspect.signature(cancel_fn)
                kwargs: dict[str, Any] = {}
                if "session_factory" in sig.parameters:
                    kwargs["session_factory"] = get_sync_session_factory()
                cancelled = bool(await _maybe_await(cancel_fn(job_id, **kwargs)))
        except DependencyUnavailableError:
            cancelled = False

        await db.refresh(job)
        if job.status == "CANCELLED":
            return job.status, True
        if job.status == "QUEUED":
            job.status = "CANCELLED"
            job.current_stage = "DONE"
            job.completed_at = utc_now()
            await db.commit()
            await db.refresh(job)
            return job.status, True
        return job.status, cancelled

    if settings.EXECUTION_MODE == "celery" and job.celery_task_id:
        try:
            from app.workers.celery_app import celery_app

            if celery_app is not None and hasattr(celery_app, "control"):
                celery_app.control.revoke(job.celery_task_id, terminate=False)
        except Exception:
            logger.warning("Best-effort Celery revoke failed for job %s", job_id)

    if job.status in {"QUEUED", "RUNNING"}:
        job.status = "CANCELLED"
        job.current_stage = "DONE"
        job.completed_at = utc_now()
        await db.commit()
        await db.refresh(job)
        cancelled = True

    return job.status, cancelled
