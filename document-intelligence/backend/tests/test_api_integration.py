"""End-to-end API integration tests for upload, background ingestion, asset serving, coverage, and errors."""

from __future__ import annotations

import json
from pathlib import Path
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
import httpx
import pytest
from sqlalchemy import select

from app.core.config import get_settings
from app.core.database import get_sync_session_factory
from app.models.entities import Document


def test_full_upload_ingestion_asset_serving_and_coverage_completed(
    client: TestClient,
    isolated_env: dict[str, Path],
    sample_pdf_bytes: bytes,
    sample_xlsx_bytes: bytes,
) -> None:
    """Upload PDF + XLSX -> 202 PENDING -> COMPLETED job -> page image, content, and coverage."""
    ws_resp = client.post(
        "/api/v1/workspaces",
        json={"name": "Integration Workspace", "config": {"ocr_mode": "auto"}},
    )
    assert ws_resp.status_code == 201
    ws_id = ws_resp.json()["id"]

    # 1. Upload digital multi-page PDF and multi-sheet XLSX
    up_resp = client.post(
        "/api/v1/documents/upload",
        data={"workspace_id": ws_id},
        files=[
            ("files", ("financials.pdf", sample_pdf_bytes, "application/pdf")),
            (
                "files",
                (
                    "ledger.xlsx",
                    sample_xlsx_bytes,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                ),
            ),
        ],
    )
    assert up_resp.status_code == 202
    up_body = up_resp.json()
    assert up_body["workspace_id"] == ws_id
    assert len(up_body["documents"]) == 2
    for item in up_body["documents"]:
        assert item["ingestion_status"] == "PENDING"

    pdf_item, xlsx_item = up_body["documents"]

    # 2. Poll jobs -> COMPLETED
    for item in (pdf_item, xlsx_item):
        job_resp = client.get(f"/api/v1/jobs/{item['job_id']}")
        assert job_resp.status_code == 200
        job = job_resp.json()
        assert job["status"] == "COMPLETED"
        assert job["current_stage"] == "DONE"
        assert job["progress_percent"] == 100.0
        assert job["total_units"] == 2
        assert job["processed_units"] == 2
        assert job["failed_units"] == 0

    # 3. Inspect PDF document detail: API-only rendered_image_url, no local path leak
    pdf_detail_resp = client.get(f"/api/v1/documents/{pdf_item['document_id']}")
    assert pdf_detail_resp.status_code == 200
    pdf_detail = pdf_detail_resp.json()
    assert pdf_detail["ingestion_status"] == "INDEXED"
    assert pdf_detail["page_count"] == 2
    assert len(pdf_detail["pages"]) == 2

    serialized_detail = json.dumps(pdf_detail)
    assert "local://" not in serialized_detail
    assert str(isolated_env["storage_dir"]) not in serialized_detail

    for page_num, page in enumerate(pdf_detail["pages"], start=1):
        assert page["page_number"] == page_num
        assert page["extraction_method"] == "PYMUPDF"
        assert page["element_count"] > 0
        assert (
            page["rendered_image_url"]
            == f"/api/v1/documents/{pdf_item['document_id']}/pages/{page_num}/image"
        )

    # 4. Inspect XLSX document detail
    xlsx_detail_resp = client.get(f"/api/v1/documents/{xlsx_item['document_id']}")
    assert xlsx_detail_resp.status_code == 200
    xlsx_detail = xlsx_detail_resp.json()
    assert xlsx_detail["ingestion_status"] == "INDEXED"
    assert [p["sheet_name"] for p in xlsx_detail["pages"]] == ["Revenue", "Metadata"]
    assert all(p["extraction_method"] == "OPENPYXL" for p in xlsx_detail["pages"])
    assert all(p["rendered_image_url"] is None for p in xlsx_detail["pages"])

    # 5. Fetch rendered PNG page image
    img_resp = client.get(f"/api/v1/documents/{pdf_item['document_id']}/pages/1/image")
    assert img_resp.status_code == 200
    assert img_resp.headers["content-type"].startswith("image/png")
    assert img_resp.content.startswith(b"\x89PNG\r\n\x1a\n")

    # 6. Fetch exact original bytes for both documents
    pdf_content_resp = client.get(f"/api/v1/documents/{pdf_item['document_id']}/content")
    assert pdf_content_resp.status_code == 200
    assert pdf_content_resp.headers["content-type"].startswith("application/pdf")
    assert pdf_content_resp.headers.get("x-content-type-options") == "nosniff"
    assert pdf_content_resp.content == sample_pdf_bytes

    xlsx_content_resp = client.get(f"/api/v1/documents/{xlsx_item['document_id']}/content")
    assert xlsx_content_resp.status_code == 200
    assert xlsx_content_resp.content == sample_xlsx_bytes

    # 7. Workspace coverage manifest
    cov_resp = client.get(f"/api/v1/workspaces/{ws_id}/coverage")
    assert cov_resp.status_code == 200
    cov = cov_resp.json()
    assert cov["workspace_id"] == ws_id
    assert cov["total_documents"] == 2
    assert cov["total_pages"] == 4
    assert cov["indexed_pages"] == 4
    assert cov["ocr_applied_pages"] == 0
    assert cov["skipped_pages"] == 0
    assert cov["failed_pages"] == 0
    assert cov["coverage_percentage"] == 100.0
    assert all(d["failed_or_skipped_items"] == [] for d in cov["documents"])


def test_partial_success_and_failed_ingestion_coverage_accounting(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    mixed_pdf_bytes: bytes,
    corrupt_pdf_bytes: bytes,
    sample_png_bytes: bytes,
) -> None:
    """Verify PARTIAL_SUCCESS (mixed digital+scanned PDF) and FAILED (corrupt PDF & PNG w/o OCR)."""
    monkeypatch.setattr("app.services.ocr.paddle_adapter.is_paddleocr_available", lambda: False)

    ws_id = client.post("/api/v1/workspaces", json={"name": "Partial & Fail WS"}).json()["id"]

    # 1. Mixed PDF -> PARTIAL_SUCCESS (page 1 INDEXED, page 2 FAILED)
    up_mixed = client.post(
        "/api/v1/documents/upload",
        data={"workspace_id": ws_id},
        files=[("files", ("mixed.pdf", mixed_pdf_bytes, "application/pdf"))],
    )
    assert up_mixed.status_code == 202
    mixed_item = up_mixed.json()["documents"][0]

    mixed_job = client.get(f"/api/v1/jobs/{mixed_item['job_id']}").json()
    assert mixed_job["status"] == "PARTIAL_SUCCESS"
    assert mixed_job["total_units"] == 2
    assert mixed_job["processed_units"] == 1
    assert mixed_job["failed_units"] == 1

    mixed_doc = client.get(f"/api/v1/documents/{mixed_item['document_id']}").json()
    assert mixed_doc["ingestion_status"] == "PARTIAL_SUCCESS"

    # 2. PNG without PaddleOCR -> FAILED job & FAILED coverage record
    up_png = client.post(
        "/api/v1/documents/upload",
        data={"workspace_id": ws_id},
        files=[("files", ("scan.png", sample_png_bytes, "image/png"))],
    )
    assert up_png.status_code == 202
    png_item = up_png.json()["documents"][0]

    png_job = client.get(f"/api/v1/jobs/{png_item['job_id']}").json()
    assert png_job["status"] == "FAILED"
    assert png_job["total_units"] == 1
    assert png_job["processed_units"] == 0
    assert png_job["failed_units"] == 1

    # 3. Corrupt PDF -> FAILED job without crashing API
    up_corrupt = client.post(
        "/api/v1/documents/upload",
        data={"workspace_id": ws_id},
        files=[("files", ("corrupt.pdf", corrupt_pdf_bytes, "application/pdf"))],
    )
    assert up_corrupt.status_code == 202
    corrupt_item = up_corrupt.json()["documents"][0]

    corrupt_job = client.get(f"/api/v1/jobs/{corrupt_item['job_id']}").json()
    assert corrupt_job["status"] == "FAILED"
    assert corrupt_job["current_stage"] == "DONE"
    assert corrupt_job["error_details"] is not None

    corrupt_doc = client.get(f"/api/v1/documents/{corrupt_item['document_id']}").json()
    assert corrupt_doc["ingestion_status"] == "FAILED"

    # 4. Workspace coverage reflects exact counts and failed_or_skipped_items
    cov = client.get(f"/api/v1/workspaces/{ws_id}/coverage").json()
    assert cov["total_documents"] == 3
    assert cov["total_pages"] == 3  # 2 from mixed.pdf + 1 from scan.png + 0 from corrupt.pdf
    assert cov["indexed_pages"] == 1
    assert cov["failed_pages"] == 2
    assert cov["coverage_percentage"] == pytest.approx(33.33, abs=0.01)

    cov_by_name = {d["filename"]: d for d in cov["documents"]}
    assert cov_by_name["mixed.pdf"]["total_pages"] == 2
    assert cov_by_name["mixed.pdf"]["covered_pages"] == 1
    assert cov_by_name["mixed.pdf"]["failed_pages"] == 1
    assert len(cov_by_name["mixed.pdf"]["failed_or_skipped_items"]) == 1
    assert cov_by_name["mixed.pdf"]["failed_or_skipped_items"][0]["page_number"] == 2
    assert cov_by_name["mixed.pdf"]["failed_or_skipped_items"][0]["status"] == "FAILED"
    assert "PaddleOCR" in (
        cov_by_name["mixed.pdf"]["failed_or_skipped_items"][0]["error_reason"] or ""
    )

    assert cov_by_name["scan.png"]["failed_pages"] == 1
    assert cov_by_name["scan.png"]["failed_or_skipped_items"][0]["status"] == "FAILED"


def test_deduplication_and_error_paths(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    sample_pdf_bytes: bytes,
) -> None:
    """Verify 409 conflict, allow_duplicate=true 202, 413 oversized, 400 spoofed, and 404 paths."""
    ws_id = client.post("/api/v1/workspaces", json={"name": "Errors & Dedup WS"}).json()["id"]

    # Initial upload -> 202
    first = client.post(
        "/api/v1/documents/upload",
        data={"workspace_id": ws_id},
        files=[("files", ("original.pdf", sample_pdf_bytes, "application/pdf"))],
    )
    assert first.status_code == 202

    # Duplicate upload with default allow_duplicate=false -> 409 CONFLICT
    dup_conflict = client.post(
        "/api/v1/documents/upload",
        data={"workspace_id": ws_id},
        files=[("files", ("duplicate.pdf", sample_pdf_bytes, "application/pdf"))],
    )
    assert dup_conflict.status_code == 409
    assert dup_conflict.json()["error"]["code"] == "CONFLICT"

    # Duplicate upload with allow_duplicate=true -> 202 and persisted with is_duplicate=True
    dup_allowed = client.post(
        "/api/v1/documents/upload",
        data={"workspace_id": ws_id, "allow_duplicate": "true"},
        files=[("files", ("duplicate.pdf", sample_pdf_bytes, "application/pdf"))],
    )
    assert dup_allowed.status_code == 202
    dup_doc_id = dup_allowed.json()["documents"][0]["document_id"]
    dup_job_id = dup_allowed.json()["documents"][0]["job_id"]
    assert client.get(f"/api/v1/jobs/{dup_job_id}").json()["status"] == "COMPLETED"

    with get_sync_session_factory()() as session:
        docs = list(
            session.scalars(
                select(Document).where(Document.workspace_id == UUID(ws_id))
            ).all()
        )
        assert len(docs) == 2
        dup_row = session.get(Document, UUID(dup_doc_id))
        assert dup_row is not None and dup_row.is_duplicate is True

    # 413 PAYLOAD_TOO_LARGE
    monkeypatch.setenv("MAX_UPLOAD_FILE_MB", "1")
    get_settings.cache_clear()
    too_big = b"%PDF-1.7\n" + (b"A" * (1024 * 1024 + 128))
    r413 = client.post(
        "/api/v1/documents/upload",
        data={"workspace_id": ws_id},
        files=[("files", ("huge.pdf", too_big, "application/pdf"))],
    )
    assert r413.status_code == 413
    assert r413.json()["error"]["code"] == "PAYLOAD_TOO_LARGE"

    monkeypatch.setenv("MAX_UPLOAD_FILE_MB", "10")
    monkeypatch.setenv("MAX_UPLOAD_BATCH_MB", "1")
    get_settings.cache_clear()

    # Combined files are bounded even when each file is below the per-file limit.
    batch_too_big = client.post(
        "/api/v1/documents/upload",
        data={"workspace_id": ws_id, "allow_duplicate": "true"},
        files=[
            ("files", ("first.txt", b"a" * 600_000, "text/plain")),
            ("files", ("second.txt", b"b" * 500_000, "text/plain")),
        ],
    )
    assert batch_too_big.status_code == 413
    assert batch_too_big.json()["error"]["code"] == "PAYLOAD_TOO_LARGE"

    monkeypatch.setenv("MAX_UPLOAD_BATCH_MB", "200")
    get_settings.cache_clear()

    # 400 BAD_REQUEST on spoofed executable and mismatched extension
    r400_exe = client.post(
        "/api/v1/documents/upload",
        data={"workspace_id": ws_id},
        files=[("files", ("spoofed.pdf", b"MZ\x90\x00\x03\x00\x00\x00", "application/pdf"))],
    )
    assert r400_exe.status_code == 400
    assert r400_exe.json()["error"]["code"] == "BAD_REQUEST"

    r400_ext = client.post(
        "/api/v1/documents/upload",
        data={"workspace_id": ws_id},
        files=[
            (
                "files",
                (
                    "actually_pdf.docx",
                    sample_pdf_bytes,
                    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                ),
            )
        ],
    )
    assert r400_ext.status_code == 400

    # 404 NOT_FOUND for missing workspace, document, page image, content, and job
    missing_id = str(uuid4())
    assert (
        client.post(
            "/api/v1/documents/upload",
            data={"workspace_id": missing_id},
            files=[("files", ("ok.txt", b"hello", "text/plain"))],
        ).status_code
        == 404
    )
    assert client.get(f"/api/v1/workspaces/{missing_id}/coverage").status_code == 404
    assert client.get(f"/api/v1/documents/{missing_id}").status_code == 404
    assert client.get(f"/api/v1/documents/{missing_id}/content").status_code == 404
    assert client.get(f"/api/v1/documents/{missing_id}/pages/1/image").status_code == 404
    assert client.get(f"/api/v1/jobs/{missing_id}").status_code == 404

    # 404 for nonexistent page on an existing document
    assert client.get(f"/api/v1/documents/{dup_doc_id}/pages/99/image").status_code == 404


async def test_async_client_end_to_end_upload_and_poll(
    async_client: httpx.AsyncClient,
    sample_csv_bytes: bytes,
) -> None:
    """Verify httpx.AsyncClient end-to-end flow for workspace, CSV upload, job, and coverage."""
    ws_resp = await async_client.post(
        "/api/v1/workspaces",
        json={"name": "Async Client WS"},
    )
    assert ws_resp.status_code == 201
    ws_id = ws_resp.json()["id"]

    up_resp = await async_client.post(
        "/api/v1/documents/upload",
        data={"workspace_id": ws_id},
        files=[("files", ("metrics.csv", sample_csv_bytes, "text/csv"))],
    )
    assert up_resp.status_code == 202
    item = up_resp.json()["documents"][0]

    job_resp = await async_client.get(f"/api/v1/jobs/{item['job_id']}")
    assert job_resp.status_code == 200
    assert job_resp.json()["status"] == "COMPLETED"

    cov_resp = await async_client.get(f"/api/v1/workspaces/{ws_id}/coverage")
    assert cov_resp.status_code == 200
    cov = cov_resp.json()
    assert cov["total_documents"] == 1
    assert cov["indexed_pages"] == 1
    assert cov["coverage_percentage"] == 100.0


def test_upload_cleans_up_storage_on_db_commit_failure(
    client: TestClient,
    isolated_env: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify saved raw files are deleted if DB commit raises IntegrityError."""
    from sqlalchemy.exc import IntegrityError as SAIntegrityError
    from sqlalchemy.ext.asyncio import AsyncSession

    ws_id = client.post("/api/v1/workspaces", json={"name": "Rollback Cleanup WS"}).json()["id"]
    storage_dir = isolated_env["storage_dir"]
    before_files = [p for p in storage_dir.rglob("*") if p.is_file()]

    original_commit = AsyncSession.commit
    fail_next = {"armed": True}

    async def failing_commit(self: AsyncSession) -> None:
        if fail_next["armed"]:
            fail_next["armed"] = False
            raise SAIntegrityError("simulated commit failure", None, Exception("dup"))
        await original_commit(self)

    monkeypatch.setattr(AsyncSession, "commit", failing_commit)

    resp = client.post(
        "/api/v1/documents/upload",
        data={"workspace_id": ws_id},
        files=[("files", ("rollback_test.txt", b"rollback cleanup test content", "text/plain"))],
    )
    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "CONFLICT"

    after_files = [p for p in storage_dir.rglob("*") if p.is_file()]
    assert after_files == before_files


def test_celery_dispatch_failure_marks_job_and_document_failed(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify Celery dispatch error transitions job and document to FAILED instead of stranding QUEUED."""
    from app.api.v1 import documents as docs_mod
    from app.models.entities import ProcessingJob

    ws_id = client.post("/api/v1/workspaces", json={"name": "Celery Fail WS"}).json()["id"]
    monkeypatch.setenv("EXECUTION_MODE", "celery")
    get_settings.cache_clear()

    def broken_enqueue(**_kwargs: object) -> str | None:
        raise RuntimeError("Redis broker offline")

    monkeypatch.setattr(docs_mod, "_enqueue_celery_ingestion", broken_enqueue)

    resp = client.post(
        "/api/v1/documents/upload",
        data={"workspace_id": ws_id},
        files=[("files", ("celery_fail.txt", b"celery failure test", "text/plain"))],
    )
    assert resp.status_code == 503
    assert resp.json()["error"]["code"] == "DEPENDENCY_UNAVAILABLE"

    monkeypatch.setenv("EXECUTION_MODE", "inprocess")
    get_settings.cache_clear()

    with get_sync_session_factory()() as session:
        jobs = session.query(ProcessingJob).filter(ProcessingJob.workspace_id == UUID(ws_id)).all()
        docs = session.query(Document).filter(Document.workspace_id == UUID(ws_id)).all()
        assert len(jobs) == 1 and jobs[0].status == "FAILED"
        assert len(docs) == 1 and docs[0].ingestion_status == "FAILED"
