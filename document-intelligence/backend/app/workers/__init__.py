from app.workers.ingestion_runner import run_document_ingestion
from app.workers.local_job_manager import (
    LocalJobManager,
    get_local_job_manager,
    reset_local_job_manager,
)

try:
    from app.workers.celery_app import (
        celery_app,
        dispatch_document_ingestion,
        get_execution_mode,
        ingest_document_task,
    )
except ImportError:
    celery_app = None
    dispatch_document_ingestion = None  # type: ignore[assignment]
    get_execution_mode = None  # type: ignore[assignment]
    ingest_document_task = None  # type: ignore[assignment]

__all__ = [
    "LocalJobManager",
    "celery_app",
    "dispatch_document_ingestion",
    "get_execution_mode",
    "get_local_job_manager",
    "ingest_document_task",
    "reset_local_job_manager",
    "run_document_ingestion",
]
