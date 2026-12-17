"""Pydantic v2 DTOs for GET /api/v1/jobs/{id} matching job_status.schema.json."""

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.common import JobStage, JobStatus, JobType


class ProcessingJobStatusResponse(BaseModel):
    """Response DTO for GET /api/v1/jobs/{id}."""

    model_config = ConfigDict(extra="forbid", from_attributes=True)

    id: UUID
    workspace_id: UUID
    document_id: UUID | None = None
    job_type: JobType
    status: JobStatus
    current_stage: JobStage
    progress_percent: float = Field(ge=0.0, le=100.0)
    total_units: int = Field(ge=0)
    processed_units: int = Field(ge=0)
    failed_units: int = Field(ge=0)
    error_details: dict[str, Any] | None = None
    started_at: datetime | None = None
    completed_at: datetime | None = None
    created_at: datetime


class JobListResponse(BaseModel):
    """Response DTO for GET /api/v1/jobs."""

    model_config = ConfigDict(extra="forbid")

    jobs: list[ProcessingJobStatusResponse]


class CancelJobResponse(BaseModel):
    """Response DTO for POST /api/v1/jobs/{job_id}/cancel."""

    model_config = ConfigDict(extra="forbid")

    job_id: UUID
    status: JobStatus
    cancelled: bool
