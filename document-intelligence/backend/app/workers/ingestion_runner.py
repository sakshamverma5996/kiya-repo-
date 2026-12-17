"""Durable, idempotent, batch-streaming document ingestion runner."""

from __future__ import annotations

import asyncio
import importlib
import logging
import time
import uuid
from collections.abc import Callable, Iterable
from datetime import datetime, timezone
from typing import Any
from uuid import UUID

from app.core.config import get_settings
from app.services.document.pipeline import DocumentProcessingPipeline
from app.services.document.router import UnsupportedFormatError
from app.services.document.storage import StorageBackend
from app.services.extraction.pdf_extractor import IngestionCancelledError
from app.workers.job_state import (
    NON_RETRYABLE_TERMINAL_STATUSES,
    InvalidJobStateTransitionError,
    transition_job_state,
)

logger = logging.getLogger(__name__)

COMPLETED_COVERAGE_STATUSES: frozenset[str] = frozenset(
    {"INDEXED", "OCR_APPLIED", "SKIPPED"}
)


class TransientIngestionError(RuntimeError):
    """Retryable ingestion failure (network, DB disconnect, timeout, soft time limit)."""

    def __init__(self, message: str, *, original_exc: BaseException | None = None) -> None:
        super().__init__(message)
        self.original_exc = original_exc


class PermanentIngestionError(RuntimeError):
    """Non-retryable ingestion failure (corrupt file, unsupported format, missing blob)."""

    def __init__(self, message: str, *, original_exc: BaseException | None = None) -> None:
        super().__init__(message)
        self.original_exc = original_exc


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _to_uuid(value: str | UUID) -> UUID:
    return value if isinstance(value, UUID) else UUID(str(value))


def _model_to_dict(obj: Any) -> dict[str, Any] | None:
    if obj is None:
        return None
    if isinstance(obj, dict):
        return obj
    if hasattr(obj, "model_dump"):
        return obj.model_dump()
    if hasattr(obj, "dict"):
        return obj.dict()
    return dict(obj)


def _resolve_metadata_attr(model_cls: type[Any]) -> str:
    try:
        from sqlalchemy import inspect as sa_inspect

        mapper = sa_inspect(model_cls).mapper
        for col_attr in mapper.column_attrs:
            if any(col.name == "metadata" for col in col_attr.columns):
                return str(col_attr.key)
    except Exception:
        pass

    for candidate in (
        "metadata_",
        "doc_metadata",
        "page_metadata",
        "element_metadata",
        "extra_metadata",
        "meta",
        "metadata",
    ):
        if hasattr(model_cls, candidate):
            return candidate
    return "metadata"


def _load_orm_models() -> tuple[type[Any], type[Any], type[Any], type[Any], type[Any]]:
    models_pkg = importlib.import_module("app.models")
    required = ("Document", "Page", "DocumentElement", "CoverageRecord", "ProcessingJob")
    resolved: dict[str, type[Any]] = {}

    for name in required:
        if hasattr(models_pkg, name):
            resolved[name] = getattr(models_pkg, name)

    if len(resolved) < len(required):
        for submod_name in (
            "app.models.entities",
            "app.models.document",
            "app.models.page",
            "app.models.element",
            "app.models.coverage",
            "app.models.job",
        ):
            try:
                submod = importlib.import_module(submod_name)
            except ImportError:
                continue
            for name in required:
                if name not in resolved and hasattr(submod, name):
                    resolved[name] = getattr(submod, name)

    missing = [name for name in required if name not in resolved]
    if missing:
        raise ImportError(f"Could not locate ORM model(s): {', '.join(missing)}")

    return (
        resolved["Document"],
        resolved["Page"],
        resolved["DocumentElement"],
        resolved["CoverageRecord"],
        resolved["ProcessingJob"],
    )


def _log_ingestion_event(
    level: int,
    message: str,
    *,
    job_id: UUID | str,
    document_id: UUID | str,
    task_id: str | None = None,
    stage: str | None = None,
    page_range: str | None = None,
    retry_count: int = 0,
    failure_reason: str | None = None,
    duration_ms: float | None = None,
) -> None:
    extra: dict[str, Any] = {
        "job_id": str(job_id),
        "document_id": str(document_id),
        "retry_count": retry_count,
    }
    if task_id is not None:
        extra["task_id"] = task_id
    if stage is not None:
        extra["stage"] = stage
    if page_range is not None:
        extra["page_range"] = page_range
    if failure_reason is not None:
        extra["failure_reason"] = failure_reason[:500]
    if duration_ms is not None:
        extra["duration_ms"] = round(duration_ms, 2)
    logger.log(level, message, extra=extra)


def classify_ingestion_exception(
    exc: BaseException,
) -> TransientIngestionError | PermanentIngestionError:
    """Classify an exception into retryable (transient) or permanent."""
    if isinstance(exc, (TransientIngestionError, PermanentIngestionError)):
        return exc

    exc_type_name = type(exc).__name__
    exc_module = type(exc).__module__ or ""

    # Celery SoftTimeLimitExceeded is transient up to max_retries
    if exc_type_name == "SoftTimeLimitExceeded":
        return TransientIngestionError(str(exc), original_exc=exc)

    # Permanent format/input/path/state errors must never be retried
    if isinstance(
        exc,
        (
            UnsupportedFormatError,
            FileNotFoundError,
            IsADirectoryError,
            InvalidJobStateTransitionError,
            ValueError,
        ),
    ):
        return PermanentIngestionError(str(exc), original_exc=exc)

    if "fitz" in exc_module or "pymupdf" in exc_module:
        return PermanentIngestionError(str(exc), original_exc=exc)

    try:
        from sqlalchemy.exc import IntegrityError, InterfaceError, OperationalError

        if isinstance(exc, IntegrityError):
            return PermanentIngestionError(str(exc), original_exc=exc)
        if isinstance(exc, (OperationalError, InterfaceError)):
            return TransientIngestionError(str(exc), original_exc=exc)
    except ImportError:
        pass

    if isinstance(exc, (TimeoutError, ConnectionError, OSError)):
        return TransientIngestionError(str(exc), original_exc=exc)

    # Unknown runtime errors default to permanent so corrupt inputs don't burn retry budget
    return PermanentIngestionError(str(exc), original_exc=exc)


def _resolve_error_type_name(exc: BaseException) -> str:
    orig = getattr(exc, "original_exc", None)
    return type(orig).__name__ if orig is not None else type(exc).__name__


def _build_batch_orm_objects(
    document: Any,
    pages: list[Any],
    coverage_items: list[Any],
    *,
    Page: type[Any],
    DocumentElement: type[Any],
    CoverageRecord: type[Any],
    page_meta_attr: str,
    elem_meta_attr: str,
) -> tuple[list[Any], list[Any], list[Any], set[int]]:
    """Convert batch DTOs to ORM objects while enforcing page coverage parity."""
    page_numbers: set[int] = set()
    page_id_by_number: dict[int, UUID] = {}
    page_objects: list[Any] = []
    element_objects: list[Any] = []

    for page_dto in pages:
        page_numbers.add(page_dto.page_number)
        page_id = uuid.uuid4()
        page_id_by_number[page_dto.page_number] = page_id
        page_kwargs: dict[str, Any] = {
            "id": page_id,
            "workspace_id": document.workspace_id,
            "document_id": document.id,
            "page_number": page_dto.page_number,
            "sheet_name": page_dto.sheet_name,
            "extraction_method": page_dto.extraction_method,
            "raw_text": page_dto.raw_text,
            "width": page_dto.width,
            "height": page_dto.height,
            "rendered_image_uri": page_dto.rendered_image_uri,
            "ocr_confidence": page_dto.ocr_confidence,
            page_meta_attr: dict(page_dto.metadata or {}),
        }
        page_objects.append(Page(**page_kwargs))

        for el_dto in page_dto.elements:
            el_kwargs: dict[str, Any] = {
                "id": _to_uuid(el_dto.element_id),
                "workspace_id": document.workspace_id,
                "document_id": document.id,
                "page_id": page_id,
                "page_number": page_dto.page_number,
                "element_index": el_dto.element_index,
                "element_type": el_dto.element_type,
                "content_text": el_dto.content_text,
                "bbox": _model_to_dict(el_dto.bbox),
                "spreadsheet_ref": _model_to_dict(el_dto.spreadsheet_ref),
                "confidence": float(el_dto.confidence),
                elem_meta_attr: dict(el_dto.metadata or {}),
            }
            element_objects.append(DocumentElement(**el_kwargs))

    coverage_objects: list[Any] = []
    seen_pages: set[int] = set()
    for cov_dto in coverage_items:
        page_numbers.add(cov_dto.page_number)
        seen_pages.add(cov_dto.page_number)
        coverage_objects.append(
            CoverageRecord(
                id=uuid.uuid4(),
                workspace_id=document.workspace_id,
                document_id=document.id,
                page_id=page_id_by_number.get(cov_dto.page_number),
                page_number=cov_dto.page_number,
                sheet_name=cov_dto.sheet_name,
                status=cov_dto.status,
                elements_extracted=cov_dto.element_count,
                evidence_extracted=0,
                error_reason=cov_dto.error_reason,
            )
        )

    for page_dto in pages:
        if page_dto.page_number not in seen_pages:
            coverage_objects.append(
                CoverageRecord(
                    id=uuid.uuid4(),
                    workspace_id=document.workspace_id,
                    document_id=document.id,
                    page_id=page_id_by_number.get(page_dto.page_number),
                    page_number=page_dto.page_number,
                    sheet_name=page_dto.sheet_name,
                    status="INDEXED" if page_dto.raw_text else "SKIPPED",
                    elements_extracted=len(page_dto.elements),
                    evidence_extracted=0,
                    error_reason=(
                        None if page_dto.raw_text else "Page yielded no extractable text"
                    ),
                )
            )

    return page_objects, element_objects, coverage_objects, page_numbers


def _compute_counters_from_coverage(
    coverage_records: Iterable[Any],
    expected_total_units: int,
    warnings: list[str] | None = None,
) -> dict[str, Any]:
    """Compute exact page outcomes and enforce completion/partial/failed rules."""
    records = list(coverage_records)
    indexed_count = sum(1 for r in records if r.status == "INDEXED")
    ocr_count = sum(1 for r in records if r.status == "OCR_APPLIED")
    skipped_count = sum(1 for r in records if r.status == "SKIPPED")
    failed_items = [r for r in records if r.status == "FAILED"]
    failed_count = len(failed_items)

    completed_ok = indexed_count + ocr_count + skipped_count
    effective_total = max(expected_total_units, completed_ok + failed_count)
    remaining_count = max(0, effective_total - (completed_ok + failed_count))

    if effective_total == 0 or (
        completed_ok == 0 and (failed_count > 0 or remaining_count > 0)
    ):
        job_status = "FAILED"
        doc_status = "FAILED"
    elif failed_count > 0 or remaining_count > 0:
        job_status = "PARTIAL_SUCCESS"
        doc_status = "PARTIAL_SUCCESS"
    else:
        job_status = "COMPLETED"
        doc_status = "INDEXED"

    error_details: dict[str, Any] | None = None
    if job_status != "COMPLETED":
        error_details = {
            "warnings": list(warnings or []),
            "failed_pages": sorted(r.page_number for r in failed_items),
            "remaining_pages": remaining_count,
        }

    return {
        "total_units": effective_total,
        "processed_units": completed_ok,
        "failed_units": failed_count,
        "skipped_units": skipped_count,
        "remaining_units": remaining_count,
        "job_status": job_status,
        "doc_status": doc_status,
        "error_details": error_details,
    }


def _compute_final_statuses(result: Any) -> tuple[str, str, int, int, dict[str, Any] | None]:
    """Legacy-compatible helper preserving direct DTO summary semantics."""
    stats = _compute_counters_from_coverage(
        result.coverage_items,
        len(result.coverage_items),
        warnings=list(getattr(result, "warnings", []) or []),
    )
    return (
        stats["job_status"],
        stats["doc_status"],
        stats["processed_units"],
        stats["failed_units"],
        stats["error_details"],
    )


def _should_skip_already_indexed(
    document: Any,
    coverage_records: list[Any],
    *,
    allow_reprocess: bool,
) -> bool:
    if allow_reprocess or document.ingestion_status != "INDEXED" or document.page_count <= 0:
        return False
    stats = _compute_counters_from_coverage(coverage_records, document.page_count)
    return stats["job_status"] == "COMPLETED"


def _persist_batch_sync(
    session: Any,
    *,
    document: Any,
    job: Any,
    batch_start: int,
    batch_end: int,
    total_pages: int,
    pages: list[Any],
    coverage_items: list[Any],
    Page: type[Any],
    DocumentElement: type[Any],
    CoverageRecord: type[Any],
    page_meta_attr: str,
    elem_meta_attr: str,
) -> tuple[int, int]:
    from sqlalchemy import delete, select

    page_objects, element_objects, coverage_objects, batch_page_numbers = (
        _build_batch_orm_objects(
            document,
            pages,
            coverage_items,
            Page=Page,
            DocumentElement=DocumentElement,
            CoverageRecord=CoverageRecord,
            page_meta_attr=page_meta_attr,
            elem_meta_attr=elem_meta_attr,
        )
    )

    if batch_page_numbers:
        session.execute(
            delete(CoverageRecord).where(
                CoverageRecord.document_id == document.id,
                CoverageRecord.page_number.in_(batch_page_numbers),
            )
        )
        session.execute(
            delete(DocumentElement).where(
                DocumentElement.document_id == document.id,
                DocumentElement.page_number.in_(batch_page_numbers),
            )
        )
        session.execute(
            delete(Page).where(
                Page.document_id == document.id,
                Page.page_number.in_(batch_page_numbers),
            )
        )
        session.flush()

    if page_objects:
        session.add_all(page_objects)
        session.flush()
    if element_objects:
        session.add_all(element_objects)
        session.flush()
    if coverage_objects:
        session.add_all(coverage_objects)
        session.flush()

    persisted_cov = list(
        session.scalars(
            select(CoverageRecord).where(CoverageRecord.document_id == document.id)
        ).all()
    )
    completed_ok = sum(
        1 for r in persisted_cov if r.status in COMPLETED_COVERAGE_STATUSES
    )
    failed_count = sum(1 for r in persisted_cov if r.status == "FAILED")

    effective_total = max(total_pages, document.page_count or 0, completed_ok + failed_count)
    document.page_count = effective_total
    ratio = (completed_ok + failed_count) / max(effective_total, 1)
    transition_job_state(
        job,
        "RUNNING",
        current_stage="PARSING",
        progress_percent=min(90.0, round(5.0 + 85.0 * ratio, 2)),
        total_units=effective_total,
        processed_units=completed_ok,
        failed_units=failed_count,
    )
    session.commit()
    return completed_ok, failed_count


async def _persist_batch_async(
    session: Any,
    *,
    document: Any,
    job: Any,
    batch_start: int,
    batch_end: int,
    total_pages: int,
    pages: list[Any],
    coverage_items: list[Any],
    Page: type[Any],
    DocumentElement: type[Any],
    CoverageRecord: type[Any],
    page_meta_attr: str,
    elem_meta_attr: str,
) -> tuple[int, int]:
    from sqlalchemy import delete, select

    page_objects, element_objects, coverage_objects, batch_page_numbers = (
        _build_batch_orm_objects(
            document,
            pages,
            coverage_items,
            Page=Page,
            DocumentElement=DocumentElement,
            CoverageRecord=CoverageRecord,
            page_meta_attr=page_meta_attr,
            elem_meta_attr=elem_meta_attr,
        )
    )

    if batch_page_numbers:
        await session.execute(
            delete(CoverageRecord).where(
                CoverageRecord.document_id == document.id,
                CoverageRecord.page_number.in_(batch_page_numbers),
            )
        )
        await session.execute(
            delete(DocumentElement).where(
                DocumentElement.document_id == document.id,
                DocumentElement.page_number.in_(batch_page_numbers),
            )
        )
        await session.execute(
            delete(Page).where(
                Page.document_id == document.id,
                Page.page_number.in_(batch_page_numbers),
            )
        )
        await session.flush()

    if page_objects:
        session.add_all(page_objects)
        await session.flush()
    if element_objects:
        session.add_all(element_objects)
        await session.flush()
    if coverage_objects:
        session.add_all(coverage_objects)
        await session.flush()

    res = await session.scalars(
        select(CoverageRecord).where(CoverageRecord.document_id == document.id)
    )
    persisted_cov = list(res.all())
    completed_ok = sum(
        1 for r in persisted_cov if r.status in COMPLETED_COVERAGE_STATUSES
    )
    failed_count = sum(1 for r in persisted_cov if r.status == "FAILED")

    effective_total = max(total_pages, document.page_count or 0, completed_ok + failed_count)
    document.page_count = effective_total
    ratio = (completed_ok + failed_count) / max(effective_total, 1)
    transition_job_state(
        job,
        "RUNNING",
        current_stage="PARSING",
        progress_percent=min(90.0, round(5.0 + 85.0 * ratio, 2)),
        total_units=effective_total,
        processed_units=completed_ok,
        failed_units=failed_count,
    )
    await session.commit()
    return completed_ok, failed_count


def _build_failure_details(
    exc: BaseException,
    *,
    retry_count: int,
    retryable: bool,
    remaining_pages: int,
    failed_pages: list[int],
) -> dict[str, Any]:
    return {
        "error_type": _resolve_error_type_name(exc),
        "message": str(exc),
        "retry_count": retry_count,
        "retryable": retryable,
        "retry_stage": "RETRY_WAIT" if retryable else "FAILED",
        "remaining_pages": remaining_pages,
        "failed_pages": failed_pages,
    }


def _build_cancel_details(
    *,
    remaining_pages: int,
    failed_pages: list[int],
) -> dict[str, Any]:
    return {
        "message": "Document ingestion cancelled",
        "cancelled": True,
        "remaining_pages": remaining_pages,
        "failed_pages": failed_pages,
    }


def _run_sync_session(
    session_factory: Callable[[], Any],
    doc_uuid: UUID,
    job_uuid: UUID,
    storage: StorageBackend,
    force_ocr: bool,
    *,
    task_id: str | None = None,
    retry_count: int = 0,
    allow_reprocess: bool = False,
    raise_on_transient: bool = False,
    cancel_check: Callable[[], bool] | None = None,
    vision_ocr_fn: Callable[[bytes, int], tuple[str, float]] | None = None,
) -> None:
    from sqlalchemy import delete, select

    settings = get_settings()
    batch_size = max(1, int(settings.INGESTION_BATCH_PAGES))
    Document, Page, DocumentElement, CoverageRecord, ProcessingJob = _load_orm_models()
    page_meta_attr = _resolve_metadata_attr(Page)
    elem_meta_attr = _resolve_metadata_attr(DocumentElement)
    started_monotonic = time.monotonic()

    with session_factory() as session:
        job = session.scalars(
            select(ProcessingJob)
            .where(ProcessingJob.id == job_uuid)
            .with_for_update()
        ).first()
        document = session.scalars(
            select(Document).where(Document.id == doc_uuid).with_for_update()
        ).first()
        if job is None:
            raise ValueError(f"ProcessingJob {job_uuid} not found")
        if document is None:
            raise ValueError(f"Document {doc_uuid} not found")

        if job.status in NON_RETRYABLE_TERMINAL_STATUSES:
            _log_ingestion_event(
                logging.INFO,
                "Duplicate task skipped for terminal job status=%s",
                job_id=job_uuid,
                document_id=doc_uuid,
                task_id=task_id,
                stage="IDEMPOTENT_SKIP",
                retry_count=retry_count,
            )
            return

        existing_cov = list(
            session.scalars(
                select(CoverageRecord).where(CoverageRecord.document_id == doc_uuid)
            ).all()
        )
        if _should_skip_already_indexed(
            document, existing_cov, allow_reprocess=allow_reprocess
        ):
            if job.status == "QUEUED":
                transition_job_state(job, "RUNNING", current_stage="PARSING")
            transition_job_state(
                job,
                "COMPLETED",
                current_stage="DONE",
                progress_percent=100.0,
                total_units=document.page_count,
                processed_units=document.page_count,
                failed_units=0,
                clear_error_details=True,
            )
            session.commit()
            _log_ingestion_event(
                logging.INFO,
                "Skipped re-extraction for already INDEXED document",
                job_id=job_uuid,
                document_id=doc_uuid,
                task_id=task_id,
                stage="IDEMPOTENT_SKIP",
                retry_count=retry_count,
                duration_ms=(time.monotonic() - started_monotonic) * 1000.0,
            )
            return

        if allow_reprocess and existing_cov:
            session.execute(
                delete(CoverageRecord).where(CoverageRecord.document_id == doc_uuid)
            )
            session.execute(
                delete(DocumentElement).where(DocumentElement.document_id == doc_uuid)
            )
            session.execute(delete(Page).where(Page.document_id == doc_uuid))
            existing_cov = []

        if task_id:
            job.celery_task_id = task_id
        transition_job_state(
            job,
            "RUNNING",
            current_stage="PARSING",
            progress_percent=max(float(job.progress_percent or 0.0), 5.0),
        )
        document.ingestion_status = "PROCESSING"
        session.commit()

        completed_pages = {
            int(r.page_number)
            for r in existing_cov
            if r.status in COMPLETED_COVERAGE_STATUSES
        }
        _log_ingestion_event(
            logging.INFO,
            "Document ingestion started",
            job_id=job_uuid,
            document_id=doc_uuid,
            task_id=task_id,
            stage="PARSING",
            retry_count=retry_count,
        )

        collected_warnings: list[str] = []
        pipeline = DocumentProcessingPipeline()

        try:
            if cancel_check is not None and cancel_check():
                raise IngestionCancelledError("Ingestion cancelled before extraction")

            local_path = storage.resolve_local_path(document.storage_uri)
            raw_bytes: bytes | None = None
            if local_path is None:
                raw_bytes = storage.read_bytes(document.storage_uri)

            def _on_batch(
                b_start: int,
                b_end: int,
                total_pages: int,
                batch_pages: list[Any],
                batch_cov: list[Any],
                batch_warnings: list[str],
            ) -> None:
                batch_t0 = time.monotonic()
                if batch_warnings:
                    collected_warnings.extend(batch_warnings)
                _persist_batch_sync(
                    session,
                    document=document,
                    job=job,
                    batch_start=b_start,
                    batch_end=b_end,
                    total_pages=total_pages,
                    pages=batch_pages,
                    coverage_items=batch_cov,
                    Page=Page,
                    DocumentElement=DocumentElement,
                    CoverageRecord=CoverageRecord,
                    page_meta_attr=page_meta_attr,
                    elem_meta_attr=elem_meta_attr,
                )
                _log_ingestion_event(
                    logging.INFO,
                    "Committed ingestion batch",
                    job_id=job_uuid,
                    document_id=doc_uuid,
                    task_id=task_id,
                    stage="BATCH_COMMIT",
                    page_range=f"{b_start}-{b_end}",
                    retry_count=retry_count,
                    duration_ms=(time.monotonic() - batch_t0) * 1000.0,
                )

            result = pipeline.process_bytes(
                workspace_id=document.workspace_id,
                document_id=document.id,
                data=raw_bytes,
                filename=document.filename,
                force_ocr=force_ocr,
                storage=storage,
                file_path=local_path,
                claimed_mime=document.mime_type,
                batch_pages=batch_size,
                skip_pages=completed_pages or None,
                batch_callback=_on_batch,
                cancel_check=cancel_check,
                vision_ocr_fn=vision_ocr_fn,
            )

            if result.warnings:
                collected_warnings.extend(result.warnings)

            # Non-PDF extractors return all pages on result; persist them in bounded batches
            if result.pages or result.coverage_items:
                total_items = max(result.total_units, len(result.pages), len(result.coverage_items))
                for start_idx in range(0, max(len(result.pages), len(result.coverage_items)), batch_size):
                    if cancel_check is not None and cancel_check():
                        raise IngestionCancelledError(
                            "Ingestion cancelled between persistence batches"
                        )
                    end_idx = start_idx + batch_size
                    chunk_pages = [
                        p for p in result.pages[start_idx:end_idx]
                        if p.page_number not in completed_pages
                    ]
                    chunk_cov = [
                        c for c in result.coverage_items[start_idx:end_idx]
                        if c.page_number not in completed_pages
                    ]
                    if chunk_pages or chunk_cov:
                        _persist_batch_sync(
                            session,
                            document=document,
                            job=job,
                            batch_start=start_idx + 1,
                            batch_end=min(end_idx, total_items),
                            total_pages=total_items,
                            pages=chunk_pages,
                            coverage_items=chunk_cov,
                            Page=Page,
                            DocumentElement=DocumentElement,
                            CoverageRecord=CoverageRecord,
                            page_meta_attr=page_meta_attr,
                            elem_meta_attr=elem_meta_attr,
                        )

            all_cov = list(
                session.scalars(
                    select(CoverageRecord).where(CoverageRecord.document_id == doc_uuid)
                ).all()
            )
            stats = _compute_counters_from_coverage(
                all_cov,
                max(result.total_units, document.page_count or 0),
                warnings=collected_warnings,
            )

            document.page_count = stats["total_units"]
            document.mime_type = result.detected_mime_type
            if result.detected_extension and result.detected_extension != "unknown":
                document.file_extension = result.detected_extension
            document.ingestion_status = stats["doc_status"]

            final_progress = (
                100.0
                if stats["job_status"] == "COMPLETED"
                else round(
                    (stats["processed_units"] / max(stats["total_units"], 1)) * 100.0,
                    2,
                )
            )
            transition_job_state(
                job,
                stats["job_status"],
                current_stage="DONE",
                progress_percent=final_progress,
                total_units=stats["total_units"],
                processed_units=stats["processed_units"],
                failed_units=stats["failed_units"],
                error_details=stats["error_details"],
                clear_error_details=(stats["job_status"] == "COMPLETED"),
            )
            session.commit()
            _log_ingestion_event(
                logging.INFO,
                f"Document ingestion finished with status={stats['job_status']}",
                job_id=job_uuid,
                document_id=doc_uuid,
                task_id=task_id,
                stage="DONE",
                retry_count=retry_count,
                duration_ms=(time.monotonic() - started_monotonic) * 1000.0,
            )
        except IngestionCancelledError:
            session.rollback()
            job = session.get(ProcessingJob, job_uuid)
            document = session.get(Document, doc_uuid)

            committed_cov = list(
                session.scalars(
                    select(CoverageRecord).where(CoverageRecord.document_id == doc_uuid)
                ).all()
            )
            done_ok = sum(1 for r in committed_cov if r.status in COMPLETED_COVERAGE_STATUSES)
            failed_rows = [r for r in committed_cov if r.status == "FAILED"]
            expected_total = max(
                document.page_count if document else 0, done_ok + len(failed_rows)
            )
            remaining = max(0, expected_total - (done_ok + len(failed_rows)))

            if job is not None and job.status not in NON_RETRYABLE_TERMINAL_STATUSES:
                transition_job_state(
                    job,
                    "CANCELLED",
                    current_stage="DONE",
                    total_units=expected_total,
                    processed_units=done_ok,
                    failed_units=len(failed_rows),
                    error_details=_build_cancel_details(
                        remaining_pages=remaining,
                        failed_pages=sorted(r.page_number for r in failed_rows),
                    ),
                )
            if document is not None:
                document.ingestion_status = "FAILED"
            session.commit()
            _log_ingestion_event(
                logging.INFO,
                "Document ingestion cancelled",
                job_id=job_uuid,
                document_id=doc_uuid,
                task_id=task_id,
                stage="CANCELLED",
                retry_count=retry_count,
                duration_ms=(time.monotonic() - started_monotonic) * 1000.0,
            )
            return
        except Exception as exc:
            classified = classify_ingestion_exception(exc)
            session.rollback()
            job = session.get(ProcessingJob, job_uuid)
            document = session.get(Document, doc_uuid)

            committed_cov = list(
                session.scalars(
                    select(CoverageRecord).where(CoverageRecord.document_id == doc_uuid)
                ).all()
            )
            done_ok = sum(1 for r in committed_cov if r.status in COMPLETED_COVERAGE_STATUSES)
            failed_rows = [r for r in committed_cov if r.status == "FAILED"]
            expected_total = max(document.page_count if document else 0, done_ok + len(failed_rows))
            remaining = max(0, expected_total - (done_ok + len(failed_rows)))

            is_transient = isinstance(classified, TransientIngestionError)
            should_retry = is_transient and raise_on_transient

            details = _build_failure_details(
                classified,
                retry_count=retry_count,
                retryable=should_retry,
                remaining_pages=remaining,
                failed_pages=sorted(r.page_number for r in failed_rows),
            )

            if job is not None:
                if should_retry:
                    transition_job_state(
                        job,
                        "RUNNING",
                        current_stage="PARSING",
                        total_units=expected_total,
                        processed_units=done_ok,
                        failed_units=len(failed_rows),
                        error_details=details,
                    )
                else:
                    transition_job_state(
                        job,
                        "FAILED",
                        current_stage="DONE",
                        total_units=expected_total,
                        processed_units=done_ok,
                        failed_units=len(failed_rows),
                        error_details=details,
                    )
            if document is not None and not should_retry:
                document.ingestion_status = "FAILED"
            session.commit()

            _log_ingestion_event(
                logging.WARNING if should_retry else logging.ERROR,
                "Transient ingestion error; scheduling retry"
                if should_retry
                else "Document ingestion failed",
                job_id=job_uuid,
                document_id=doc_uuid,
                task_id=task_id,
                stage="RETRY_WAIT" if should_retry else "FAILED",
                retry_count=retry_count,
                failure_reason=str(classified),
                duration_ms=(time.monotonic() - started_monotonic) * 1000.0,
            )
            if should_retry:
                raise classified from exc


async def _run_async_session(
    session_factory: Callable[[], Any],
    doc_uuid: UUID,
    job_uuid: UUID,
    storage: StorageBackend,
    force_ocr: bool,
    *,
    task_id: str | None = None,
    retry_count: int = 0,
    allow_reprocess: bool = False,
    raise_on_transient: bool = False,
    cancel_check: Callable[[], bool] | None = None,
    vision_ocr_fn: Callable[[bytes, int], tuple[str, float]] | None = None,
) -> None:
    from sqlalchemy import delete, select

    settings = get_settings()
    batch_size = max(1, int(settings.INGESTION_BATCH_PAGES))
    Document, Page, DocumentElement, CoverageRecord, ProcessingJob = _load_orm_models()
    page_meta_attr = _resolve_metadata_attr(Page)
    elem_meta_attr = _resolve_metadata_attr(DocumentElement)
    started_monotonic = time.monotonic()

    async with session_factory() as session:
        job = (
            await session.scalars(
                select(ProcessingJob)
                .where(ProcessingJob.id == job_uuid)
                .with_for_update()
            )
        ).first()
        document = (
            await session.scalars(
                select(Document).where(Document.id == doc_uuid).with_for_update()
            )
        ).first()
        if job is None:
            raise ValueError(f"ProcessingJob {job_uuid} not found")
        if document is None:
            raise ValueError(f"Document {doc_uuid} not found")

        if job.status in NON_RETRYABLE_TERMINAL_STATUSES:
            _log_ingestion_event(
                logging.INFO,
                "Duplicate task skipped for terminal job",
                job_id=job_uuid,
                document_id=doc_uuid,
                task_id=task_id,
                stage="IDEMPOTENT_SKIP",
                retry_count=retry_count,
            )
            return

        existing_cov = list(
            (
                await session.scalars(
                    select(CoverageRecord).where(CoverageRecord.document_id == doc_uuid)
                )
            ).all()
        )
        if _should_skip_already_indexed(
            document, existing_cov, allow_reprocess=allow_reprocess
        ):
            if job.status == "QUEUED":
                transition_job_state(job, "RUNNING", current_stage="PARSING")
            transition_job_state(
                job,
                "COMPLETED",
                current_stage="DONE",
                progress_percent=100.0,
                total_units=document.page_count,
                processed_units=document.page_count,
                failed_units=0,
                clear_error_details=True,
            )
            await session.commit()
            return

        if allow_reprocess and existing_cov:
            await session.execute(
                delete(CoverageRecord).where(CoverageRecord.document_id == doc_uuid)
            )
            await session.execute(
                delete(DocumentElement).where(DocumentElement.document_id == doc_uuid)
            )
            await session.execute(delete(Page).where(Page.document_id == doc_uuid))
            existing_cov = []

        if task_id:
            job.celery_task_id = task_id
        transition_job_state(
            job,
            "RUNNING",
            current_stage="PARSING",
            progress_percent=max(float(job.progress_percent or 0.0), 5.0),
        )
        document.ingestion_status = "PROCESSING"
        await session.commit()

        completed_pages = {
            int(r.page_number)
            for r in existing_cov
            if r.status in COMPLETED_COVERAGE_STATUSES
        }

        try:
            if cancel_check is not None and cancel_check():
                raise IngestionCancelledError("Ingestion cancelled before extraction")

            local_path = storage.resolve_local_path(document.storage_uri)
            raw_bytes: bytes | None = None
            if local_path is None:
                raw_bytes = await asyncio.to_thread(storage.read_bytes, document.storage_uri)

            pipeline = DocumentProcessingPipeline()
            result = await asyncio.to_thread(
                pipeline.process_bytes,
                document.workspace_id,
                document.id,
                raw_bytes,
                document.filename,
                force_ocr,
                storage,
                file_path=local_path,
                claimed_mime=document.mime_type,
                batch_pages=batch_size,
                skip_pages=completed_pages or None,
                cancel_check=cancel_check,
                vision_ocr_fn=vision_ocr_fn,
            )

            total_items = max(result.total_units, len(result.pages), len(result.coverage_items))
            for start_idx in range(0, max(len(result.pages), len(result.coverage_items)), batch_size):
                if cancel_check is not None and cancel_check():
                    raise IngestionCancelledError(
                        "Ingestion cancelled between persistence batches"
                    )
                end_idx = start_idx + batch_size
                chunk_pages = [
                    p for p in result.pages[start_idx:end_idx]
                    if p.page_number not in completed_pages
                ]
                chunk_cov = [
                    c for c in result.coverage_items[start_idx:end_idx]
                    if c.page_number not in completed_pages
                ]
                if chunk_pages or chunk_cov:
                    await _persist_batch_async(
                        session,
                        document=document,
                        job=job,
                        batch_start=start_idx + 1,
                        batch_end=min(end_idx, total_items),
                        total_pages=total_items,
                        pages=chunk_pages,
                        coverage_items=chunk_cov,
                        Page=Page,
                        DocumentElement=DocumentElement,
                        CoverageRecord=CoverageRecord,
                        page_meta_attr=page_meta_attr,
                        elem_meta_attr=elem_meta_attr,
                    )

            all_cov = list(
                (
                    await session.scalars(
                        select(CoverageRecord).where(CoverageRecord.document_id == doc_uuid)
                    )
                ).all()
            )
            stats = _compute_counters_from_coverage(
                all_cov,
                max(result.total_units, document.page_count or 0),
                warnings=list(result.warnings or []),
            )

            document.page_count = stats["total_units"]
            document.mime_type = result.detected_mime_type
            if result.detected_extension and result.detected_extension != "unknown":
                document.file_extension = result.detected_extension
            document.ingestion_status = stats["doc_status"]

            final_progress = (
                100.0
                if stats["job_status"] == "COMPLETED"
                else round(
                    (stats["processed_units"] / max(stats["total_units"], 1)) * 100.0,
                    2,
                )
            )
            transition_job_state(
                job,
                stats["job_status"],
                current_stage="DONE",
                progress_percent=final_progress,
                total_units=stats["total_units"],
                processed_units=stats["processed_units"],
                failed_units=stats["failed_units"],
                error_details=stats["error_details"],
                clear_error_details=(stats["job_status"] == "COMPLETED"),
            )
            await session.commit()
            _log_ingestion_event(
                logging.INFO,
                f"Async document ingestion finished with status={stats['job_status']}",
                job_id=job_uuid,
                document_id=doc_uuid,
                task_id=task_id,
                stage="DONE",
                retry_count=retry_count,
                duration_ms=(time.monotonic() - started_monotonic) * 1000.0,
            )
        except IngestionCancelledError:
            await session.rollback()
            job = await session.get(ProcessingJob, job_uuid)
            document = await session.get(Document, doc_uuid)

            committed_cov = list(
                (
                    await session.scalars(
                        select(CoverageRecord).where(CoverageRecord.document_id == doc_uuid)
                    )
                ).all()
            )
            done_ok = sum(1 for r in committed_cov if r.status in COMPLETED_COVERAGE_STATUSES)
            failed_rows = [r for r in committed_cov if r.status == "FAILED"]
            expected_total = max(
                document.page_count if document else 0, done_ok + len(failed_rows)
            )
            remaining = max(0, expected_total - (done_ok + len(failed_rows)))

            if job is not None and job.status not in NON_RETRYABLE_TERMINAL_STATUSES:
                transition_job_state(
                    job,
                    "CANCELLED",
                    current_stage="DONE",
                    total_units=expected_total,
                    processed_units=done_ok,
                    failed_units=len(failed_rows),
                    error_details=_build_cancel_details(
                        remaining_pages=remaining,
                        failed_pages=sorted(r.page_number for r in failed_rows),
                    ),
                )
            if document is not None:
                document.ingestion_status = "FAILED"
            await session.commit()
            _log_ingestion_event(
                logging.INFO,
                "Async document ingestion cancelled",
                job_id=job_uuid,
                document_id=doc_uuid,
                task_id=task_id,
                stage="CANCELLED",
                retry_count=retry_count,
                duration_ms=(time.monotonic() - started_monotonic) * 1000.0,
            )
            return
        except Exception as exc:
            classified = classify_ingestion_exception(exc)
            await session.rollback()
            job = await session.get(ProcessingJob, job_uuid)
            document = await session.get(Document, doc_uuid)

            committed_cov = list(
                (
                    await session.scalars(
                        select(CoverageRecord).where(CoverageRecord.document_id == doc_uuid)
                    )
                ).all()
            )
            done_ok = sum(1 for r in committed_cov if r.status in COMPLETED_COVERAGE_STATUSES)
            failed_rows = [r for r in committed_cov if r.status == "FAILED"]
            expected_total = max(document.page_count if document else 0, done_ok + len(failed_rows))
            remaining = max(0, expected_total - (done_ok + len(failed_rows)))

            is_transient = isinstance(classified, TransientIngestionError)
            should_retry = is_transient and raise_on_transient
            details = _build_failure_details(
                classified,
                retry_count=retry_count,
                retryable=should_retry,
                remaining_pages=remaining,
                failed_pages=sorted(r.page_number for r in failed_rows),
            )
            if job is not None:
                if should_retry:
                    transition_job_state(
                        job,
                        "RUNNING",
                        current_stage="PARSING",
                        total_units=expected_total,
                        processed_units=done_ok,
                        failed_units=len(failed_rows),
                        error_details=details,
                    )
                else:
                    transition_job_state(
                        job,
                        "FAILED",
                        current_stage="DONE",
                        total_units=expected_total,
                        processed_units=done_ok,
                        failed_units=len(failed_rows),
                        error_details=details,
                    )
            if document is not None and not should_retry:
                document.ingestion_status = "FAILED"
            await session.commit()
            if should_retry:
                raise classified from exc


def finalize_failed_job(
    document_id: UUID | str,
    job_id: UUID | str,
    session_factory: Callable[[], Any],
    *,
    error: BaseException,
    retry_count: int = 0,
    task_id: str | None = None,
) -> None:
    """Persist terminal FAILED state after retry exhaustion while keeping partial progress."""
    from sqlalchemy import select

    doc_uuid = _to_uuid(document_id)
    job_uuid = _to_uuid(job_id)
    Document, _, _, CoverageRecord, ProcessingJob = _load_orm_models()

    with session_factory() as session:
        job = session.get(ProcessingJob, job_uuid)
        document = session.get(Document, doc_uuid)
        committed_cov = list(
            session.scalars(
                select(CoverageRecord).where(CoverageRecord.document_id == doc_uuid)
            ).all()
        )
        done_ok = sum(1 for r in committed_cov if r.status in COMPLETED_COVERAGE_STATUSES)
        failed_rows = [r for r in committed_cov if r.status == "FAILED"]
        expected_total = max(document.page_count if document else 0, done_ok + len(failed_rows))
        remaining = max(0, expected_total - (done_ok + len(failed_rows)))

        if job is not None and job.status not in NON_RETRYABLE_TERMINAL_STATUSES:
            details = _build_failure_details(
                error,
                retry_count=retry_count,
                retryable=False,
                remaining_pages=remaining,
                failed_pages=sorted(r.page_number for r in failed_rows),
            )
            transition_job_state(
                job,
                "FAILED",
                current_stage="DONE",
                total_units=expected_total,
                processed_units=done_ok,
                failed_units=len(failed_rows),
                error_details=details,
            )
        if document is not None:
            document.ingestion_status = "FAILED"
        session.commit()

    _log_ingestion_event(
        logging.ERROR,
        "Ingestion retries exhausted; job finalized as FAILED",
        job_id=job_uuid,
        document_id=doc_uuid,
        task_id=task_id,
        stage="FAILED",
        retry_count=retry_count,
        failure_reason=str(error),
    )


def _is_async_session_factory(session_factory: Any) -> bool:
    class_attr = getattr(session_factory, "class_", None)
    if class_attr is not None:
        return "AsyncSession" in getattr(class_attr, "__name__", "")
    kw = getattr(session_factory, "kw", None)
    if isinstance(kw, dict) and "bind" in kw:
        return "AsyncEngine" in type(kw["bind"]).__name__
    return False


def run_document_ingestion(
    document_id: UUID | str,
    job_id: UUID | str,
    session_factory: Callable[[], Any],
    storage: StorageBackend,
    force_ocr: bool = False,
    *,
    task_id: str | None = None,
    retry_count: int = 0,
    allow_reprocess: bool = False,
    raise_on_transient: bool = False,
    cancel_check: Callable[[], bool] | None = None,
    vision_ocr_fn: Callable[[bytes, int], tuple[str, float]] | None = None,
) -> None:
    """Execute document ingestion and persist pages, elements, coverage, and job status."""
    doc_uuid = _to_uuid(document_id)
    job_uuid = _to_uuid(job_id)

    if _is_async_session_factory(session_factory):
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            asyncio.run(
                _run_async_session(
                    session_factory,
                    doc_uuid,
                    job_uuid,
                    storage,
                    force_ocr,
                    task_id=task_id,
                    retry_count=retry_count,
                    allow_reprocess=allow_reprocess,
                    raise_on_transient=raise_on_transient,
                    cancel_check=cancel_check,
                    vision_ocr_fn=vision_ocr_fn,
                )
            )
        else:
            from concurrent.futures import ThreadPoolExecutor

            with ThreadPoolExecutor(max_workers=1) as pool:
                pool.submit(
                    asyncio.run,
                    _run_async_session(
                        session_factory,
                        doc_uuid,
                        job_uuid,
                        storage,
                        force_ocr,
                        task_id=task_id,
                        retry_count=retry_count,
                        allow_reprocess=allow_reprocess,
                        raise_on_transient=raise_on_transient,
                        cancel_check=cancel_check,
                        vision_ocr_fn=vision_ocr_fn,
                    ),
                ).result()
        return

    _run_sync_session(
        session_factory,
        doc_uuid,
        job_uuid,
        storage,
        force_ocr,
        task_id=task_id,
        retry_count=retry_count,
        allow_reprocess=allow_reprocess,
        raise_on_transient=raise_on_transient,
        cancel_check=cancel_check,
        vision_ocr_fn=vision_ocr_fn,
    )
