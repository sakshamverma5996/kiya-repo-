"""Processing job status polling endpoint."""

from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_db_session
from app.core.errors import NotFoundError
from app.models.entities import ProcessingJob
from app.schemas.jobs import ProcessingJobStatusResponse

router = APIRouter(prefix="/jobs", tags=["jobs"])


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
