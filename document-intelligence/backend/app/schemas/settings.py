"""Pydantic v2 DTOs for desktop settings, credential status, and usage telemetry."""

from pydantic import BaseModel, ConfigDict, Field


class UsageTotalsDTO(BaseModel):
    """Aggregated local Grok API token and cost telemetry."""

    model_config = ConfigDict(extra="forbid")

    total_requests: int = Field(default=0, ge=0)
    total_input_tokens: int = Field(default=0, ge=0)
    total_cached_tokens: int = Field(default=0, ge=0)
    total_output_tokens: int = Field(default=0, ge=0)
    total_reasoning_tokens: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)
    total_estimated_cost_usd: float = Field(default=0.0, ge=0.0)


class SettingsResponse(BaseModel):
    """Response DTO for GET /api/v1/settings and PUT /api/v1/settings."""

    model_config = ConfigDict(extra="forbid")

    api_key_configured: bool
    api_key_last4: str | None = None
    credential_backend: str
    selected_model: str
    available_models: list[str]
    storage_path: str
    database_path: str
    execution_mode: str
    require_transmission_consent: bool
    auto_delete_remote_files: bool
    usage_summary: UsageTotalsDTO


class UpdateSettingsRequest(BaseModel):
    """Request DTO for PUT /api/v1/settings."""

    model_config = ConfigDict(extra="forbid")

    selected_model: str | None = Field(default=None, min_length=1, max_length=128)
    storage_path: str | None = Field(default=None, min_length=1, max_length=1024)
    require_transmission_consent: bool | None = None
    auto_delete_remote_files: bool | None = None
    api_key: str | None = Field(default=None, max_length=512)
    clear_api_key: bool = False


class TestGrokRequest(BaseModel):
    """Request DTO for POST /api/v1/settings/test-grok."""

    model_config = ConfigDict(extra="forbid")

    api_key: str | None = Field(default=None, max_length=512)
    model: str | None = Field(default=None, min_length=1, max_length=128)


class TestGrokResponse(BaseModel):
    """Response DTO for POST /api/v1/settings/test-grok."""

    model_config = ConfigDict(extra="forbid")

    ok: bool
    model: str
    latency_ms: int = Field(default=0, ge=0)
    message: str
