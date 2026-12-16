"""Pydantic v2 DTOs for document upload and document detail endpoints."""

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.common import AllowedExtension, ExtractionMethod, IngestionStatus


class UploadedDocumentItemDTO(BaseModel):
    """Single uploaded document acknowledgment in POST /api/v1/documents/upload."""

    model_config = ConfigDict(extra="forbid")

    document_id: UUID
    filename: str
    mime_type: str
    file_size_bytes: int = Field(ge=1)
    sha256_checksum: str = Field(pattern=r"^[a-fA-F0-9]{64}$")
    ingestion_status: IngestionStatus
    job_id: UUID


class UploadDocumentsResponse(BaseModel):
    """Response DTO for POST /api/v1/documents/upload (202 Accepted)."""

    model_config = ConfigDict(extra="forbid")

    workspace_id: UUID
    documents: list[UploadedDocumentItemDTO] = Field(min_length=1)


class DocumentPageSummaryDTO(BaseModel):
    """Normalized page summary returned inside DocumentDetailResponse."""

    model_config = ConfigDict(extra="forbid")

    page_id: UUID
    page_number: int = Field(ge=1)
    sheet_name: str | None = None
    extraction_method: ExtractionMethod
    width: float | None = None
    height: float | None = None
    rendered_image_url: str | None = None
    ocr_confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    element_count: int = Field(ge=0)


class DocumentDetailResponse(BaseModel):
    """Response DTO for GET /api/v1/documents/{id}."""

    model_config = ConfigDict(extra="forbid")

    id: UUID
    workspace_id: UUID
    filename: str
    mime_type: str
    file_extension: AllowedExtension
    file_size_bytes: int = Field(ge=1)
    sha256_checksum: str = Field(pattern=r"^[a-fA-F0-9]{64}$")
    page_count: int = Field(ge=0)
    ingestion_status: IngestionStatus
    metadata: dict[str, Any]
    pages: list[DocumentPageSummaryDTO]
    created_at: datetime
    updated_at: datetime
