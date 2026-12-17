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


class DocumentLibraryItemDTO(BaseModel):
    """Document item returned in GET /api/v1/documents."""

    model_config = ConfigDict(extra="forbid")

    id: UUID
    workspace_id: UUID
    filename: str
    mime_type: str
    file_extension: AllowedExtension
    file_size_bytes: int = Field(ge=0)
    sha256_checksum: str = Field(pattern=r"^[a-fA-F0-9]{64}$")
    is_duplicate: bool = False
    page_count: int = Field(ge=0)
    ingestion_status: IngestionStatus
    metadata: dict[str, Any]
    created_at: datetime
    updated_at: datetime


class DocumentListResponse(BaseModel):
    """Response DTO for GET /api/v1/documents."""

    model_config = ConfigDict(extra="forbid")

    items: list[DocumentLibraryItemDTO]
    total: int = Field(ge=0)


class DocumentElementDTO(BaseModel):
    """Normalized structural element on a document page."""

    model_config = ConfigDict(extra="forbid")

    id: UUID
    element_index: int = Field(ge=0)
    element_type: str
    content_text: str
    bbox: dict[str, Any] | None = None
    spreadsheet_ref: dict[str, Any] | None = None
    confidence: float = Field(ge=0.0, le=1.0)
    metadata: dict[str, Any] = Field(default_factory=dict)


class DocumentPageDetailResponse(BaseModel):
    """Response DTO for GET /api/v1/documents/{id}/pages/{page_number}."""

    model_config = ConfigDict(extra="forbid")

    page_id: UUID
    document_id: UUID
    workspace_id: UUID
    page_number: int = Field(ge=1)
    sheet_name: str | None = None
    extraction_method: ExtractionMethod
    raw_text: str
    width: float | None = None
    height: float | None = None
    rendered_image_url: str | None = None
    ocr_confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    elements: list[DocumentElementDTO] = Field(default_factory=list)


class DocumentSearchMatchDTO(BaseModel):
    """Single in-document search match."""

    model_config = ConfigDict(extra="forbid")

    page_number: int = Field(ge=1)
    sheet_name: str | None = None
    element_id: UUID | None = None
    snippet: str


class DocumentSearchResponse(BaseModel):
    """Response DTO for GET /api/v1/documents/{id}/search."""

    model_config = ConfigDict(extra="forbid")

    document_id: UUID
    query: str
    matches: list[DocumentSearchMatchDTO] = Field(default_factory=list)


class RemoteFileFailureDTO(BaseModel):
    """Failure detail when deleting a remote AI provider file."""

    model_config = ConfigDict(extra="allow")

    remote_file_id: str
    error: str


class DeleteDocumentResponse(BaseModel):
    """Response DTO for DELETE /api/v1/documents/{id}."""

    model_config = ConfigDict(extra="forbid")

    document_id: UUID
    local_deleted: bool
    remote_files_deleted: list[str] = Field(default_factory=list)
    remote_files_failed: list[dict[str, Any]] = Field(default_factory=list)


class RemoteFilesCleanupResponse(BaseModel):
    """Response DTO for POST /api/v1/documents/{id}/remote-files/cleanup."""

    model_config = ConfigDict(extra="forbid")

    document_id: UUID
    remote_files_deleted: list[str] = Field(default_factory=list)
    remote_files_failed: list[dict[str, Any]] = Field(default_factory=list)
