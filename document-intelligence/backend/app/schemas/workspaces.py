"""Pydantic v2 DTOs for workspaces and workspace coverage endpoints."""

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.common import WorkspaceStatus


class WorkspaceConfigDTO(BaseModel):
    """Optional workspace model/OCR/chunking configuration."""

    model_config = ConfigDict(extra="forbid")

    llm_model: str | None = None
    embedding_model: str | None = None
    ocr_mode: Literal["auto", "always", "never"] = "auto"
    chunk_size_tokens: int | None = Field(default=None, ge=64, le=4096)
    chunk_overlap_tokens: int | None = Field(default=None, ge=0, le=1024)


class CreateWorkspaceRequest(BaseModel):
    """Request DTO for POST /api/v1/workspaces."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=255)
    description: str | None = Field(default=None, max_length=2000)
    config: WorkspaceConfigDTO | None = None


class WorkspaceResponse(BaseModel):
    """Response DTO for POST /api/v1/workspaces."""

    model_config = ConfigDict(extra="forbid", from_attributes=True)

    id: UUID
    name: str
    description: str | None = None
    status: WorkspaceStatus
    config: dict[str, Any]
    created_at: datetime
    updated_at: datetime


class WorkspaceListItemDTO(WorkspaceResponse):
    """Workspace summary item with aggregate document and page counts."""

    model_config = ConfigDict(extra="forbid", from_attributes=True)

    document_count: int = Field(default=0, ge=0)
    total_pages: int = Field(default=0, ge=0)


class WorkspaceListResponse(BaseModel):
    """Response DTO for GET /api/v1/workspaces."""

    model_config = ConfigDict(extra="forbid")

    workspaces: list[WorkspaceListItemDTO]


class FailedOrSkippedItemDTO(BaseModel):
    """Page/sheet failure or skip detail in workspace coverage."""

    model_config = ConfigDict(extra="forbid")

    page_number: int = Field(ge=1)
    sheet_name: str | None = None
    status: Literal["SKIPPED", "FAILED"]
    error_reason: str | None = None


class DocumentCoverageItemDTO(BaseModel):
    """Per-document coverage summary."""

    model_config = ConfigDict(extra="forbid")

    document_id: UUID
    filename: str
    total_pages: int = Field(ge=0)
    covered_pages: int = Field(ge=0)
    failed_pages: int = Field(ge=0)
    coverage_percentage: float = Field(ge=0.0, le=100.0)
    failed_or_skipped_items: list[FailedOrSkippedItemDTO] = Field(default_factory=list)


class WorkspaceCoverageResponse(BaseModel):
    """Response DTO for GET /api/v1/workspaces/{id}/coverage."""

    model_config = ConfigDict(extra="forbid")

    workspace_id: UUID
    total_documents: int = Field(ge=0)
    total_pages: int = Field(ge=0)
    indexed_pages: int = Field(ge=0)
    ocr_applied_pages: int = Field(ge=0)
    skipped_pages: int = Field(ge=0)
    failed_pages: int = Field(ge=0)
    coverage_percentage: float = Field(ge=0.0, le=100.0)
    documents: list[DocumentCoverageItemDTO]
