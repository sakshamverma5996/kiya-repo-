"""Aggregated /api/v1 router."""

from fastapi import APIRouter

from app.api.v1 import documents, health, intelligence, jobs, settings, workspaces

api_v1_router = APIRouter(prefix="/api/v1")
api_v1_router.include_router(health.router)
api_v1_router.include_router(workspaces.router)
api_v1_router.include_router(documents.router)
api_v1_router.include_router(jobs.router)
api_v1_router.include_router(settings.router)
api_v1_router.include_router(intelligence.router)
