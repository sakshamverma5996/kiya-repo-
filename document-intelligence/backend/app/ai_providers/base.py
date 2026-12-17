"""Provider-agnostic AI DTOs and abstract base interface."""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field


class RemoteFileInfo(BaseModel):
    """Metadata describing a file uploaded to an upstream AI provider."""

    remote_file_id: str
    filename: str
    byte_size: int = 0
    purpose: str = "assistants"
    expires_at: datetime | None = None
    status: str = "ACTIVE"
    raw_metadata: dict[str, Any] = Field(default_factory=dict)


class AIUsageMetrics(BaseModel):
    """Normalized token consumption, cost estimate, and latency metrics."""

    provider: str = "grok"
    model: str = ""
    input_tokens: int = 0
    cached_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: int = 0
    total_tokens: int = 0
    estimated_cost_usd: float = 0.0
    latency_ms: float = 0.0


class AIResponse(BaseModel):
    """Unified AI provider response returned by `generate_response`."""

    response_id: str | None = None
    provider: str = "grok"
    model: str
    text: str = ""
    parsed_json: dict[str, Any] | list[Any] | None = None
    usage: AIUsageMetrics = Field(default_factory=AIUsageMetrics)
    finish_reason: str | None = None
    raw_response: dict[str, Any] = Field(default_factory=dict)


class ConnectionTestResult(BaseModel):
    """Connectivity and authentication check result for Settings."""

    ok: bool
    provider: str = "grok"
    model: str
    latency_ms: int
    message: str
    available_models: list[str] = Field(default_factory=list)


class AIProvider(ABC):
    """Abstract interface implemented by upstream AI providers (e.g., GrokProvider)."""

    provider_name: str = "abstract"

    @abstractmethod
    async def test_connection(self, model: str | None = None) -> ConnectionTestResult:
        """Verify API key validity and reachability without leaking secrets."""

    @abstractmethod
    async def upload_file(
        self,
        file_path: Path,
        *,
        filename: str,
        expires_after_seconds: int | None = None,
    ) -> RemoteFileInfo:
        """Upload a local file to the provider's Files API."""

    @abstractmethod
    async def delete_file(self, remote_file_id: str) -> bool:
        """Delete a previously uploaded file from the provider."""

    @abstractmethod
    async def generate_response(
        self,
        *,
        messages: list[dict[str, Any]],
        model: str | None = None,
        file_ids: list[str] | None = None,
        json_schema: dict[str, Any] | None = None,
        schema_name: str | None = None,
        prompt_cache_key: str | None = None,
        temperature: float | None = None,
        max_output_tokens: int | None = None,
    ) -> AIResponse:
        """Generate a text or schema-constrained JSON response."""

    @abstractmethod
    async def extract_text_from_image(
        self,
        image_bytes: bytes,
        *,
        page_number: int,
        model: str | None = None,
    ) -> tuple[str, float, AIUsageMetrics]:
        """Extract OCR text and confidence [0..1] from a rendered page image."""
