"""Document upload, metadata inspection, and controlled content/page-image serving."""

from dataclasses import dataclass
import hashlib
from pathlib import Path as FsPath
import re
from uuid import UUID, uuid4

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, Path, Query, Response, UploadFile
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import (
    build_storage_key,
    delete_storage_uri,
    detect_format_via_router,
    dispatch_document_ingestion,
    get_app_settings,
    get_db_session,
    read_storage_bytes,
    save_storage_bytes,
)
from app.core.config import Settings
from app.core.errors import (
    BadRequestError,
    ConflictError,
    DependencyUnavailableError,
    NotFoundError,
    PayloadTooLargeError,
    ValidationAppError,
)
from app.models.entities import Document, DocumentElement, Page, ProcessingJob, Workspace
from app.schemas.documents import (
    DocumentDetailResponse,
    DocumentPageSummaryDTO,
    UploadDocumentsResponse,
    UploadedDocumentItemDTO,
)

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
