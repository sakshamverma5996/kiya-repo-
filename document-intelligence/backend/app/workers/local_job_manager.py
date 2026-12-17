"""Local thread-pool background job manager for Windows desktop ingestion."""

from __future__ import annotations

import asyncio
import logging
import os
import random
import threading
import time
import uuid
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any
from uuid import UUID

from sqlalchemy import select

from app.core.config import get_settings
from app.core.database import get_sync_session_factory
from app.services.document.storage import StorageBackend, get_storage_backend
from app.workers.ingestion_runner import (
    COMPLETED_COVERAGE_STATUSES,
    TransientIngestionError,
    _build_cancel_details,
    _is_async_session_factory,
    _load_orm_models,
    _log_ingestion_event,
    _to_uuid,
    finalize_failed_job,
    run_document_ingestion,
)
from app.workers.job_state import (
    NON_RETRYABLE_TERMINAL_STATUSES,
    TERMINAL_JOB_STATUSES,
    transition_job_state,
)

logger = logging.getLogger(__name__)


def _run_async_helper(coro_fn: Callable[[], Any]) -> Any:
    """Execute an async coroutine safely whether or not an event loop is running."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro_fn())
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro_fn()).result()


class LocalJobManager:
    """Concurrent local background queue with cooperative cancel and startup recovery."""

    def __init__(
        self,
        *,
        max_workers: int = 2,
        session_factory: Any = None,
        storage: StorageBackend | None = None,
        max_retries: int | None = None,
        backoff_base_seconds: float | None = None,
        backoff_max_seconds: float | None = None,
    ) -> None:
        self._max_workers = max(1, int(max_workers))
        self._default_session_factory = session_factory
        self._default_storage = storage
        self._max_retries_override = max_retries
        self._backoff_base_override = backoff_base_seconds
        self._backoff_max_override = backoff_max_seconds

        self._lock = threading.RLock()
        self._shutdown_event = threading.Event()
        self._executor = ThreadPoolExecutor(
            max_workers=self._max_workers,
            thread_name_prefix="doc-intel-worker",
        )
        self._active_futures: dict[UUID, Future[None]] = {}
        self._cancel_events: dict[UUID, threading.Event] = {}
        self._task_ids: dict[UUID, str] = {}

    @property
    def is_shutdown(self) -> bool:
        """Return True once shutdown() has been invoked."""
        return self._shutdown_event.is_set()

    @property
    def active_job_count(self) -> int:
        """Return the number of currently queued or running local jobs."""
        with self._lock:
            return sum(1 for fut in self._active_futures.values() if not fut.done())

    def _resolve_session_factory(self, session_factory: Any = None) -> Any:
        if session_factory is not None:
            return session_factory
        if self._default_session_factory is not None:
            return self._default_session_factory
        return get_sync_session_factory()

    def _resolve_storage(self, storage: StorageBackend | None = None) -> StorageBackend:
        if storage is not None:
            return storage
        if self._default_storage is not None:
            return self._default_storage
        return get_storage_backend()

    def _resolve_max_retries(self) -> int:
        if self._max_retries_override is not None:
            return max(0, int(self._max_retries_override))
        settings = get_settings()
        return max(0, int(getattr(settings, "CELERY_TASK_MAX_RETRIES", 3)))

    def _compute_backoff_seconds(self, attempt: int) -> float:
        settings = get_settings()
        base = (
            float(self._backoff_base_override)
            if self._backoff_base_override is not None
            else float(getattr(settings, "CELERY_RETRY_BACKOFF_BASE_SECONDS", 5))
        )
        cap = (
            float(self._backoff_max_override)
            if self._backoff_max_override is not None
            else float(getattr(settings, "CELERY_RETRY_BACKOFF_MAX_SECONDS", 120))
        )
        raw = min(max(0.0, base) * (2 ** max(0, attempt)), max(0.0, cap))
        if (
            self._backoff_base_override is None
            and self._backoff_max_override is None
            and raw > 1.0
        ):
            spread = max(1, int(raw) // 4)
            raw = min(max(1.0, cap), raw + random.randint(0, spread))
        return float(raw)

    def _cleanup_job(self, job_uuid: UUID) -> None:
        with self._lock:
            self._active_futures.pop(job_uuid, None)
            self._cancel_events.pop(job_uuid, None)
            self._task_ids.pop(job_uuid, None)

    def _mark_cancelled_in_db(
        self,
        doc_uuid: UUID,
        job_uuid: UUID,
        session_factory: Any,
        *,
        task_id: str | None = None,
    ) -> None:
        Document, _, _, CoverageRecord, ProcessingJob = _load_orm_models()

        def _apply_sync(session: Any) -> None:
            job = session.get(ProcessingJob, job_uuid)
            document = session.get(Document, doc_uuid)
            committed_cov = list(
                session.scalars(
                    select(CoverageRecord).where(CoverageRecord.document_id == doc_uuid)
                ).all()
            )
            done_ok = sum(
                1 for r in committed_cov if r.status in COMPLETED_COVERAGE_STATUSES
            )
            failed_rows = [r for r in committed_cov if r.status == "FAILED"]
            expected_total = max(
                document.page_count if document else 0,
                done_ok + len(failed_rows),
            )
            remaining = max(0, expected_total - (done_ok + len(failed_rows)))

            if job is not None and job.status not in NON_RETRYABLE_TERMINAL_STATUSES:
                transition_job_state(
                    job,
                    "CANCELLED",
                    current_stage="DONE",
                    total_units=expected_total,
                    processed_units=done_ok,
                    failed_units=len(failed_rows),
                    error_details=_build_cancel_details(
                        remaining_pages=remaining,
                        failed_pages=sorted(r.page_number for r in failed_rows),
                    ),
                )
            if document is not None and document.ingestion_status in (
                "PENDING",
                "PROCESSING",
            ):
                document.ingestion_status = "FAILED"
            session.commit()

        if _is_async_session_factory(session_factory):
            async def _apply_async() -> None:
                async with session_factory() as session:
                    job = await session.get(ProcessingJob, job_uuid)
                    document = await session.get(Document, doc_uuid)
                    res = await session.scalars(
                        select(CoverageRecord).where(CoverageRecord.document_id == doc_uuid)
                    )
                    committed_cov = list(res.all())
                    done_ok = sum(
                        1 for r in committed_cov if r.status in COMPLETED_COVERAGE_STATUSES
                    )
                    failed_rows = [r for r in committed_cov if r.status == "FAILED"]
                    expected_total = max(
                        document.page_count if document else 0,
                        done_ok + len(failed_rows),
                    )
                    remaining = max(0, expected_total - (done_ok + len(failed_rows)))
                    if job is not None and job.status not in NON_RETRYABLE_TERMINAL_STATUSES:
                        transition_job_state(
                            job,
                            "CANCELLED",
                            current_stage="DONE",
                            total_units=expected_total,
                            processed_units=done_ok,
                            failed_units=len(failed_rows),
                            error_details=_build_cancel_details(
                                remaining_pages=remaining,
                                failed_pages=sorted(r.page_number for r in failed_rows),
                            ),
                        )
                    if document is not None and document.ingestion_status in (
                        "PENDING",
                        "PROCESSING",
                    ):
                        document.ingestion_status = "FAILED"
                    await session.commit()

            _run_async_helper(_apply_async)
        else:
            with session_factory() as session:
                _apply_sync(session)

        _log_ingestion_event(
            logging.INFO,
            "Local background ingestion cancelled",
            job_id=job_uuid,
            document_id=doc_uuid,
            task_id=task_id,
            stage="CANCELLED",
        )

    def _run_job_with_retries(
        self,
        doc_uuid: UUID,
        job_uuid: UUID,
        *,
        force_ocr: bool,
        allow_reprocess: bool,
        vision_ocr_fn: Callable[[bytes, int], tuple[str, float]] | None,
        cancel_event: threading.Event,
        task_id: str,
        session_factory: Any,
        storage: StorageBackend | None,
    ) -> None:
        resolved_sf = self._resolve_session_factory(session_factory)
        resolved_storage = self._resolve_storage(storage)
        max_retries = self._resolve_max_retries()

        def _cancel_check() -> bool:
            return cancel_event.is_set() or self._shutdown_event.is_set()

        for attempt in range(max_retries + 1):
            if _cancel_check():
                self._mark_cancelled_in_db(
                    doc_uuid, job_uuid, resolved_sf, task_id=task_id
                )
                return

            try:
                run_document_ingestion(
                    document_id=doc_uuid,
                    job_id=job_uuid,
                    session_factory=resolved_sf,
                    storage=resolved_storage,
                    force_ocr=force_ocr,
                    task_id=task_id,
                    retry_count=attempt,
                    allow_reprocess=allow_reprocess,
                    raise_on_transient=True,
                    cancel_check=_cancel_check,
                    vision_ocr_fn=vision_ocr_fn,
                )
                return
            except TransientIngestionError as exc:
                if _cancel_check():
                    self._mark_cancelled_in_db(
                        doc_uuid, job_uuid, resolved_sf, task_id=task_id
                    )
                    return

                if attempt >= max_retries:
                    finalize_failed_job(
                        document_id=doc_uuid,
                        job_id=job_uuid,
                        session_factory=resolved_sf,
                        error=exc,
                        retry_count=attempt,
                        task_id=task_id,
                    )
                    return

                delay = self._compute_backoff_seconds(attempt)
                _log_ingestion_event(
                    logging.WARNING,
                    f"Retrying local ingestion after transient error in {delay:.2f}s",
                    job_id=job_uuid,
                    document_id=doc_uuid,
                    task_id=task_id,
                    stage="RETRY_WAIT",
                    retry_count=attempt + 1,
                    failure_reason=str(exc),
                )
                deadline = time.monotonic() + delay
                while time.monotonic() < deadline:
                    if _cancel_check():
                        self._mark_cancelled_in_db(
                            doc_uuid, job_uuid, resolved_sf, task_id=task_id
                        )
                        return
                    step = min(0.25, max(0.0, deadline - time.monotonic()))
                    if cancel_event.wait(timeout=step):
                        self._mark_cancelled_in_db(
                            doc_uuid, job_uuid, resolved_sf, task_id=task_id
                        )
                        return
            except Exception as exc:
                _log_ingestion_event(
                    logging.ERROR,
                    "Unexpected local background worker error",
                    job_id=job_uuid,
                    document_id=doc_uuid,
                    task_id=task_id,
                    stage="FAILED",
                    retry_count=attempt,
                    failure_reason=str(exc),
                )
                logger.exception(
                    "LocalJobManager failed unexpectedly for job %s", job_uuid
                )
                return

    def enqueue_ingestion(
        self,
        document_id: UUID | str,
        job_id: UUID | str,
        workspace_id: UUID | str,
        *,
        force_ocr: bool = False,
        allow_reprocess: bool = False,
        vision_ocr_fn: Callable[[bytes, int], tuple[str, float]] | None = None,
        session_factory: Any = None,
        storage: StorageBackend | None = None,
    ) -> str:
        """Enqueue a document ingestion job onto the local ThreadPoolExecutor."""
        doc_uuid = _to_uuid(document_id)
        job_uuid = _to_uuid(job_id)
        _to_uuid(workspace_id)

        with self._lock:
            if self._shutdown_event.is_set():
                raise RuntimeError("LocalJobManager has been shut down")

            existing = self._active_futures.get(job_uuid)
            if existing is not None and not existing.done():
                return self._task_ids[job_uuid]

            cancel_event = threading.Event()
            task_id = f"local-{uuid.uuid4().hex[:12]}"
            self._cancel_events[job_uuid] = cancel_event
            self._task_ids[job_uuid] = task_id

            future = self._executor.submit(
                self._run_job_with_retries,
                doc_uuid,
                job_uuid,
                force_ocr=force_ocr,
                allow_reprocess=allow_reprocess,
                vision_ocr_fn=vision_ocr_fn,
                cancel_event=cancel_event,
                task_id=task_id,
                session_factory=session_factory,
                storage=storage,
            )
            self._active_futures[job_uuid] = future
            future.add_done_callback(lambda _fut, jid=job_uuid: self._cleanup_job(jid))
            return task_id

    def wait_for_job(self, job_id: UUID | str, timeout: float | None = None) -> bool:
        """Wait for a tracked local job future to complete; returns True if finished."""
        job_uuid = _to_uuid(job_id)
        with self._lock:
            fut = self._active_futures.get(job_uuid)
        if fut is None:
            return True
        try:
            fut.result(timeout=timeout)
            return True
        except TimeoutError:
            return False

    def cancel_job(
        self,
        job_id: UUID | str,
        session_factory: Any = None,
    ) -> bool:
        """Signal cooperative cancellation for running jobs or cancel queued jobs atomically."""
        job_uuid = _to_uuid(job_id)
        with self._lock:
            cancel_event = self._cancel_events.get(job_uuid)
            active_fut = self._active_futures.get(job_uuid)
            is_active = active_fut is not None and not active_fut.done()
            if cancel_event is not None:
                cancel_event.set()

        resolved_sf = self._resolve_session_factory(session_factory)
        Document, _, _, _, ProcessingJob = _load_orm_models()

        def _cancel_in_session_sync(session: Any) -> bool:
            job = session.scalars(
                select(ProcessingJob)
                .where(ProcessingJob.id == job_uuid)
                .with_for_update()
            ).first()
            if job is None:
                return False
            if job.status in TERMINAL_JOB_STATUSES:
                return job.status == "CANCELLED"
            if job.status == "QUEUED":
                transition_job_state(
                    job,
                    "CANCELLED",
                    current_stage="DONE",
                    error_details={
                        "message": "Job cancelled before execution started",
                        "cancelled": True,
                    },
                )
                if job.document_id is not None:
                    doc = session.get(Document, job.document_id)
                    if doc is not None and doc.ingestion_status in (
                        "PENDING",
                        "PROCESSING",
                    ):
                        doc.ingestion_status = "FAILED"
                session.commit()
                _log_ingestion_event(
                    logging.INFO,
                    "Queued job cancelled",
                    job_id=job_uuid,
                    document_id=job.document_id or job_uuid,
                    stage="CANCELLED",
                )
                return True
            if job.status == "RUNNING":
                if is_active:
                    return True
                transition_job_state(
                    job,
                    "CANCELLED",
                    current_stage="DONE",
                    error_details={
                        "message": "Orphaned running job cancelled",
                        "cancelled": True,
                    },
                )
                if job.document_id is not None:
                    doc = session.get(Document, job.document_id)
                    if doc is not None and doc.ingestion_status in (
                        "PENDING",
                        "PROCESSING",
                    ):
                        doc.ingestion_status = "FAILED"
                session.commit()
                return True
            return False

        if _is_async_session_factory(resolved_sf):
            async def _cancel_in_session_async() -> bool:
                async with resolved_sf() as session:
                    job = (
                        await session.scalars(
                            select(ProcessingJob)
                            .where(ProcessingJob.id == job_uuid)
                            .with_for_update()
                        )
                    ).first()
                    if job is None:
                        return False
                    if job.status in TERMINAL_JOB_STATUSES:
                        return job.status == "CANCELLED"
                    if job.status == "QUEUED":
                        transition_job_state(
                            job,
                            "CANCELLED",
                            current_stage="DONE",
                            error_details={
                                "message": "Job cancelled before execution started",
                                "cancelled": True,
                            },
                        )
                        if job.document_id is not None:
                            doc = await session.get(Document, job.document_id)
                            if doc is not None and doc.ingestion_status in (
                                "PENDING",
                                "PROCESSING",
                            ):
                                doc.ingestion_status = "FAILED"
                        await session.commit()
                        return True
                    if job.status == "RUNNING":
                        if is_active:
                            return True
                        transition_job_state(
                            job,
                            "CANCELLED",
                            current_stage="DONE",
                            error_details={
                                "message": "Orphaned running job cancelled",
                                "cancelled": True,
                            },
                        )
                        if job.document_id is not None:
                            doc = await session.get(Document, job.document_id)
                            if doc is not None and doc.ingestion_status in (
                                "PENDING",
                                "PROCESSING",
                            ):
                                doc.ingestion_status = "FAILED"
                        await session.commit()
                        return True
                    return False

            return bool(_run_async_helper(_cancel_in_session_async))

        with resolved_sf() as session:
            return _cancel_in_session_sync(session)

    def recover_interrupted_jobs(self, session_factory: Any = None) -> int:
        """Re-enqueue QUEUED or interrupted RUNNING ingestion jobs on desktop startup."""
        if self._shutdown_event.is_set():
            return 0

        resolved_sf = self._resolve_session_factory(session_factory)
        Document, _, _, _, ProcessingJob = _load_orm_models()

        to_recover: list[tuple[UUID, UUID, UUID, bool]] = []

        def _collect_sync(session: Any) -> None:
            jobs = list(
                session.scalars(
                    select(ProcessingJob)
                    .where(
                        ProcessingJob.job_type == "INGESTION",
                        ProcessingJob.status.in_(("QUEUED", "RUNNING")),
                    )
                    .order_by(ProcessingJob.created_at.asc())
                ).all()
            )
            dirty = False
            for job in jobs:
                if job.document_id is None:
                    continue
                doc = session.get(Document, job.document_id)
                if doc is None:
                    transition_job_state(
                        job,
                        "FAILED",
                        current_stage="DONE",
                        error_details={
                            "error_type": "ValueError",
                            "message": f"Document {job.document_id} missing on startup recovery",
                        },
                    )
                    dirty = True
                    continue
                doc_meta = getattr(doc, "metadata_", None) or {}
                force_ocr = bool(doc_meta.get("force_ocr", False))
                to_recover.append((doc.id, job.id, job.workspace_id, force_ocr))
            if dirty:
                session.commit()

        if _is_async_session_factory(resolved_sf):
            async def _collect_async() -> None:
                async with resolved_sf() as session:
                    res = await session.scalars(
                        select(ProcessingJob)
                        .where(
                            ProcessingJob.job_type == "INGESTION",
                            ProcessingJob.status.in_(("QUEUED", "RUNNING")),
                        )
                        .order_by(ProcessingJob.created_at.asc())
                    )
                    jobs = list(res.all())
                    dirty = False
                    for job in jobs:
                        if job.document_id is None:
                            continue
                        doc = await session.get(Document, job.document_id)
                        if doc is None:
                            transition_job_state(
                                job,
                                "FAILED",
                                current_stage="DONE",
                                error_details={
                                    "error_type": "ValueError",
                                    "message": f"Document {job.document_id} missing on startup recovery",
                                },
                            )
                            dirty = True
                            continue
                        doc_meta = getattr(doc, "metadata_", None) or {}
                        force_ocr = bool(doc_meta.get("force_ocr", False))
                        to_recover.append((doc.id, job.id, job.workspace_id, force_ocr))
                    if dirty:
                        await session.commit()

            _run_async_helper(_collect_async)
        else:
            with resolved_sf() as session:
                _collect_sync(session)

        recovered = 0
        for doc_id, job_id, ws_id, force_ocr in to_recover:
            with self._lock:
                existing = self._active_futures.get(job_id)
                if existing is not None and not existing.done():
                    continue
            self.enqueue_ingestion(
                document_id=doc_id,
                job_id=job_id,
                workspace_id=ws_id,
                force_ocr=force_ocr,
                allow_reprocess=False,
                session_factory=resolved_sf,
            )
            recovered += 1

        if recovered:
            logger.info("Recovered %d interrupted ingestion job(s) on startup", recovered)
        return recovered

    def shutdown(self, wait: bool = False) -> None:
        """Signal all active jobs to stop cooperatively and shut down the worker pool."""
        self._shutdown_event.set()
        with self._lock:
            for event in self._cancel_events.values():
                event.set()
        self._executor.shutdown(wait=wait, cancel_futures=not wait)


_manager_lock = threading.Lock()
_local_job_manager: LocalJobManager | None = None


def get_local_job_manager() -> LocalJobManager:
    """Return the process-wide LocalJobManager singleton, recreating if shut down."""
    global _local_job_manager
    with _manager_lock:
        if _local_job_manager is None or _local_job_manager.is_shutdown:
            _local_job_manager = LocalJobManager()
        return _local_job_manager


def reset_local_job_manager(*, wait: bool = False) -> None:
    """Shut down and clear the global LocalJobManager singleton (for tests/shutdown)."""
    global _local_job_manager
    with _manager_lock:
        if _local_job_manager is not None:
            _local_job_manager.shutdown(wait=wait)
            _local_job_manager = None
