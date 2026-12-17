"""Workspace creation and coverage manifest endpoints."""

from collections import defaultdict
from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_db_session
from app.core.errors import NotFoundError
from app.models.entities import CoverageRecord, Document, Workspace
from app.schemas.workspaces import (
    CreateWorkspaceRequest,
    DocumentCoverageItemDTO,
    FailedOrSkippedItemDTO,
    WorkspaceCoverageResponse,
    WorkspaceListItemDTO,
    WorkspaceListResponse,
    WorkspaceResponse,
)

router = APIRouter(prefix="/workspaces", tags=["workspaces"])


@router.get(
    "",
    response_model=WorkspaceListResponse,
    status_code=200,
    summary="List all workspaces",
)
async def list_workspaces(
    db: AsyncSession = Depends(get_db_session),
) -> WorkspaceListResponse:
    """Return all workspaces with document count and total page count."""
    stmt = (
        select(
            Workspace,
            func.count(Document.id).label("document_count"),
            func.coalesce(func.sum(Document.page_count), 0).label("total_pages"),
        )
        .outerjoin(Document, Document.workspace_id == Workspace.id)
        .group_by(Workspace.id)
        .order_by(Workspace.updated_at.desc(), Workspace.created_at.desc())
    )
    rows = (await db.execute(stmt)).all()
    items = [
        WorkspaceListItemDTO(
            id=ws.id,
            name=ws.name,
            description=ws.description,
            status=ws.status,  # type: ignore[arg-type]
            config=ws.config,
            created_at=ws.created_at,
            updated_at=ws.updated_at,
            document_count=int(doc_count or 0),
            total_pages=int(total_pages or 0),
        )
        for ws, doc_count, total_pages in rows
    ]
    return WorkspaceListResponse(workspaces=items)


@router.post(
    "",
    response_model=WorkspaceResponse,
    status_code=201,
    summary="Create a workspace",
)
async def create_workspace(
    payload: CreateWorkspaceRequest,
    db: AsyncSession = Depends(get_db_session),
) -> WorkspaceResponse:
    """Create a new isolated document workspace."""
    config_dict = (
        payload.config.model_dump(exclude_none=True)
        if payload.config is not None
        else {"ocr_mode": "auto"}
    )
    workspace = Workspace(
        name=payload.name,
        description=payload.description,
        status="ACTIVE",
        config=config_dict,
    )
    db.add(workspace)
    await db.commit()
    await db.refresh(workspace)
    return WorkspaceResponse.model_validate(workspace)


@router.get(
    "/{workspace_id}/coverage",
    response_model=WorkspaceCoverageResponse,
    status_code=200,
    summary="Get workspace page coverage manifest",
)
async def get_workspace_coverage(
    workspace_id: UUID,
    db: AsyncSession = Depends(get_db_session),
) -> WorkspaceCoverageResponse:
    """Return workspace-wide and per-document page/sheet coverage metrics."""
    workspace = await db.get(Workspace, workspace_id)
    if workspace is None:
        raise NotFoundError(f"Workspace {workspace_id} not found.")

    docs_result = await db.execute(
        select(Document)
        .where(Document.workspace_id == workspace_id)
        .order_by(Document.created_at.asc())
    )
    docs = list(docs_result.scalars().all())

    cov_result = await db.execute(
        select(CoverageRecord)
        .where(CoverageRecord.workspace_id == workspace_id)
        .order_by(CoverageRecord.page_number.asc())
    )
    records = list(cov_result.scalars().all())

    records_by_doc: dict[UUID, list[CoverageRecord]] = defaultdict(list)
    for rec in records:
        records_by_doc[rec.document_id].append(rec)

    doc_items: list[DocumentCoverageItemDTO] = []
    total_pages = 0
    indexed_pages = 0
    ocr_applied_pages = 0
    skipped_pages = 0
    failed_pages = 0

    for doc in docs:
        doc_records = records_by_doc.get(doc.id, [])
        doc_total = max(doc.page_count, len(doc_records))
        doc_indexed = sum(1 for r in doc_records if r.status == "INDEXED")
        doc_ocr = sum(1 for r in doc_records if r.status == "OCR_APPLIED")
        doc_skipped = sum(1 for r in doc_records if r.status == "SKIPPED")
        doc_failed = sum(1 for r in doc_records if r.status == "FAILED")

        doc_covered = doc_indexed + doc_ocr
        doc_pct = round((doc_covered / doc_total) * 100.0, 2) if doc_total > 0 else 0.0
        doc_pct = min(100.0, max(0.0, doc_pct))

        failed_or_skipped = [
            FailedOrSkippedItemDTO(
                page_number=r.page_number,
                sheet_name=r.sheet_name,
                status=r.status,  # type: ignore[arg-type]
                error_reason=r.error_reason,
            )
            for r in doc_records
            if r.status in ("SKIPPED", "FAILED")
        ]

        doc_items.append(
            DocumentCoverageItemDTO(
                document_id=doc.id,
                filename=doc.filename,
                total_pages=doc_total,
                covered_pages=doc_covered,
                failed_pages=doc_failed,
                coverage_percentage=doc_pct,
                failed_or_skipped_items=failed_or_skipped,
            )
        )

        total_pages += doc_total
        indexed_pages += doc_indexed
        ocr_applied_pages += doc_ocr
        skipped_pages += doc_skipped
        failed_pages += doc_failed

    total_covered = indexed_pages + ocr_applied_pages
    overall_pct = round((total_covered / total_pages) * 100.0, 2) if total_pages > 0 else 0.0
    overall_pct = min(100.0, max(0.0, overall_pct))

    return WorkspaceCoverageResponse(
        workspace_id=workspace_id,
        total_documents=len(docs),
        total_pages=total_pages,
        indexed_pages=indexed_pages,
        ocr_applied_pages=ocr_applied_pages,
        skipped_pages=skipped_pages,
        failed_pages=failed_pages,
        coverage_percentage=overall_pct,
        documents=doc_items,
    )
