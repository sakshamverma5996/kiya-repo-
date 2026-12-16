"""Versioned ExtractionResultDTO matching shared/schemas/extraction_result.schema.json."""

from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.common import CoverageStatus, ElementType, ExtractionMethod


class BoundingBoxDTO(BaseModel):
    """Spatial bounding box in PDF points or rendered pixels."""

    model_config = ConfigDict(extra="forbid")

    x0: float
    y0: float
    x1: float
    y1: float
    unit: Literal["pt", "px"]


class SpreadsheetRefDTO(BaseModel):
    """Exact sheet/row/column/cell provenance for XLSX and CSV elements."""

    model_config = ConfigDict(extra="forbid")

    sheet_name: str = Field(min_length=1)
    row_index: int = Field(ge=1)
    column_index: int = Field(ge=1)
    cell_range: str = Field(min_length=1)
    column_header: str | None = None
    formula: str | None = None


class ExtractedElementDTO(BaseModel):
    """Normalized structural element emitted by document extractors."""

    model_config = ConfigDict(extra="forbid")

    element_id: UUID
    document_id: UUID
    page_number: int = Field(ge=1)
    element_index: int = Field(ge=0)
    element_type: ElementType
    content_text: str
    bbox: BoundingBoxDTO | None = None
    spreadsheet_ref: SpreadsheetRefDTO | None = None
    confidence: float = Field(ge=0.0, le=1.0)
    metadata: dict[str, Any] = Field(default_factory=dict)


class ExtractedPageDTO(BaseModel):
    """Normalized page or logical spreadsheet sheet unit."""

    model_config = ConfigDict(extra="forbid")

    page_number: int = Field(ge=1)
    sheet_name: str | None = None
    extraction_method: ExtractionMethod
    raw_text: str
    width: float | None = None
    height: float | None = None
    rendered_image_uri: str | None = None
    ocr_confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    elements: list[ExtractedElementDTO]
    metadata: dict[str, Any] = Field(default_factory=dict)


class ExtractedCoverageItemDTO(BaseModel):
    """Per-page/sheet extraction accounting record."""

    model_config = ConfigDict(extra="forbid")

    page_number: int = Field(ge=1)
    sheet_name: str | None = None
    status: CoverageStatus
    char_count: int = Field(ge=0)
    element_count: int = Field(ge=0)
    error_reason: str | None = None


class ExtractionResultDTO(BaseModel):
    """Top-level ExtractionResultDTO v1.0.0 contract."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["1.0.0"] = "1.0.0"
    workspace_id: UUID
    document_id: UUID
    detected_mime_type: str = Field(min_length=1)
    detected_extension: Literal[
        "pdf", "docx", "xlsx", "csv", "txt", "png", "jpg", "jpeg", "tiff", "unknown"
    ]
    total_units: int = Field(ge=0)
    pages: list[ExtractedPageDTO]
    coverage_items: list[ExtractedCoverageItemDTO]
    warnings: list[str] = Field(default_factory=list)
