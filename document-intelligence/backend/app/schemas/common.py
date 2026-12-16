"""Shared Pydantic enums and canonical error envelope schemas."""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

ExtractionMethod = Literal[
    "PYMUPDF", "DOCLING", "PADDLEOCR", "OPENPYXL", "CSV_TEXT", "HYBRID"
]
ElementType = Literal[
    "heading",
    "paragraph",
    "table",
    "table_cell",
    "list_item",
    "ocr_block",
    "spreadsheet_row",
    "caption",
]
CoverageStatus = Literal["PENDING", "INDEXED", "OCR_APPLIED", "SKIPPED", "FAILED"]
IngestionStatus = Literal[
    "PENDING", "PROCESSING", "INDEXED", "PARTIAL_SUCCESS", "FAILED"
]
AllowedExtension = Literal[
    "pdf", "docx", "xlsx", "csv", "txt", "png", "jpg", "jpeg", "tiff"
]
WorkspaceStatus = Literal["ACTIVE", "ARCHIVED"]
JobType = Literal["INGESTION", "SUMMARIZATION", "CONFLICT_SCAN", "EVALUATION"]
JobStatus = Literal[
    "QUEUED", "RUNNING", "PARTIAL_SUCCESS", "COMPLETED", "FAILED", "CANCELLED"
]
JobStage = Literal[
    "QUEUED",
    "UPLOADED",
    "PARSING",
    "OCR",
    "EVIDENCE_EXTRACTION",
    "INDEXING",
    "SUMMARIZING",
    "VERIFYING",
    "DONE",
]
ErrorCode = Literal[
    "BAD_REQUEST",
    "NOT_FOUND",
    "CONFLICT",
    "PAYLOAD_TOO_LARGE",
    "VALIDATION_ERROR",
    "RATE_LIMITED",
    "INTERNAL_ERROR",
    "DEPENDENCY_UNAVAILABLE",
]


class ErrorDetailDTO(BaseModel):
    """Single field-level validation or error detail."""

    model_config = ConfigDict(extra="allow")

    field: str
    issue: str


class ErrorPayloadDTO(BaseModel):
    """Inner error object matching shared/schemas/error_response.schema.json."""

    model_config = ConfigDict(extra="forbid")

    code: ErrorCode
    message: str = Field(min_length=1)
    details: list[ErrorDetailDTO] | None = None
    request_id: str = Field(min_length=1)
    timestamp: datetime


class ErrorResponseDTO(BaseModel):
    """Canonical error response envelope."""

    model_config = ConfigDict(extra="forbid")

    error: ErrorPayloadDTO
