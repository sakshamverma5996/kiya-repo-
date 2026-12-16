from __future__ import annotations

import os
from typing import Any
from uuid import UUID

from app.services.document.storage import StorageBackend, get_storage_backend
from app.workers.ingestion_runner import run_document_ingestion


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


def _create_celery_app() -> Any:
    try:
        from celery import Celery
    except ImportError:
        return None

    broker_url = _get_env_or_setting("CELERY_BROKER_URL", "redis://redis:6379/0")
    result_backend = _get_env_or_setting(
        "CELERY_RESULT_BACKEND", "redis://redis:6379/1"
    )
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

    @celery_app.task(name="document_intelligence.ingest_document")
    def ingest_document_task(
        document_id: str,
        job_id: str,
        force_ocr: bool = False,
    ) -> None:
        session_factory = _resolve_sync_session_factory()
        storage = get_storage_backend()
        run_document_ingestion(
            document_id=UUID(document_id),
            job_id=UUID(job_id),
            session_factory=session_factory,
            storage=storage,
            force_ocr=force_ocr,
        )

else:

    def ingest_document_task(
        document_id: str,
        job_id: str,
        force_ocr: bool = False,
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
