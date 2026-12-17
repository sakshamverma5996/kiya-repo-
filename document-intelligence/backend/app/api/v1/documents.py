"""Document upload, metadata inspection, and controlled content/page-image serving."""

from dataclasses import dataclass
import hashlib
import inspect
import logging
from pathlib import Path as FsPath
import re
from typing import Any
from uuid import UUID, uuid4

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, Path, Query, Response, UploadFile
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import (
    build_storage_key,
    delete_document_storage_artifacts,
    delete_storage_uri,
    detect_format_via_router,
    dispatch_document_ingestion,
    get_app_settings,
    get_db_session,
    read_storage_bytes,
    save_storage_bytes,
)
from app.core.config import Settings
from app.core.database import async_sqlite_pages_fts_exists
from app.core.errors import (
    BadRequestError,
    ConflictError,
    DependencyUnavailableError,
    NotFoundError,
    PayloadTooLargeError,
    ValidationAppError,
)
from app.models.base import utc_now
from app.models.entities import (
    AIRemoteFile,
    Document,
    DocumentElement,
    Page,
    ProcessingJob,
    Workspace,
)
from app.schemas.common import IngestionStatus
from app.schemas.documents import (
    DeleteDocumentResponse,
    DocumentDetailResponse,
    DocumentElementDTO,
    DocumentLibraryItemDTO,
    DocumentListResponse,
    DocumentPageDetailResponse,
    DocumentPageSummaryDTO,
    DocumentSearchMatchDTO,
    DocumentSearchResponse,
    RemoteFilesCleanupResponse,
    UploadDocumentsResponse,
    UploadedDocumentItemDTO,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/documents", tags=["documents"])


@dataclass(slots=True)
class _PreparedUpload:
    document_id: UUID
    job_id: UUID
    filename: str
    mime_type: str
    extension: str
    data: bytes
    sha256_checksum: str
    is_duplicate: bool


def _sanitize_filename(raw_name: str | None) -> str:
    base = FsPath(raw_name or "upload").name.strip()
    return base or "upload"


def _safe_header_filename(raw_name: str) -> str:
    cleaned = re.sub(r'["\r\n\\/;]+', "_", FsPath(raw_name).name).strip()
    return cleaned or "document"


def _enqueue_celery_ingestion(
    *,
    document_id: UUID,
    job_id: UUID,
    workspace_id: UUID,
    force_ocr: bool,
) -> str | None:
    task = None
    for mod_path in ("app.workers.celery_app", "app.workers.ingestion_runner"):
        try:
            mod = __import__(mod_path, fromlist=["ingest_document_task"])
        except ImportError:
            continue
        task = getattr(mod, "ingest_document_task", None) or getattr(
            mod, "run_document_ingestion_task", None
        )
        if task is not None:
            break

    if task is None or not hasattr(task, "delay"):
        raise DependencyUnavailableError(
            "Celery ingestion task is not configured in app.workers."
        )

    async_result = task.delay(
        str(document_id),
        str(job_id),
        force_ocr=force_ocr,
    )
    return str(getattr(async_result, "id", "")) or None


@router.post(
    "/upload",
    response_model=UploadDocumentsResponse,
    status_code=202,
    summary="Upload one or more documents and enqueue ingestion",
)
async def upload_documents(
    background_tasks: BackgroundTasks,
    workspace_id: UUID = Form(...),
    files: list[UploadFile] = File(...),
    force_ocr: bool = Form(False),
    allow_duplicate: bool = Form(False),
    db: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
) -> UploadDocumentsResponse:
    """Validate, deduplicate, persist raw bytes, and enqueue async document ingestion."""
    workspace = await db.get(Workspace, workspace_id)
    if workspace is None:
        raise NotFoundError(f"Workspace {workspace_id} not found.")

    if len(files) < 1 or len(files) > settings.MAX_UPLOAD_FILES_PER_REQUEST:
        raise ValidationAppError(
            f"Upload must contain between 1 and {settings.MAX_UPLOAD_FILES_PER_REQUEST} files.",
            details=[
                {
                    "field": "files",
                    "issue": f"Received {len(files)} files; allowed range is 1..{settings.MAX_UPLOAD_FILES_PER_REQUEST}.",
                }
            ],
        )

    prepared_uploads: list[_PreparedUpload] = []
    seen_batch_checksums: set[str] = set()
    total_upload_bytes = 0

    for upload in files:
        safe_name = _sanitize_filename(upload.filename)
        remaining_batch_bytes = max(0, settings.max_upload_batch_bytes - total_upload_bytes)
        read_cap = min(settings.max_upload_file_bytes, remaining_batch_bytes) + 1
        # Bound each read by both the per-file cap and remaining aggregate batch budget.
        data = await upload.read(read_cap)
        if not data:
            raise BadRequestError(f"Uploaded file '{safe_name}' is empty.")

        if len(data) > settings.max_upload_file_bytes:
            raise PayloadTooLargeError(
                f"File '{safe_name}' exceeds maximum upload size of {settings.MAX_UPLOAD_FILE_MB} MB."
            )

        total_upload_bytes += len(data)
        if total_upload_bytes > settings.max_upload_batch_bytes:
            raise PayloadTooLargeError(
                f"Combined upload exceeds maximum batch size of {settings.MAX_UPLOAD_BATCH_MB} MB."
            )

        detected = await detect_format_via_router(
            data=data,
            filename=safe_name,
            claimed_mime=upload.content_type,
        )
        checksum = hashlib.sha256(data).hexdigest()

        existing_id = await db.scalar(
            select(Document.id)
            .where(
                Document.workspace_id == workspace_id,
                Document.sha256_checksum == checksum,
            )
            .limit(1)
        )
        duplicate_exists = (existing_id is not None) or (checksum in seen_batch_checksums)

        if duplicate_exists and not allow_duplicate:
            raise ConflictError(
                f"Duplicate document checksum already exists in workspace for '{safe_name}'.",
                details=[
                    {
                        "field": "files",
                        "issue": f"SHA-256 checksum {checksum} already exists in workspace {workspace_id}.",
                    }
                ],
            )

        seen_batch_checksums.add(checksum)
        prepared_uploads.append(
            _PreparedUpload(
                document_id=uuid4(),
                job_id=uuid4(),
                filename=safe_name,
                mime_type=detected.mime_type,
                extension=detected.extension,
                data=data,
                sha256_checksum=checksum,
                is_duplicate=duplicate_exists and allow_duplicate,
            )
        )

    created_pairs: list[tuple[Document, ProcessingJob]] = []
    saved_uris: list[str] = []

    try:
        for item in prepared_uploads:
            storage_key = build_storage_key(
                workspace_id=workspace_id,
                document_id=item.document_id,
                filename=item.filename,
                extension=item.extension,
            )
            saved_uri = await save_storage_bytes(
                storage_key=storage_key,
                data=item.data,
                content_type=item.mime_type,
            )
            saved_uris.append(saved_uri)

            doc = Document(
                id=item.document_id,
                workspace_id=workspace_id,
                filename=item.filename,
                mime_type=item.mime_type,
                file_extension=item.extension,
                file_size_bytes=len(item.data),
                sha256_checksum=item.sha256_checksum,
                is_duplicate=item.is_duplicate,
                storage_uri=saved_uri,
                page_count=0,
                ingestion_status="PENDING",
                metadata_={
                    "force_ocr": force_ocr,
                    "allow_duplicate": allow_duplicate,
                },
            )
            job = ProcessingJob(
                id=item.job_id,
                workspace_id=workspace_id,
                document_id=item.document_id,
                job_type="INGESTION",
                status="QUEUED",
                current_stage="UPLOADED",
                progress_percent=0.0,
                total_units=0,
                processed_units=0,
                failed_units=0,
            )
            db.add(doc)
            db.add(job)
            created_pairs.append((doc, job))

        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        for uri in saved_uris:
            try:
                await delete_storage_uri(uri)
            except Exception:
                pass
        raise ConflictError(
            "Duplicate document checksum conflict while persisting upload."
        ) from exc
    except Exception:
        await db.rollback()
        for uri in saved_uris:
            try:
                await delete_storage_uri(uri)
            except Exception:
                pass
        raise

    if settings.EXECUTION_MODE == "inprocess":
        for doc, job in created_pairs:
            background_tasks.add_task(
                dispatch_document_ingestion,
                document_id=doc.id,
                job_id=job.id,
                workspace_id=workspace_id,
                force_ocr=force_ocr,
            )
    elif settings.EXECUTION_MODE == "local":
        for doc, job in created_pairs:
            await dispatch_document_ingestion(
                document_id=doc.id,
                job_id=job.id,
                workspace_id=workspace_id,
                force_ocr=force_ocr,
            )
    else:
        try:
            for doc, job in created_pairs:
                celery_task_id = _enqueue_celery_ingestion(
                    document_id=doc.id,
                    job_id=job.id,
                    workspace_id=workspace_id,
                    force_ocr=force_ocr,
                )
                if celery_task_id:
                    job.celery_task_id = celery_task_id
            await db.commit()
        except Exception as exc:
            for doc, job in created_pairs:
                if not job.celery_task_id:
                    job.status = "FAILED"
                    job.current_stage = "DONE"
                    job.error_details = {
                        "error_type": type(exc).__name__,
                        "message": str(exc),
                    }
                    doc.ingestion_status = "FAILED"
            await db.commit()
            raise DependencyUnavailableError(
                "Failed to dispatch document ingestion to Celery worker queue."
            ) from exc

    return UploadDocumentsResponse(
        workspace_id=workspace_id,
        documents=[
            UploadedDocumentItemDTO(
                document_id=doc.id,
                filename=doc.filename,
                mime_type=doc.mime_type,
                file_size_bytes=doc.file_size_bytes,
                sha256_checksum=doc.sha256_checksum,
                ingestion_status="PENDING",
                job_id=job.id,
            )
            for doc, job in created_pairs
        ],
    )


def _build_snippet(raw_text: str, query: str, radius: int = 90) -> str:
    text_val = " ".join((raw_text or "").split())
    if not text_val:
        return ""
    idx = text_val.lower().find(query.lower())
    if idx < 0:
        return text_val[: radius * 2] + ("..." if len(text_val) > radius * 2 else "")
    start = max(0, idx - radius)
    end = min(len(text_val), idx + len(query) + radius)
    prefix = "..." if start > 0 else ""
    suffix = "..." if end < len(text_val) else ""
    return f"{prefix}{text_val[start:end]}{suffix}"


def _build_safe_fts5_query(query: str) -> str | None:
    tokens = [tok for tok in re.findall(r"[A-Za-z0-9_]+", query) if tok]
    if not tokens:
        return None
    return " ".join(f'"{tok}"' for tok in tokens)


async def _cleanup_remote_files(
    db: AsyncSession,
    document_id: UUID,
) -> tuple[list[str], list[dict[str, Any]]]:
    rows = list(
        (
            await db.execute(
                select(AIRemoteFile).where(
                    AIRemoteFile.document_id == document_id,
                    AIRemoteFile.status.in_(("ACTIVE", "DELETE_FAILED")),
                )
            )
        )
        .scalars()
        .all()
    )
    if not rows:
        return [], []

    deleted_ids: list[str] = []
    failed_items: list[dict[str, Any]] = []

    try:
        from app.ai_providers.grok_provider import GrokProvider

        provider = GrokProvider()
    except Exception as exc:
        for row in rows:
            row.status = "DELETE_FAILED"
            failed_items.append(
                {
                    "remote_file_id": row.remote_file_id,
                    "error": f"{type(exc).__name__}: {exc}",
                }
            )
        return deleted_ids, failed_items

    for row in rows:
        try:
            delete_fn = provider.delete_file
            result = delete_fn(row.remote_file_id)
            if inspect.isawaitable(result):
                result = await result
            if result:
                row.status = "DELETED"
                row.deleted_at = utc_now()
                deleted_ids.append(row.remote_file_id)
            else:
                row.status = "DELETE_FAILED"
                failed_items.append(
                    {
                        "remote_file_id": row.remote_file_id,
                        "error": "Remote provider returned false for file deletion.",
                    }
                )
        except Exception as exc:
            row.status = "DELETE_FAILED"
            failed_items.append(
                {
                    "remote_file_id": row.remote_file_id,
                    "error": f"{type(exc).__name__}: {exc}",
                }
            )
    return deleted_ids, failed_items


@router.get(
    "",
    response_model=DocumentListResponse,
    status_code=200,
    summary="List documents in the library with optional filtering",
)
async def list_documents(
    workspace_id: UUID | None = Query(default=None),
    search: str | None = Query(default=None),
    status: IngestionStatus | None = Query(default=None),
    file_extension: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: AsyncSession = Depends(get_db_session),
) -> DocumentListResponse:
    """List persisted documents filtered by workspace, filename search, status, and extension."""
    filters: list[Any] = []
    if workspace_id is not None:
        filters.append(Document.workspace_id == workspace_id)
    if status is not None:
        filters.append(Document.ingestion_status == status)
    if file_extension is not None and file_extension.strip():
        ext_norm = file_extension.strip().lstrip(".").lower()
        filters.append(func.lower(Document.file_extension) == ext_norm)
    if search is not None and search.strip():
        pattern = f"%{search.strip().lower()}%"
        filters.append(func.lower(Document.filename).like(pattern))

    count_stmt = select(func.count(Document.id)).where(*filters)
    total = int((await db.scalar(count_stmt)) or 0)

    items_stmt = (
        select(Document)
        .where(*filters)
        .order_by(Document.created_at.desc())
        .offset(offset)
        .limit(limit)
    )
    docs = list((await db.execute(items_stmt)).scalars().all())
    return DocumentListResponse(
        items=[
            DocumentLibraryItemDTO(
                id=doc.id,
                workspace_id=doc.workspace_id,
                filename=doc.filename,
                mime_type=doc.mime_type,
                file_extension=doc.file_extension,  # type: ignore[arg-type]
                file_size_bytes=doc.file_size_bytes,
                sha256_checksum=doc.sha256_checksum,
                is_duplicate=doc.is_duplicate,
                page_count=doc.page_count,
                ingestion_status=doc.ingestion_status,  # type: ignore[arg-type]
                metadata=doc.metadata_,
                created_at=doc.created_at,
                updated_at=doc.updated_at,
            )
            for doc in docs
        ],
        total=total,
    )


@router.get(
    "/{document_id}",
    response_model=DocumentDetailResponse,
    status_code=200,
    summary="Get document metadata and normalized page list",
)
async def get_document_detail(
    document_id: UUID,
    include_pages: bool = Query(True),
    page_offset: int = Query(0, ge=0),
    page_limit: int = Query(50, ge=1, le=200),
    db: AsyncSession = Depends(get_db_session),
) -> DocumentDetailResponse:
    """Return document metadata, ingestion status, and optional paginated page summaries."""
    doc = await db.get(Document, document_id)
    if doc is None:
        raise NotFoundError(f"Document {document_id} not found.")

    page_summaries: list[DocumentPageSummaryDTO] = []
    if include_pages:
        pages_result = await db.execute(
            select(Page)
            .where(Page.document_id == document_id)
            .order_by(Page.page_number.asc())
            .offset(page_offset)
            .limit(page_limit)
        )
        pages = list(pages_result.scalars().all())

        element_counts: dict[UUID, int] = {}
        if pages:
            page_ids = [p.id for p in pages]
            counts_result = await db.execute(
                select(DocumentElement.page_id, func.count(DocumentElement.id))
                .where(DocumentElement.page_id.in_(page_ids))
                .group_by(DocumentElement.page_id)
            )
            element_counts = {
                row[0]: int(row[1]) for row in counts_result.all()
            }

        for page in pages:
            rendered_url = (
                f"/api/v1/documents/{doc.id}/pages/{page.page_number}/image"
                if page.rendered_image_uri
                else None
            )
            page_summaries.append(
                DocumentPageSummaryDTO(
                    page_id=page.id,
                    page_number=page.page_number,
                    sheet_name=page.sheet_name,
                    extraction_method=page.extraction_method,  # type: ignore[arg-type]
                    width=page.width,
                    height=page.height,
                    rendered_image_url=rendered_url,
                    ocr_confidence=page.ocr_confidence,
                    element_count=element_counts.get(page.id, 0),
                )
            )

    return DocumentDetailResponse(
        id=doc.id,
        workspace_id=doc.workspace_id,
        filename=doc.filename,
        mime_type=doc.mime_type,
        file_extension=doc.file_extension,  # type: ignore[arg-type]
        file_size_bytes=doc.file_size_bytes,
        sha256_checksum=doc.sha256_checksum,
        page_count=doc.page_count,
        ingestion_status=doc.ingestion_status,  # type: ignore[arg-type]
        metadata=doc.metadata_,
        pages=page_summaries,
        created_at=doc.created_at,
        updated_at=doc.updated_at,
    )


@router.get(
    "/{document_id}/pages/{page_number}/image",
    status_code=200,
    summary="Fetch rendered PNG image for a document page",
)
async def get_document_page_image(
    document_id: UUID,
    page_number: int = Path(..., ge=1),
    db: AsyncSession = Depends(get_db_session),
) -> Response:
    """Serve controlled rendered PNG page asset without exposing raw filesystem paths."""
    page_result = await db.execute(
        select(Page).where(
            Page.document_id == document_id,
            Page.page_number == page_number,
        )
    )
    page = page_result.scalar_one_or_none()
    if page is None or not page.rendered_image_uri:
        raise NotFoundError(
            f"Rendered image for document {document_id} page {page_number} not found."
        )

    image_bytes = await read_storage_bytes(page.rendered_image_uri)
    return Response(
        content=image_bytes,
        media_type="image/png",
        headers={"Cache-Control": "private, max-age=3600"},
    )


@router.get(
    "/{document_id}/content",
    status_code=200,
    summary="Download original document bytes",
)
async def get_document_content(
    document_id: UUID,
    db: AsyncSession = Depends(get_db_session),
) -> Response:
    """Serve the persisted original uploaded document bytes via controlled API route."""
    doc = await db.get(Document, document_id)
    if doc is None:
        raise NotFoundError(f"Document {document_id} not found.")

    file_bytes = await read_storage_bytes(doc.storage_uri)
    safe_name = _safe_header_filename(doc.filename)
    return Response(
        content=file_bytes,
        media_type=doc.mime_type,
        headers={
            "Content-Disposition": f'inline; filename="{safe_name}"',
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get(
    "/{document_id}/pages/{page_number}",
    response_model=DocumentPageDetailResponse,
    status_code=200,
    summary="Fetch full extracted page text, rendered image URL, and elements",
)
async def get_document_page_detail(
    document_id: UUID,
    page_number: int = Path(..., ge=1),
    db: AsyncSession = Depends(get_db_session),
) -> DocumentPageDetailResponse:
    """Return full page text, rendered preview URL, and structured elements for a page."""
    page_result = await db.execute(
        select(Page).where(
            Page.document_id == document_id,
            Page.page_number == page_number,
        )
    )
    page = page_result.scalar_one_or_none()
    if page is None:
        raise NotFoundError(
            f"Page {page_number} for document {document_id} not found."
        )

    elem_result = await db.execute(
        select(DocumentElement)
        .where(DocumentElement.page_id == page.id)
        .order_by(DocumentElement.element_index.asc())
    )
    elements = list(elem_result.scalars().all())
    rendered_url = (
        f"/api/v1/documents/{document_id}/pages/{page_number}/image"
        if page.rendered_image_uri
        else None
    )

    return DocumentPageDetailResponse(
        page_id=page.id,
        document_id=page.document_id,
        workspace_id=page.workspace_id,
        page_number=page.page_number,
        sheet_name=page.sheet_name,
        extraction_method=page.extraction_method,  # type: ignore[arg-type]
        raw_text=page.raw_text,
        width=page.width,
        height=page.height,
        rendered_image_url=rendered_url,
        ocr_confidence=page.ocr_confidence,
        elements=[
            DocumentElementDTO(
                id=el.id,
                element_index=el.element_index,
                element_type=el.element_type,
                content_text=el.content_text,
                bbox=el.bbox,
                spreadsheet_ref=el.spreadsheet_ref,
                confidence=el.confidence,
                metadata=el.metadata_,
            )
            for el in elements
        ],
    )


@router.get(
    "/{document_id}/search",
    response_model=DocumentSearchResponse,
    status_code=200,
    summary="Search extracted page text inside a document",
)
async def search_document_pages(
    document_id: UUID,
    q: str = Query(..., min_length=1, max_length=500),
    db: AsyncSession = Depends(get_db_session),
) -> DocumentSearchResponse:
    """Search pages.raw_text using SQLite FTS5 when available with LIKE/ILIKE fallback."""
    doc = await db.get(Document, document_id)
    if doc is None:
        raise NotFoundError(f"Document {document_id} not found.")

    query_clean = q.strip()
    if not query_clean:
        raise ValidationAppError(
            "Search query must not be blank.",
            details=[{"field": "q", "issue": "Query must contain non-whitespace characters."}],
        )

    matched_pages: list[tuple[int, str | None, str]] = []
    if await async_sqlite_pages_fts_exists(db):
        fts_query = _build_safe_fts5_query(query_clean)
        if fts_query:
            try:
                fts_rows = (
                    await db.execute(
                        text(
                            "SELECT p.page_number, p.sheet_name, "
                            "snippet(pages_fts, 2, '', '', '...', 24) AS snip "
                            "FROM pages_fts "
                            "JOIN pages p ON p.document_id = pages_fts.document_id "
                            "AND p.page_number = pages_fts.page_number "
                            "WHERE pages_fts.document_id = :doc_id AND pages_fts MATCH :fts_query "
                            "ORDER BY p.page_number ASC LIMIT 50"
                        ),
                        {"doc_id": str(document_id), "fts_query": fts_query},
                    )
                ).all()
                matched_pages = [
                    (int(row[0]), row[1], str(row[2] or "")) for row in fts_rows
                ]
            except Exception as exc:
                logger.debug("FTS5 search fallback triggered: %s", type(exc).__name__)
                matched_pages = []

    if not matched_pages:
        like_pattern = f"%{query_clean.lower()}%"
        pages_rows = list(
            (
                await db.execute(
                    select(Page)
                    .where(
                        Page.document_id == document_id,
                        func.lower(Page.raw_text).like(like_pattern),
                    )
                    .order_by(Page.page_number.asc())
                    .limit(50)
                )
            )
            .scalars()
            .all()
        )
        matched_pages = [
            (p.page_number, p.sheet_name, _build_snippet(p.raw_text, query_clean))
            for p in pages_rows
        ]

    matches: list[DocumentSearchMatchDTO] = []
    if matched_pages:
        page_nums = [m[0] for m in matched_pages]
        elem_rows = (
            await db.execute(
                select(DocumentElement.page_number, DocumentElement.id, DocumentElement.content_text)
                .where(
                    DocumentElement.document_id == document_id,
                    DocumentElement.page_number.in_(page_nums),
                )
                .order_by(DocumentElement.page_number.asc(), DocumentElement.element_index.asc())
            )
        ).all()
        elem_by_page: dict[int, UUID] = {}
        query_lower = query_clean.lower()
        for p_num, elem_id, content_text in elem_rows:
            if p_num not in elem_by_page and query_lower in (content_text or "").lower():
                elem_by_page[p_num] = elem_id

        for p_num, sheet_name, snippet_text in matched_pages:
            matches.append(
                DocumentSearchMatchDTO(
                    page_number=p_num,
                    sheet_name=sheet_name,
                    element_id=elem_by_page.get(p_num),
                    snippet=snippet_text,
                )
            )

    return DocumentSearchResponse(
        document_id=document_id,
        query=query_clean,
        matches=matches,
    )


@router.delete(
    "/{document_id}",
    response_model=DeleteDocumentResponse,
    status_code=200,
    summary="Delete a document locally and optionally clean up remote xAI files",
)
async def delete_document(
    document_id: UUID,
    delete_remote_files: bool = Query(default=True),
    db: AsyncSession = Depends(get_db_session),
) -> DeleteDocumentResponse:
    """Delete local DB rows, local storage artifacts, and optionally remote Grok files."""
    doc = await db.get(Document, document_id)
    if doc is None:
        raise NotFoundError(f"Document {document_id} not found.")

    remote_deleted: list[str] = []
    remote_failed: list[dict[str, Any]] = []
    if delete_remote_files:
        remote_deleted, remote_failed = await _cleanup_remote_files(db, document_id)

    page_image_uris = [
        uri
        for uri in (
            await db.scalars(
                select(Page.rendered_image_uri).where(
                    Page.document_id == document_id,
                    Page.rendered_image_uri.is_not(None),
                )
            )
        ).all()
        if uri
    ]
    workspace_id = doc.workspace_id
    storage_uri = doc.storage_uri

    if await async_sqlite_pages_fts_exists(db):
        try:
            await db.execute(
                text("DELETE FROM pages_fts WHERE document_id = :doc_id"),
                {"doc_id": str(document_id)},
            )
        except Exception:
            pass

    await db.delete(doc)
    await db.commit()

    await delete_document_storage_artifacts(
        workspace_id=workspace_id,
        document_id=document_id,
        storage_uri=storage_uri,
        page_image_uris=page_image_uris,
    )

    return DeleteDocumentResponse(
        document_id=document_id,
        local_deleted=True,
        remote_files_deleted=remote_deleted,
        remote_files_failed=remote_failed,
    )


@router.post(
    "/{document_id}/remote-files/cleanup",
    response_model=RemoteFilesCleanupResponse,
    status_code=200,
    summary="Delete remote xAI files for a document while keeping local files intact",
)
async def cleanup_document_remote_files(
    document_id: UUID,
    db: AsyncSession = Depends(get_db_session),
) -> RemoteFilesCleanupResponse:
    """Delete tracked remote xAI files for a document without deleting local storage."""
    doc = await db.get(Document, document_id)
    if doc is None:
        raise NotFoundError(f"Document {document_id} not found.")

    remote_deleted, remote_failed = await _cleanup_remote_files(db, document_id)
    await db.commit()

    return RemoteFilesCleanupResponse(
        document_id=document_id,
        remote_files_deleted=remote_deleted,
        remote_files_failed=remote_failed,
    )
