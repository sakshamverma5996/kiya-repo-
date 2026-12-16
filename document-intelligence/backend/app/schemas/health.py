"""Pydantic v2 DTOs for GET /api/v1/health and GET /api/v1/ready."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict


class HealthResponse(BaseModel):
    """Liveness response matching shared/api-contracts/health.schema.json."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["ok"]
    service: str
    version: str
    integrity_mode: str
    timestamp: datetime


class DependencyCheck(BaseModel):
    """Status of an individual backend dependency."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["ok", "unavailable", "not_configured"]
    detail: str | None = None


class ReadinessChecks(BaseModel):
    """Dependency check map."""

    model_config = ConfigDict(extra="forbid")

    database: DependencyCheck
    storage: DependencyCheck


class ReadinessResponse(BaseModel):
    """Readiness response matching shared/api-contracts/health.schema.json."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["ready", "degraded"]
    checks: ReadinessChecks
    timestamp: datetime
