"""Liveness and dependency readiness endpoints."""

from datetime import datetime, timezone

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse

from app.api.deps import check_storage_health, get_app_settings
from app.core.config import Settings
from app.core.database import check_database_health
from app.schemas.health import (
    DependencyCheck,
    HealthResponse,
    ReadinessChecks,
    ReadinessResponse,
)

router = APIRouter(tags=["health"])


@router.get(
    "/health",
    response_model=HealthResponse,
    status_code=200,
    summary="Liveness probe",
)
async def health_check(settings: Settings = Depends(get_app_settings)) -> HealthResponse:
    """Return service liveness metadata."""
    return HealthResponse(
        status="ok",
        service=settings.APP_NAME,
        version=settings.APP_VERSION,
        integrity_mode=settings.INTEGRITY_MODE,
        timestamp=datetime.now(timezone.utc),
    )


@router.get(
    "/ready",
    response_model=ReadinessResponse,
    responses={503: {"model": ReadinessResponse}},
    summary="Readiness probe",
)
async def readiness_check() -> ReadinessResponse | JSONResponse:
    """Verify PostgreSQL/SQLite database and storage backend readiness."""
    db_ok, db_detail = await check_database_health()
    storage_status, storage_detail = await check_storage_health()

    db_check = DependencyCheck(
        status="ok" if db_ok else "unavailable",
        detail=db_detail,
    )
    storage_check = DependencyCheck(
        status=storage_status,  # type: ignore[arg-type]
        detail=storage_detail,
    )

    is_ready = db_ok and storage_status == "ok"
    payload = ReadinessResponse(
        status="ready" if is_ready else "degraded",
        checks=ReadinessChecks(database=db_check, storage=storage_check),
        timestamp=datetime.now(timezone.utc),
    )
    if not is_ready:
        return JSONResponse(status_code=503, content=payload.model_dump(mode="json"))
    return payload
