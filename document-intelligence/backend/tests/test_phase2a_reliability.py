"""Phase 2A unit and SQLite reliability tests (mocked Celery/broker & local extraction)."""

from __future__ import annotations

import importlib
import json
import logging
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID, uuid4

import pymupdf as fitz
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.core.config import get_settings
from app.core.database import get_sync_session_factory
from app.core.logging import JsonLogFormatter
from app.models.entities import CoverageRecord, Document, DocumentElement, Page, ProcessingJob, Workspace
from app.services.document.storage import LocalStorageBackend, build_safe_storage_key
from app.services.ocr.paddle_adapter import PaddleOCRAdapter
from app.workers import ingestion_runner as runner_mod

celery_mod = importlib.import_module("app.workers.celery_app")
from app.workers.ingestion_runner import (
    TransientIngestionError,
    finalize_failed_job,
    run_document_ingestion,
)
from app.workers.job_state import InvalidJobStateTransitionError, transition_job_state, validate_job_transition


def _build_pdf_with_pages(
    num_pages: int,
    *,
    blank_pages: set[int] | None = None,
    scanned_image_pages: set[int] | None = None,
) -> bytes:
    """Create a synthetic PDF with explicit digital, blank, or scanned-image pages."""
    doc = fitz.open()
    blank_set = blank_pages or set()
    scanned_set = scanned_image_pages or set()
    try:
        for idx in range(num_pages):
            page_num = idx + 1
            page = doc.new_page(width=595, height=842)
            if page_num in blank_set:
                continue
            if page_num in scanned_set:
                # High-coverage raster image without native text triggers OCR path
                pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 500, 750), False)
                pix.set_rect(pix.irect, (220, 220, 220))
                page.insert_image(fitz.Rect(10, 10, 580, 820), stream=pix.tobytes("png"))
                continue
            page.insert_text(
                (72, 72),
                f"Phase 2A Page {page_num} revenue metric $1,{page_num:03d}.00 verified clause.",
                fontsize=12,
            )
        return doc.tobytes()
    finally:
        doc.close()


def _seed_doc_and_job(
    session_factory,
    storage: LocalStorageBackend,
    *,
    filename: str,
    payload: bytes,
    mime_type: str = "application/pdf",
    ext: str = "pdf",
) -> tuple[UUID, UUID, UUID]:
    ws_id = uuid4()
    doc_id = uuid4()
    job_id = uuid4()
    key = build_safe_storage_key(ws_id, doc_id, ext)
    uri = storage.save_bytes(key, payload, content_type=mime_type)

    with session_factory() as session:
        session.add(Workspace(id=ws_id, name=f"Phase2A-{ws_id.hex[:6]}", status="ACTIVE"))
        session.flush()
        session.add(
            Document(
                id=doc_id,
                workspace_id=ws_id,
                filename=filename,
                mime_type=mime_type,
                file_extension=ext,
                file_size_bytes=len(payload),
                sha256_checksum=uuid4().hex + uuid4().hex,
                storage_uri=uri,
                page_count=0,
                ingestion_status="PENDING",
            )
        )
        session.flush()
        session.add(
            ProcessingJob(
                id=job_id,
                workspace_id=ws_id,
                document_id=doc_id,
                job_type="INGESTION",
                status="QUEUED",
                current_stage="UPLOADED",
            )
        )
        session.commit()
    return ws_id, doc_id, job_id


def test_1_normal_small_pdf_ingestion(isolated_env: dict[str, Path]) -> None:
    """Scenario 1: Small PDF ingests cleanly to COMPLETED / INDEXED with exact coverage."""
    storage = LocalStorageBackend(isolated_env["storage_dir"])
    sf = get_sync_session_factory()
    pdf_bytes = _build_pdf_with_pages(3)
    _, doc_id, job_id = _seed_doc_and_job(
        sf, storage, filename="small.pdf", payload=pdf_bytes
    )

    run_document_ingestion(doc_id, job_id, sf, storage, task_id="task-small-1")

    with sf() as session:
        doc = session.get(Document, doc_id)
        job = session.get(ProcessingJob, job_id)
        pages = list(session.scalars(select(Page).where(Page.document_id == doc_id)).all())
        covs = list(
            session.scalars(
                select(CoverageRecord).where(CoverageRecord.document_id == doc_id)
            ).all()
        )
        assert doc is not None and doc.ingestion_status == "INDEXED"
        assert doc.page_count == 3
        assert job is not None and job.status == "COMPLETED"
        assert job.celery_task_id == "task-small-1"
        assert job.processed_units == 3 and job.failed_units == 0
        assert job.error_details is None
        assert len(pages) == 3
        assert [c.status for c in sorted(covs, key=lambda r: r.page_number)] == [
            "INDEXED",
            "INDEXED",
            "INDEXED",
        ]


def test_2_large_multibatch_pdf_ingestion_and_path_streaming(
    isolated_env: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Scenario 2: 65-page PDF runs in 3 batches (25/25/15) via local file_path streaming."""
    monkeypatch.setenv("INGESTION_BATCH_PAGES", "25")
    get_settings.cache_clear()

    storage = LocalStorageBackend(isolated_env["storage_dir"])
    sf = get_sync_session_factory()
    pdf_bytes = _build_pdf_with_pages(65)
    _, doc_id, job_id = _seed_doc_and_job(
        sf, storage, filename="large_65p.pdf", payload=pdf_bytes
    )

    batch_calls: list[tuple[int, int, int]] = []
    orig_persist = runner_mod._persist_batch_sync

    def spy_persist(*args, **kwargs):
        batch_calls.append(
            (kwargs["batch_start"], kwargs["batch_end"], kwargs["total_pages"])
        )
        return orig_persist(*args, **kwargs)

    seen_file_paths: list[Path | None] = []
    orig_extract_pdf = runner_mod.DocumentProcessingPipeline.process_bytes

    def spy_process_bytes(self, *args, **kwargs):
        seen_file_paths.append(kwargs.get("file_path"))
        assert kwargs.get("data") is None  # streamed via local path, not read_bytes()
        return orig_extract_pdf(self, *args, **kwargs)

    monkeypatch.setattr(runner_mod, "_persist_batch_sync", spy_persist)
    monkeypatch.setattr(runner_mod.DocumentProcessingPipeline, "process_bytes", spy_process_bytes)

    run_document_ingestion(doc_id, job_id, sf, storage)

    assert batch_calls == [(1, 25, 65), (26, 50, 65), (51, 65, 65)]
    assert len(seen_file_paths) == 1 and seen_file_paths[0] is not None

    with sf() as session:
        doc = session.get(Document, doc_id)
        job = session.get(ProcessingJob, job_id)
        page_count = session.scalar(
            select(func.count()).select_from(Page).where(Page.document_id == doc_id)
        )
        cov_count = session.scalar(
            select(func.count())
            .select_from(CoverageRecord)
            .where(CoverageRecord.document_id == doc_id)
        )
        assert doc is not None and doc.ingestion_status == "INDEXED" and doc.page_count == 65
        assert job is not None and job.status == "COMPLETED"
        assert page_count == 65
        assert cov_count == 65


def test_3_duplicate_celery_task_delivery_is_idempotent(
    isolated_env: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Scenario 3: Redelivered COMPLETED task short-circuits without duplicating pages."""
    storage = LocalStorageBackend(isolated_env["storage_dir"])
    sf = get_sync_session_factory()
    _, doc_id, job_id = _seed_doc_and_job(
        sf, storage, filename="dup_delivery.pdf", payload=_build_pdf_with_pages(4)
    )

    run_document_ingestion(doc_id, job_id, sf, storage, task_id="celery-msg-1")

    extract_calls = 0

    def fail_if_called(*args, **kwargs):
        nonlocal extract_calls
        extract_calls += 1
        raise AssertionError("Duplicate COMPLETED task must not re-run extraction")

    monkeypatch.setattr(runner_mod.DocumentProcessingPipeline, "process_bytes", fail_if_called)
    run_document_ingestion(doc_id, job_id, sf, storage, task_id="celery-msg-1-redelivery")

    assert extract_calls == 0
    with sf() as session:
        job = session.get(ProcessingJob, job_id)
        page_count = session.scalar(
            select(func.count()).select_from(Page).where(Page.document_id == doc_id)
        )
        assert job is not None and job.status == "COMPLETED"
        assert page_count == 4


def test_4_retry_with_exponential_backoff_after_temporary_failure(
    isolated_env: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Scenario 4: Transient failures trigger bounded exponential backoff and recover cleanly."""
    assert celery_mod.compute_retry_countdown(0, base_seconds=5, max_seconds=120, jitter=False) == 5
    assert celery_mod.compute_retry_countdown(1, base_seconds=5, max_seconds=120, jitter=False) == 10
    assert celery_mod.compute_retry_countdown(2, base_seconds=5, max_seconds=120, jitter=False) == 20
    assert celery_mod.compute_retry_countdown(10, base_seconds=5, max_seconds=120, jitter=False) == 120

    monkeypatch.setenv("CELERY_TASK_MAX_RETRIES", "2")
    monkeypatch.setenv("CELERY_RETRY_BACKOFF_BASE_SECONDS", "5")
    get_settings.cache_clear()

    storage = LocalStorageBackend(isolated_env["storage_dir"])
    sf = get_sync_session_factory()
    _, doc_id, job_id = _seed_doc_and_job(
        sf, storage, filename="transient.pdf", payload=_build_pdf_with_pages(3)
    )

    attempts = {"count": 0}
    orig_process = runner_mod.DocumentProcessingPipeline.process_bytes

    def flaky_process(self, *args, **kwargs):
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise ConnectionError("Temporary connection reset during extraction")
        return orig_process(self, *args, **kwargs)

    monkeypatch.setattr(runner_mod.DocumentProcessingPipeline, "process_bytes", flaky_process)

    retry_invocations: list[dict] = []

    def fake_retry(*, exc=None, countdown=None, max_retries=None):
        retry_invocations.append({"exc": exc, "countdown": countdown, "max_retries": max_retries})
        raise RuntimeError("SCHEDULED_RETRY")

    with (
        patch.object(celery_mod, "_resolve_sync_session_factory", return_value=sf),
        patch.object(celery_mod, "get_storage_backend", return_value=storage),
        patch.object(celery_mod.ingest_document_task, "retry", fake_retry),
    ):
        with pytest.raises(RuntimeError, match="SCHEDULED_RETRY"):
            celery_mod.ingest_document_task.run(str(doc_id), str(job_id))

        assert len(retry_invocations) == 1
        assert isinstance(retry_invocations[0]["exc"], TransientIngestionError)
        assert retry_invocations[0]["countdown"] >= 5

        with sf() as session:
            mid_job = session.get(ProcessingJob, job_id)
            assert mid_job is not None and mid_job.status == "RUNNING"
            assert mid_job.current_stage == "PARSING"
            assert mid_job.error_details is not None
            assert mid_job.error_details["retryable"] is True
            assert mid_job.error_details["retry_stage"] == "RETRY_WAIT"

        # Second attempt succeeds
        celery_mod.ingest_document_task.run(str(doc_id), str(job_id))

    with sf() as session:
        final_job = session.get(ProcessingJob, job_id)
        final_doc = session.get(Document, doc_id)
        assert final_job is not None and final_job.status == "COMPLETED"
        assert final_job.error_details is None
        assert final_doc is not None and final_doc.ingestion_status == "INDEXED"

    # Also verify retry exhaustion helper transitions cleanly to FAILED
    _, doc_id2, job_id2 = _seed_doc_and_job(
        sf, storage, filename="exhausted.pdf", payload=_build_pdf_with_pages(2)
    )
    finalize_failed_job(
        doc_id2,
        job_id2,
        sf,
        error=TransientIngestionError("Persistent broker outage"),
        retry_count=3,
        task_id="t-exhaust",
    )
    with sf() as session:
        ex_job = session.get(ProcessingJob, job_id2)
        ex_doc = session.get(Document, doc_id2)
        assert ex_job is not None and ex_job.status == "FAILED"
        assert ex_job.error_details["retry_count"] == 3
        assert ex_job.error_details["retryable"] is False
        assert ex_doc is not None and ex_doc.ingestion_status == "FAILED"


def test_5_permanent_extraction_failure_does_not_retry(
    isolated_env: dict[str, Path],
) -> None:
    """Scenario 5: Corrupt PDF fails permanently in a single attempt without Celery retry."""
    storage = LocalStorageBackend(isolated_env["storage_dir"])
    sf = get_sync_session_factory()
    _, doc_id, job_id = _seed_doc_and_job(
        sf, storage, filename="broken.pdf", payload=b"%PDF-1.4\n%%%CORRUPT%%%"
    )

    retry_called = False

    def spy_retry(*args, **kwargs):
        nonlocal retry_called
        retry_called = True
        raise AssertionError("Permanent extraction failure must not schedule retry")

    with (
        patch.object(celery_mod, "_resolve_sync_session_factory", return_value=sf),
        patch.object(celery_mod, "get_storage_backend", return_value=storage),
        patch.object(celery_mod.ingest_document_task, "retry", spy_retry),
    ):
        celery_mod.ingest_document_task.run(str(doc_id), str(job_id))

    assert retry_called is False
    with sf() as session:
        job = session.get(ProcessingJob, job_id)
        doc = session.get(Document, doc_id)
        assert job is not None and job.status == "FAILED"
        assert job.error_details is not None
        assert job.error_details["retryable"] is False
        assert doc is not None and doc.ingestion_status == "FAILED"


def test_6_and_12_worker_interruption_resume_and_no_duplicate_pages(
    isolated_env: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
    client: TestClient,
) -> None:
    """Scenarios 6 & 12: Crash after batch 1 persists pages 1..25, coverage stays partial, resume finishes 26..65 with zero duplicates."""
    monkeypatch.setenv("INGESTION_BATCH_PAGES", "25")
    get_settings.cache_clear()

    storage = LocalStorageBackend(isolated_env["storage_dir"])
    sf = get_sync_session_factory()
    ws_id, doc_id, job_id = _seed_doc_and_job(
        sf, storage, filename="resume_65p.pdf", payload=_build_pdf_with_pages(65)
    )

    orig_persist = runner_mod._persist_batch_sync
    batch_counter = {"n": 0}

    def crash_on_batch_2(*args, **kwargs):
        batch_counter["n"] += 1
        if batch_counter["n"] == 2:
            raise TimeoutError("Simulated worker SIGKILL / timeout mid-batch 2")
        return orig_persist(*args, **kwargs)

    monkeypatch.setattr(runner_mod, "_persist_batch_sync", crash_on_batch_2)

    with pytest.raises(TransientIngestionError):
        run_document_ingestion(doc_id, job_id, sf, storage, raise_on_transient=True)

    # Batch 1 (pages 1..25) must survive rollback, and coverage endpoint must NOT say 100%
    with sf() as session:
        job_mid = session.get(ProcessingJob, job_id)
        doc_mid = session.get(Document, doc_id)
        committed_pages = session.scalar(
            select(func.count()).select_from(Page).where(Page.document_id == doc_id)
        )
        assert job_mid is not None and job_mid.status == "RUNNING"
        assert job_mid.current_stage == "PARSING"
        assert job_mid.error_details is not None
        assert job_mid.error_details["retry_stage"] == "RETRY_WAIT"
        assert job_mid.processed_units == 25 and job_mid.total_units == 65
        assert doc_mid is not None and doc_mid.page_count == 65
        assert committed_pages == 25

    cov_mid_resp = client.get(f"/api/v1/workspaces/{ws_id}/coverage")
    assert cov_mid_resp.status_code == 200
    cov_mid = cov_mid_resp.json()
    assert cov_mid["total_pages"] == 65
    assert cov_mid["indexed_pages"] == 25
    assert cov_mid["coverage_percentage"] < 100.0

    # Resume execution without deleting pages 1..25 and spy on skip_pages
    monkeypatch.setattr(runner_mod, "_persist_batch_sync", orig_persist)
    observed_skip_sets: list[set[int] | None] = []
    orig_process = runner_mod.DocumentProcessingPipeline.process_bytes

    def spy_resume(self, *args, **kwargs):
        observed_skip_sets.append(kwargs.get("skip_pages"))
        return orig_process(self, *args, **kwargs)

    monkeypatch.setattr(runner_mod.DocumentProcessingPipeline, "process_bytes", spy_resume)
    run_document_ingestion(doc_id, job_id, sf, storage, retry_count=1)

    assert len(observed_skip_sets) == 1
    assert observed_skip_sets[0] == set(range(1, 26))

    with sf() as session:
        job_done = session.get(ProcessingJob, job_id)
        doc_done = session.get(Document, doc_id)
        all_pages = list(session.scalars(select(Page).where(Page.document_id == doc_id)).all())
        all_cov = list(
            session.scalars(select(CoverageRecord).where(CoverageRecord.document_id == doc_id)).all()
        )
        assert job_done is not None and job_done.status == "COMPLETED"
        assert doc_done is not None and doc_done.ingestion_status == "INDEXED"
        assert len(all_pages) == 65
        assert len(all_cov) == 65
        assert len({p.page_number for p in all_pages}) == 65
        assert len({c.page_number for c in all_cov}) == 65


def test_7_and_8_partial_page_failure_and_exact_coverage_outcomes(
    isolated_env: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Scenarios 7 & 8: Document with INDEXED, OCR_APPLIED, SKIPPED, and FAILED pages resolves to PARTIAL_SUCCESS with exact counters."""
    storage = LocalStorageBackend(isolated_env["storage_dir"])
    sf = get_sync_session_factory()
    # Page 1: digital (INDEXED), Page 2: scanned failing OCR (FAILED), Page 3: blank (SKIPPED), Page 4: scanned succeeding OCR (OCR_APPLIED)
    pdf_bytes = _build_pdf_with_pages(4, blank_pages={3}, scanned_image_pages={2, 4})
    _, doc_id, job_id = _seed_doc_and_job(
        sf, storage, filename="mixed_outcomes.pdf", payload=pdf_bytes
    )

    from app.schemas.extraction_dto import ExtractedCoverageItemDTO, ExtractedElementDTO, ExtractedPageDTO

    def mixed_ocr(self, *, image_bytes, document_id, page_number, rendered_image_uri=None, width=None, height=None):
        if page_number == 2:
            return (
                ExtractedPageDTO(
                    page_number=2,
                    sheet_name=None,
                    extraction_method="PADDLEOCR",
                    raw_text="",
                    width=width,
                    height=height,
                    rendered_image_uri=rendered_image_uri,
                    ocr_confidence=None,
                    elements=[],
                    metadata={"error": "Synthetic OCR engine timeout"},
                ),
                ExtractedCoverageItemDTO(
                    page_number=2,
                    sheet_name=None,
                    status="FAILED",
                    char_count=0,
                    element_count=0,
                    error_reason="Synthetic OCR engine timeout",
                ),
            )
        el = ExtractedElementDTO(
            element_id=str(uuid4()),
            document_id=str(document_id),
            page_number=page_number,
            element_index=0,
            element_type="paragraph",
            content_text="Scanned OCR extracted text",
            bbox=None,
            spreadsheet_ref=None,
            confidence=0.92,
            metadata={},
        )
        return (
            ExtractedPageDTO(
                page_number=page_number,
                sheet_name=None,
                extraction_method="PADDLEOCR",
                raw_text="Scanned OCR extracted text",
                width=width,
                height=height,
                rendered_image_uri=rendered_image_uri,
                ocr_confidence=0.92,
                elements=[el],
                metadata={},
            ),
            ExtractedCoverageItemDTO(
                page_number=page_number,
                sheet_name=None,
                status="OCR_APPLIED",
                char_count=len("Scanned OCR extracted text"),
                element_count=1,
                error_reason=None,
            ),
        )

    monkeypatch.setattr(PaddleOCRAdapter, "ocr_image_bytes", mixed_ocr)
    run_document_ingestion(doc_id, job_id, sf, storage)

    with sf() as session:
        doc = session.get(Document, doc_id)
        job = session.get(ProcessingJob, job_id)
        covs = {
            c.page_number: c.status
            for c in session.scalars(
                select(CoverageRecord).where(CoverageRecord.document_id == doc_id)
            ).all()
        }
        assert covs == {
            1: "INDEXED",
            2: "FAILED",
            3: "SKIPPED",
            4: "OCR_APPLIED",
        }
        assert doc is not None and doc.ingestion_status == "PARTIAL_SUCCESS"
        assert job is not None and job.status == "PARTIAL_SUCCESS"
        assert job.total_units == 4
        assert job.processed_units == 3
        assert job.failed_units == 1
        assert job.error_details is not None
        assert job.error_details["failed_pages"] == [2]
        assert job.error_details["remaining_pages"] == 0


def test_9_invalid_job_state_transitions_rejected() -> None:
    """Scenario 9: Job state machine prevents illegal transitions and allows valid resume paths."""
    with pytest.raises(InvalidJobStateTransitionError):
        validate_job_transition("COMPLETED", "RUNNING")
    with pytest.raises(InvalidJobStateTransitionError):
        validate_job_transition("CANCELLED", "COMPLETED")
    with pytest.raises(InvalidJobStateTransitionError):
        validate_job_transition("QUEUED", "COMPLETED")

    job = SimpleNamespace(
        status="QUEUED",
        current_stage="UPLOADED",
        progress_percent=0.0,
        total_units=0,
        processed_units=0,
        failed_units=0,
        started_at=None,
        completed_at=None,
        error_details=None,
    )
    transition_job_state(job, "RUNNING", current_stage="PARSING", progress_percent=10.0)
    assert job.status == "RUNNING" and job.started_at is not None and job.completed_at is None

    transition_job_state(
        job,
        "PARTIAL_SUCCESS",
        current_stage="DONE",
        total_units=10,
        processed_units=8,
        failed_units=2,
        error_details={"failed_pages": [9, 10]},
    )
    assert job.status == "PARTIAL_SUCCESS" and job.completed_at is not None

    # Valid resume from PARTIAL_SUCCESS -> RUNNING -> COMPLETED clears completed_at during run, then sets it cleanly
    transition_job_state(job, "RUNNING", current_stage="PARSING")
    assert job.status == "RUNNING" and job.completed_at is None
    transition_job_state(
        job,
        "COMPLETED",
        current_stage="DONE",
        progress_percent=100.0,
        processed_units=10,
        failed_units=0,
        clear_error_details=True,
    )
    assert job.status == "COMPLETED" and job.completed_at is not None and job.error_details is None


def test_10_redis_dispatch_failure_returns_503_and_marks_failed(
    client: TestClient,
    isolated_env: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Scenario 10: Celery/Redis broker failure during upload sets job & doc to FAILED and returns 503."""
    monkeypatch.setenv("EXECUTION_MODE", "celery")
    get_settings.cache_clear()

    def broken_delay(*args, **kwargs):
        raise ConnectionError("Redis broker unreachable on localhost:6379")

    monkeypatch.setattr(celery_mod.ingest_document_task, "delay", broken_delay)

    ws_resp = client.post("/api/v1/workspaces", json={"name": "BrokerOutageWS"})
    assert ws_resp.status_code == 201
    ws_id = ws_resp.json()["id"]

    up_resp = client.post(
        "/api/v1/documents/upload",
        data={"workspace_id": ws_id},
        files=[("files", ("doc.pdf", _build_pdf_with_pages(2), "application/pdf"))],
    )
    assert up_resp.status_code == 503

    sf = get_sync_session_factory()
    with sf() as session:
        jobs = list(
            session.scalars(select(ProcessingJob).where(ProcessingJob.workspace_id == UUID(ws_id))).all()
        )
        docs = list(
            session.scalars(select(Document).where(Document.workspace_id == UUID(ws_id))).all()
        )
        assert len(jobs) == 1 and jobs[0].status == "FAILED"
        assert jobs[0].error_details is not None
        assert jobs[0].error_details["error_type"] == "ConnectionError"
        assert len(docs) == 1 and docs[0].ingestion_status == "FAILED"


def test_11_reprocessing_completed_document_safe_in_skip_and_force_modes(
    isolated_env: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Scenario 11: New job on already-INDEXED doc skips re-extraction when allow_reprocess=False and cleanly replaces when allow_reprocess=True."""
    storage = LocalStorageBackend(isolated_env["storage_dir"])
    sf = get_sync_session_factory()
    ws_id, doc_id, job1_id = _seed_doc_and_job(
        sf, storage, filename="reprocess.pdf", payload=_build_pdf_with_pages(3)
    )
    run_document_ingestion(doc_id, job1_id, sf, storage)

    job2_id = uuid4()
    job3_id = uuid4()
    with sf() as session:
        session.add(
            ProcessingJob(
                id=job2_id,
                workspace_id=ws_id,
                document_id=doc_id,
                job_type="INGESTION",
                status="QUEUED",
                current_stage="UPLOADED",
            )
        )
        session.add(
            ProcessingJob(
                id=job3_id,
                workspace_id=ws_id,
                document_id=doc_id,
                job_type="INGESTION",
                status="QUEUED",
                current_stage="UPLOADED",
            )
        )
        session.commit()

    # Mode A: allow_reprocess=False should skip calling extract pipeline
    with patch.object(
        runner_mod.DocumentProcessingPipeline,
        "process_bytes",
        side_effect=AssertionError("Should skip re-extracting already INDEXED document"),
    ):
        run_document_ingestion(doc_id, job2_id, sf, storage, allow_reprocess=False)

    # Mode B: allow_reprocess=True cleans up old rows and re-ingests without constraint error
    run_document_ingestion(doc_id, job3_id, sf, storage, allow_reprocess=True)

    with sf() as session:
        j2 = session.get(ProcessingJob, job2_id)
        j3 = session.get(ProcessingJob, job3_id)
        page_count = session.scalar(
            select(func.count()).select_from(Page).where(Page.document_id == doc_id)
        )
        cov_count = session.scalar(
            select(func.count())
            .select_from(CoverageRecord)
            .where(CoverageRecord.document_id == doc_id)
        )
        assert j2 is not None and j2.status == "COMPLETED"
        assert j3 is not None and j3.status == "COMPLETED"
        assert page_count == 3
        assert cov_count == 3


def test_structured_logging_emits_safe_observability_fields(
    isolated_env: dict[str, Path],
) -> None:
    """Observability check: Structured logs carry job_id, document_id, stage, page_range, duration_ms without leaking text or secrets."""
    stream = BytesIO()
    handler = logging.StreamHandler()
    records_json: list[dict] = []

    class CaptureHandler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records_json.append(json.loads(JsonLogFormatter().format(record)))

    runner_logger = logging.getLogger(runner_mod.__name__)
    cap = CaptureHandler()
    orig_level = runner_logger.level
    orig_disabled = runner_logger.disabled
    runner_logger.disabled = False
    runner_logger.setLevel(logging.INFO)
    runner_logger.addHandler(cap)
    try:
        storage = LocalStorageBackend(isolated_env["storage_dir"])
        sf = get_sync_session_factory()
        secret_text = "TOP_SECRET_CLAUSE_DO_NOT_LOG_12345"
        doc = fitz.open()
        page = doc.new_page()
        page.insert_text((72, 72), secret_text, fontsize=12)
        payload = doc.tobytes()
        doc.close()

        _, doc_id, job_id = _seed_doc_and_job(
            sf, storage, filename="log_check.pdf", payload=payload
        )
        run_document_ingestion(doc_id, job_id, sf, storage, task_id="obs-task-99")
    finally:
        runner_logger.removeHandler(cap)
        runner_logger.setLevel(orig_level)
        runner_logger.disabled = orig_disabled
        stream.close()
        handler.close()

    assert len(records_json) >= 3
    serialized = json.dumps(records_json)
    assert "TOP_SECRET_CLAUSE_DO_NOT_LOG_12345" not in serialized
    assert any(
        r.get("job_id") == str(job_id)
        and r.get("document_id") == str(doc_id)
        and r.get("task_id") == "obs-task-99"
        and r.get("stage") == "BATCH_COMMIT"
        and r.get("page_range") == "1-1"
        and "duration_ms" in r
        for r in records_json
    )
