"""Processing job listing, status polling, and cooperative cancellation endpoints."""

from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import cancel_processing_job, get_db_session
from app.core.errors import NotFoundError
from app.models.entities import ProcessingJob
from app.schemas.jobs import (
    CancelJobResponse,
    JobListResponse,
    ProcessingJobStatusResponse,
)

router = APIRouter(prefix="/jobs", tags=["jobs"])


@router.get(
    "",
    response_model=JobListResponse,
    status_code=200,
    summary="List recent processing jobs",
)
async def list_jobs(
    workspace_id: UUID | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    db: AsyncSession = Depends(get_db_session),
) -> JobListResponse:
    """Return processing jobs optionally filtered by workspace_id."""
    stmt = select(ProcessingJob)
    if workspace_id is not None:
        stmt = stmt.where(ProcessingJob.workspace_id == workspace_id)
    stmt = stmt.order_by(ProcessingJob.created_at.desc()).limit(limit)
    rows = list((await db.execute(stmt)).scalars().all())
    return JobListResponse(
        jobs=[ProcessingJobStatusResponse.model_validate(job) for job in rows]
    )


@router.get(
    "/{job_id}",
    response_model=ProcessingJobStatusResponse,
    status_code=200,
    summary="Get processing job status",
)
async def get_job_status(
    job_id: UUID,
    db: AsyncSession = Depends(get_db_session),
) -> ProcessingJobStatusResponse:
    """Return canonical job status, current stage, progress, and unit counts."""
    job = await db.get(ProcessingJob, job_id)
    if job is None:
        raise NotFoundError(f"Processing job {job_id} not found.")
    return ProcessingJobStatusResponse.model_validate(job)


@router.post(
    "/{job_id}/cancel",
    response_model=CancelJobResponse,
    status_code=200,
    summary="Cancel a queued or running processing job",
)
async def cancel_job(
    job_id: UUID,
    db: AsyncSession = Depends(get_db_session),
) -> CancelJobResponse:
    """Cancel a QUEUED job immediately or signal cooperative stop on a RUNNING job."""
    status, cancelled = await cancel_processing_job(job_id=job_id, db=db)
    return CancelJobResponse(
        job_id=job_id,
        status=status,  # type: ignore[arg-type]
        cancelled=cancelled,
    )
