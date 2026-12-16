from __future__ import annotations

import asyncio
import importlib
import logging
import uuid
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any
from uuid import UUID

from app.services.document.pipeline import DocumentProcessingPipeline
from app.services.document.storage import StorageBackend

logger = logging.getLogger(__name__)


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


def _compute_final_statuses(result: Any) -> tuple[str, str, int, int, dict[str, Any] | None]:
    coverage_items = list(result.coverage_items)
    failed_items = [c for c in coverage_items if c.status == "FAILED"]
    failed_units = len(failed_items)
    processed_units = len(coverage_items) - failed_units

    if not coverage_items or failed_units == len(coverage_items):
        job_status = "FAILED"
        doc_status = "FAILED"
        error_details: dict[str, Any] | None = {
            "warnings": list(result.warnings),
            "failed_pages": [c.page_number for c in failed_items],
        }
    elif failed_units > 0:
        job_status = "PARTIAL_SUCCESS"
        doc_status = "PARTIAL_SUCCESS"
        error_details = {
            "warnings": list(result.warnings),
            "failed_pages": [c.page_number for c in failed_items],
        }
    else:
        job_status = "COMPLETED"
        doc_status = "INDEXED"
        error_details = None

    return job_status, doc_status, processed_units, failed_units, error_details


def _run_sync_session(
    session_factory: Callable[[], Any],
    doc_uuid: UUID,
    job_uuid: UUID,
    storage: StorageBackend,
    force_ocr: bool,
) -> None:
    from sqlalchemy import delete

    Document, Page, DocumentElement, CoverageRecord, ProcessingJob = _load_orm_models()
    page_meta_attr = _resolve_metadata_attr(Page)
    elem_meta_attr = _resolve_metadata_attr(DocumentElement)

    with session_factory() as session:
        job = session.get(ProcessingJob, job_uuid)
        document = session.get(Document, doc_uuid)
        if job is None:
            raise ValueError(f"ProcessingJob {job_uuid} not found")
        if document is None:
            raise ValueError(f"Document {doc_uuid} not found")

        job.status = "RUNNING"
        job.current_stage = "PARSING"
        job.started_at = _utcnow()
        job.progress_percent = 5.0
        document.ingestion_status = "PROCESSING"
        session.commit()

        try:
            raw_bytes = storage.read_bytes(document.storage_uri)

            def _on_batch_progress(processed: int, failed: int, total: int) -> None:
                job.total_units = total
                job.processed_units = processed
                job.failed_units = failed
                ratio = (processed + failed) / max(total, 1)
                job.progress_percent = min(85.0, round(5.0 + 80.0 * ratio, 2))
                session.commit()

            pipeline = DocumentProcessingPipeline()
            result = pipeline.process_bytes(
                workspace_id=document.workspace_id,
                document_id=document.id,
                data=raw_bytes,
                filename=document.filename,
                force_ocr=force_ocr,
                storage=storage,
                claimed_mime=document.mime_type,
                progress_callback=_on_batch_progress,
            )

            # Clear any prior ingestion rows on retry so unique constraints stay clean
            session.execute(
                delete(CoverageRecord).where(CoverageRecord.document_id == doc_uuid)
            )
            session.execute(
                delete(DocumentElement).where(DocumentElement.document_id == doc_uuid)
            )
            session.execute(delete(Page).where(Page.document_id == doc_uuid))
            session.flush()

            page_id_by_number: dict[int, UUID] = {}
            page_objects: list[Any] = []
            element_objects: list[Any] = []

            for page_dto in result.pages:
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

            session.add_all(page_objects)
            session.flush()
            if element_objects:
                session.add_all(element_objects)
                session.flush()

            coverage_objects: list[Any] = []
            seen_pages: set[int] = set()
            for cov_dto in result.coverage_items:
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

            # Belt-and-suspenders guard: guarantee coverage record for every extracted page
            for page_dto in result.pages:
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
                                None
                                if page_dto.raw_text
                                else "Page yielded no extractable text"
                            ),
                        )
                    )

            if coverage_objects:
                session.add_all(coverage_objects)

            job_status, doc_status, processed_units, failed_units, error_details = (
                _compute_final_statuses(result)
            )
            document.page_count = result.total_units
            document.mime_type = result.detected_mime_type
            if result.detected_extension and result.detected_extension != "unknown":
                document.file_extension = result.detected_extension
            document.ingestion_status = doc_status

            job.status = job_status
            job.current_stage = "DONE"
            job.progress_percent = 100.0
            job.total_units = result.total_units
            job.processed_units = processed_units
            job.failed_units = failed_units
            job.error_details = error_details
            job.completed_at = _utcnow()
            session.commit()
        except Exception as exc:
            logger.exception(
                "Document ingestion failed for document_id=%s job_id=%s",
                doc_uuid,
                job_uuid,
            )
            session.rollback()
            job = session.get(ProcessingJob, job_uuid)
            document = session.get(Document, doc_uuid)
            if job is not None:
                job.status = "FAILED"
                job.current_stage = "DONE"
                job.completed_at = _utcnow()
                job.error_details = {
                    "error_type": type(exc).__name__,
                    "message": str(exc),
                }
            if document is not None:
                document.ingestion_status = "FAILED"
            session.commit()


async def _run_async_session(
    session_factory: Callable[[], Any],
    doc_uuid: UUID,
    job_uuid: UUID,
    storage: StorageBackend,
    force_ocr: bool,
) -> None:
    from sqlalchemy import delete

    Document, Page, DocumentElement, CoverageRecord, ProcessingJob = _load_orm_models()
    page_meta_attr = _resolve_metadata_attr(Page)
    elem_meta_attr = _resolve_metadata_attr(DocumentElement)

    async with session_factory() as session:
        job = await session.get(ProcessingJob, job_uuid)
        document = await session.get(Document, doc_uuid)
        if job is None:
            raise ValueError(f"ProcessingJob {job_uuid} not found")
        if document is None:
            raise ValueError(f"Document {doc_uuid} not found")

        job.status = "RUNNING"
        job.current_stage = "PARSING"
        job.started_at = _utcnow()
        job.progress_percent = 5.0
        document.ingestion_status = "PROCESSING"
        await session.commit()

        try:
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
                claimed_mime=document.mime_type,
            )

            await session.execute(
                delete(CoverageRecord).where(CoverageRecord.document_id == doc_uuid)
            )
            await session.execute(
                delete(DocumentElement).where(DocumentElement.document_id == doc_uuid)
            )
            await session.execute(delete(Page).where(Page.document_id == doc_uuid))
            await session.flush()

            page_id_by_number: dict[int, UUID] = {}
            page_objects: list[Any] = []
            element_objects: list[Any] = []

            for page_dto in result.pages:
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

            session.add_all(page_objects)
            await session.flush()
            if element_objects:
                session.add_all(element_objects)
                await session.flush()

            coverage_objects: list[Any] = []
            seen_pages: set[int] = set()
            for cov_dto in result.coverage_items:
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

            # Belt-and-suspenders guard: guarantee coverage record for every extracted page
            for page_dto in result.pages:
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
                                None
                                if page_dto.raw_text
                                else "Page yielded no extractable text"
                            ),
                        )
                    )

            if coverage_objects:
                session.add_all(coverage_objects)

            job_status, doc_status, processed_units, failed_units, error_details = (
                _compute_final_statuses(result)
            )
            document.page_count = result.total_units
            document.mime_type = result.detected_mime_type
            if result.detected_extension and result.detected_extension != "unknown":
                document.file_extension = result.detected_extension
            document.ingestion_status = doc_status

            job.status = job_status
            job.current_stage = "DONE"
            job.progress_percent = 100.0
            job.total_units = result.total_units
            job.processed_units = processed_units
            job.failed_units = failed_units
            job.error_details = error_details
            job.completed_at = _utcnow()
            await session.commit()
        except Exception as exc:
            logger.exception(
                "Async document ingestion failed for document_id=%s job_id=%s",
                doc_uuid,
                job_uuid,
            )
            await session.rollback()
            job = await session.get(ProcessingJob, job_uuid)
            document = await session.get(Document, doc_uuid)
            if job is not None:
                job.status = "FAILED"
                job.current_stage = "DONE"
                job.completed_at = _utcnow()
                job.error_details = {
                    "error_type": type(exc).__name__,
                    "message": str(exc),
                }
            if document is not None:
                document.ingestion_status = "FAILED"
            await session.commit()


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
                    session_factory, doc_uuid, job_uuid, storage, force_ocr
                )
            )
        else:
            from concurrent.futures import ThreadPoolExecutor

            with ThreadPoolExecutor(max_workers=1) as pool:
                pool.submit(
                    asyncio.run,
                    _run_async_session(
                        session_factory, doc_uuid, job_uuid, storage, force_ocr
                    ),
                ).result()
        return

    _run_sync_session(session_factory, doc_uuid, job_uuid, storage, force_ocr)
