"""Pydantic v2 DTOs for Grok-powered summarization, Q&A, conversations, and comparison."""

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class VerifiedCitationDTO(BaseModel):
    """Locally validated citation anchored to a document, page/sheet, and quote."""

    model_config = ConfigDict(extra="allow", from_attributes=True)

    document_id: UUID
    filename: str = ""
    page_number: int | None = Field(default=None, ge=1)
    sheet_name: str | None = None
    cell_ref: str | None = None
    quoted_text: str = ""
    verification_status: Literal[
        "VERIFIED", "PARTIALLY_SUPPORTED", "UNSUPPORTED"
    ] = "VERIFIED"


class AIUsageSummaryDTO(BaseModel):
    """Per-request AI token and cost usage summary."""

    model_config = ConfigDict(extra="allow", from_attributes=True)

    model: str = ""
    input_tokens: int = Field(default=0, ge=0)
    cached_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    reasoning_tokens: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)
    estimated_cost_usd: float = Field(default=0.0, ge=0.0)
    latency_ms: float = Field(default=0.0, ge=0.0)


class GenerateSummaryRequest(BaseModel):
    """Request DTO for POST /api/v1/summaries/generate."""

    model_config = ConfigDict(extra="allow")

    workspace_id: UUID
    document_id: UUID | None = None
    document_ids: list[UUID] | None = None
    detail_level: Literal["brief", "standard", "detailed"] = "standard"
    title: str | None = Field(default=None, max_length=255)
    transmission_consent: bool = False


class SummaryDetailResponse(BaseModel):
    """Response DTO for summary generation and retrieval."""

    model_config = ConfigDict(extra="allow", from_attributes=True)

    summary_id: UUID | None = None
    workspace_id: UUID | None = None
    document_id: UUID | None = None
    title: str = "Document Summary"
    detail_level: str = "standard"
    executive_summary: str = ""
    section_summaries: list[dict[str, Any]] = Field(default_factory=list)
    key_findings: list[Any] = Field(default_factory=list)
    important_dates: list[Any] = Field(default_factory=list)
    important_figures: list[Any] = Field(default_factory=list)
    entities: list[Any] = Field(default_factory=list)
    action_items: list[Any] = Field(default_factory=list)
    conclusions: list[Any] = Field(default_factory=list)
    citations: list[dict[str, Any]] = Field(default_factory=list)
    insufficient_evidence: bool = False
    verification_status: str = "PENDING"
    usage: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime | None = None


class SummaryListResponse(BaseModel):
    """Response DTO for GET /api/v1/summaries."""

    model_config = ConfigDict(extra="allow")

    summaries: list[dict[str, Any]] = Field(default_factory=list)
    total: int = Field(default=0, ge=0)


class AskQuestionRequest(BaseModel):
    """Request DTO for POST /api/v1/questions/ask."""

    model_config = ConfigDict(extra="allow")

    workspace_id: UUID
    document_ids: list[UUID] = Field(default_factory=list)
    question: str = Field(min_length=1, max_length=4000)
    conversation_id: UUID | None = None
    transmission_consent: bool = False


class AskQuestionResponse(BaseModel):
    """Response DTO for POST /api/v1/questions/ask."""

    model_config = ConfigDict(extra="allow", from_attributes=True)

    conversation_id: UUID
    message_id: UUID
    answer_text: str
    insufficient_evidence: bool = False
    citations: list[dict[str, Any]] = Field(default_factory=list)
    usage: dict[str, Any] = Field(default_factory=dict)
    latency_ms: int = Field(default=0, ge=0)


class ConversationMessageDTO(BaseModel):
    """Persisted message inside a Q&A conversation."""

    model_config = ConfigDict(extra="allow", from_attributes=True)

    id: UUID
    conversation_id: UUID
    role: Literal["user", "assistant"]
    content: str
    insufficient_evidence: bool = False
    citations: list[dict[str, Any]] = Field(default_factory=list)
    usage: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime


class ConversationSummaryDTO(BaseModel):
    """Conversation header DTO for GET /api/v1/conversations."""

    model_config = ConfigDict(extra="allow", from_attributes=True)

    id: UUID
    workspace_id: UUID
    scope_type: Literal["DOCUMENT", "MULTI_DOCUMENT"]
    document_ids: list[UUID] = Field(default_factory=list)
    title: str
    created_at: datetime
    updated_at: datetime


class ConversationListResponse(BaseModel):
    """Response DTO for GET /api/v1/conversations."""

    model_config = ConfigDict(extra="allow")

    conversations: list[ConversationSummaryDTO] = Field(default_factory=list)


class ConversationDetailResponse(ConversationSummaryDTO):
    """Response DTO for GET /api/v1/conversations/{conversation_id}."""

    model_config = ConfigDict(extra="allow", from_attributes=True)

    messages: list[ConversationMessageDTO] = Field(default_factory=list)


class CompareWorkspaceRequest(BaseModel):
    """Request DTO for POST /api/v1/workspaces/{workspace_id}/compare."""

    model_config = ConfigDict(extra="allow")

    document_ids: list[UUID] = Field(default_factory=list)
    focus_topic: str | None = Field(default=None, max_length=1000)
    transmission_consent: bool = False


class CompareWorkspaceResponse(BaseModel):
    """Response DTO for POST /api/v1/workspaces/{workspace_id}/compare."""

    model_config = ConfigDict(extra="allow", from_attributes=True)

    workspace_id: UUID | None = None
    common_themes: list[Any] = Field(default_factory=list)
    comparisons: list[Any] = Field(default_factory=list)
    important_dates: list[Any] = Field(default_factory=list)
    numerical_comparisons: list[Any] = Field(default_factory=list)
    contradictions: list[Any] = Field(default_factory=list)
    insufficient_evidence: bool = False
    usage: dict[str, Any] = Field(default_factory=dict)


class ConflictsListResponse(BaseModel):
    """Response DTO for GET /api/v1/conflicts/{workspace_id}."""

    model_config = ConfigDict(extra="allow")

    workspace_id: UUID
    total: int = Field(default=0, ge=0)
    conflicts: list[dict[str, Any]] = Field(default_factory=list)
