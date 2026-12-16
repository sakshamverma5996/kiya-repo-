from __future__ import annotations

import os
import random
from typing import Any
from uuid import UUID

from app.services.document.storage import StorageBackend, get_storage_backend
from app.workers.ingestion_runner import (
    TransientIngestionError,
    finalize_failed_job,
    run_document_ingestion,
)


def _get_env_or_setting(name: str, default: str) -> str:
    try:
        from app.core import config as config_mod

        settings = getattr(config_mod, "settings", None)
        if settings is None and hasattr(config_mod, "get_settings"):
            settings = config_mod.get_settings()

        if settings is not None:
            for attr in (name.lower(), name.upper()):
                if hasattr(settings, attr):
                    val = getattr(settings, attr)
                    if val is not None:
                        return str(val)
    except Exception:
        pass
    return os.getenv(name.upper(), default)


def get_execution_mode() -> str:
    return _get_env_or_setting("EXECUTION_MODE", "sync").strip().lower()


def compute_retry_countdown(
    retry_count: int,
    *,
    base_seconds: int | None = None,
    max_seconds: int | None = None,
    jitter: bool = True,
) -> int:
    """Compute bounded exponential backoff (in seconds) for Celery task retries."""
    base = (
        base_seconds
        if base_seconds is not None
        else int(_get_env_or_setting("CELERY_RETRY_BACKOFF_BASE_SECONDS", "5"))
    )
    cap = (
        max_seconds
        if max_seconds is not None
        else int(_get_env_or_setting("CELERY_RETRY_BACKOFF_MAX_SECONDS", "120"))
    )
    raw = min(max(1, base) * (2 ** max(0, retry_count)), max(1, cap))
    if jitter and raw > 1:
        spread = max(1, raw // 4)
        raw = min(max(1, cap), raw + random.randint(0, spread))
    return int(raw)


def _get_bool_setting(name: str, default: bool) -> bool:
    raw = _get_env_or_setting(name, "true" if default else "false").strip().lower()
    return raw in {"1", "true", "yes", "on"}


def _create_celery_app() -> Any:
    try:
        from celery import Celery
    except ImportError:
        return None

    broker_url = _get_env_or_setting("CELERY_BROKER_URL", "redis://redis:6379/0")
    result_backend = _get_env_or_setting(
        "CELERY_RESULT_BACKEND", "redis://redis:6379/1"
    )
    soft_limit = int(_get_env_or_setting("CELERY_TASK_SOFT_TIME_LIMIT_SECONDS", "600"))
    hard_limit = int(_get_env_or_setting("CELERY_TASK_TIME_LIMIT_SECONDS", "660"))
    prefetch = int(_get_env_or_setting("CELERY_WORKER_PREFETCH_MULTIPLIER", "1"))
    acks_late = _get_bool_setting("CELERY_TASK_ACKS_LATE", True)
    reject_on_lost = _get_bool_setting("CELERY_TASK_REJECT_ON_WORKER_LOST", True)

    app = Celery(
        "document_intelligence",
        broker=broker_url,
        backend=result_backend,
    )
    app.conf.update(
        task_serializer="json",
        result_serializer="json",
        accept_content=["json"],
        timezone="UTC",
        enable_utc=True,
        task_track_started=True,
        task_acks_late=acks_late,
        task_reject_on_worker_lost=reject_on_lost,
        worker_prefetch_multiplier=max(1, prefetch),
        task_soft_time_limit=max(1, soft_limit),
        task_time_limit=max(soft_limit + 10, hard_limit),
    )
    return app


celery_app = _create_celery_app()


def _resolve_sync_session_factory() -> Any:
    db_mod = None
    for mod_name in ("app.core.database", "app.core.db"):
        try:
            import importlib

            db_mod = importlib.import_module(mod_name)
            break
        except ImportError:
            continue

    if db_mod is not None:
        if hasattr(db_mod, "get_sync_session_factory"):
            return db_mod.get_sync_session_factory()
        for attr in ("SyncSessionLocal", "SessionLocal", "sync_session_factory"):
            if hasattr(db_mod, attr):
                return getattr(db_mod, attr)

    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    sync_url = _get_env_or_setting("DATABASE_URL_SYNC", "")
    if not sync_url:
        raise RuntimeError(
            "DATABASE_URL_SYNC is not configured for Celery worker execution"
        )
    engine = create_engine(sync_url, pool_pre_ping=True)
    return sessionmaker(bind=engine, autoflush=False, autocommit=False)


if celery_app is not None:
    _MAX_RETRIES = max(0, int(_get_env_or_setting("CELERY_TASK_MAX_RETRIES", "3")))

    @celery_app.task(
        bind=True,
        name="document_intelligence.ingest_document",
        max_retries=_MAX_RETRIES,
    )
    def ingest_document_task(
        self: Any,
        document_id: str,
        job_id: str,
        force_ocr: bool = False,
        allow_reprocess: bool = False,
    ) -> None:
        from celery.exceptions import MaxRetriesExceededError, SoftTimeLimitExceeded

        session_factory = _resolve_sync_session_factory()
        storage = get_storage_backend()
        retry_count = int(getattr(self.request, "retries", 0) or 0)
        task_id = getattr(self.request, "id", None)
        configured_max_retries = max(
            0, int(_get_env_or_setting("CELERY_TASK_MAX_RETRIES", "3"))
        )

        try:
            run_document_ingestion(
                document_id=UUID(document_id),
                job_id=UUID(job_id),
                session_factory=session_factory,
                storage=storage,
                force_ocr=force_ocr,
                task_id=task_id,
                retry_count=retry_count,
                allow_reprocess=allow_reprocess,
                raise_on_transient=True,
            )
        except (TransientIngestionError, SoftTimeLimitExceeded) as exc:
            if retry_count >= configured_max_retries:
                finalize_failed_job(
                    document_id=UUID(document_id),
                    job_id=UUID(job_id),
                    session_factory=session_factory,
                    error=exc,
                    retry_count=retry_count,
                    task_id=task_id,
                )
                raise
            countdown = compute_retry_countdown(retry_count)
            try:
                raise self.retry(
                    exc=exc,
                    countdown=countdown,
                    max_retries=configured_max_retries,
                )
            except MaxRetriesExceededError:
                finalize_failed_job(
                    document_id=UUID(document_id),
                    job_id=UUID(job_id),
                    session_factory=session_factory,
                    error=exc,
                    retry_count=retry_count,
                    task_id=task_id,
                )
                raise

else:

    def ingest_document_task(
        document_id: str,
        job_id: str,
        force_ocr: bool = False,
        allow_reprocess: bool = False,
    ) -> None:
        raise RuntimeError(
            "Celery is not installed in the current environment"
        )


def dispatch_document_ingestion(
    document_id: UUID | str,
    job_id: UUID | str,
    *,
    force_ocr: bool = False,
    session_factory: Any = None,
    storage: StorageBackend | None = None,
) -> str | None:
    """Dispatch ingestion via Celery when EXECUTION_MODE == 'celery', else run synchronously."""
    mode = get_execution_mode()
    if mode == "celery":
        if celery_app is None:
            raise RuntimeError(
                "EXECUTION_MODE is set to 'celery', but the 'celery' package is not installed"
            )
        async_result = ingest_document_task.delay(
            str(document_id),
            str(job_id),
            force_ocr=force_ocr,
        )
        return str(async_result.id)

    resolved_factory = session_factory or _resolve_sync_session_factory()
    resolved_storage = storage or get_storage_backend()
    run_document_ingestion(
        document_id=document_id,
        job_id=job_id,
        session_factory=resolved_factory,
        storage=resolved_storage,
        force_ocr=force_ocr,
    )
    return None
