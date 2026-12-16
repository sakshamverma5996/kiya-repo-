"""Pydantic schemas package exports."""

from app.schemas.common import ErrorDetailDTO, ErrorPayloadDTO, ErrorResponseDTO
from app.schemas.documents import (
    DocumentDetailResponse,
    DocumentPageSummaryDTO,
    UploadDocumentsResponse,
    UploadedDocumentItemDTO,
)
from app.schemas.extraction_dto import (
    BoundingBoxDTO,
    ExtractedCoverageItemDTO,
    ExtractedElementDTO,
    ExtractedPageDTO,
    ExtractionResultDTO,
    SpreadsheetRefDTO,
)
from app.schemas.health import DependencyCheck, HealthResponse, ReadinessChecks, ReadinessResponse
from app.schemas.jobs import ProcessingJobStatusResponse
from app.schemas.workspaces import (
    CreateWorkspaceRequest,
    DocumentCoverageItemDTO,
    FailedOrSkippedItemDTO,
    WorkspaceConfigDTO,
    WorkspaceCoverageResponse,
    WorkspaceResponse,
)

__all__ = [
    "ErrorDetailDTO",
    "ErrorPayloadDTO",
    "ErrorResponseDTO",
    "BoundingBoxDTO",
    "SpreadsheetRefDTO",
    "ExtractedElementDTO",
    "ExtractedPageDTO",
    "ExtractedCoverageItemDTO",
    "ExtractionResultDTO",
    "HealthResponse",
    "DependencyCheck",
    "ReadinessChecks",
    "ReadinessResponse",
    "WorkspaceConfigDTO",
    "CreateWorkspaceRequest",
    "WorkspaceResponse",
    "FailedOrSkippedItemDTO",
    "DocumentCoverageItemDTO",
    "WorkspaceCoverageResponse",
    "UploadedDocumentItemDTO",
    "UploadDocumentsResponse",
    "DocumentPageSummaryDTO",
    "DocumentDetailResponse",
    "ProcessingJobStatusResponse",
]
