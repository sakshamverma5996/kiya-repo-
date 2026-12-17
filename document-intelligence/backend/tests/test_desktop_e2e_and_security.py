"""Desktop security boundary, local E2E workflow, restart persistence, and LocalJobManager tests."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import io
import json
import logging
import os
from pathlib import Path
import re
import sys
import threading
import time
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
import httpx
import pytest
from sqlalchemy import select, text

from app.ai_providers.grok_provider import GrokProvider
from app.core.config import get_settings
from app.core.database import (
    get_sync_session_factory,
    reset_db_engines,
)
from app.core.logging import JsonLogFormatter
from app.main import create_app
from app.models.entities import (
    AIRemoteFile,
    Conflict,
    Conversation,
    CoverageRecord,
    Document,
    Page,
    ProcessingJob,
    Workspace,
)
from app.services.document.storage import LocalStorageBackend, build_safe_storage_key
from app.workers.local_job_manager import (
    LocalJobManager,
    get_local_job_manager,
    reset_local_job_manager,
)
from tests.conftest import (
    build_mixed_digital_and_scanned_pdf_bytes,
    build_sample_csv_bytes,
    build_sample_docx_bytes,
    build_sample_multipage_txt_bytes,
    build_sample_pdf_bytes,
    build_sample_png_bytes,
    build_sample_xlsx_bytes,
)


DESKTOP_TEST_TOKEN = "desktop-ipc-token-test-0123456789abcdef"
MOCK_XAI_SECRET = "xai-e2e-mock-secret-9876"


def _build_scanned_only_pdf_bytes() -> bytes:
    """Create a 1-page image-only PDF (no native text) to trigger OCR / Vision fallback."""
    import pymupdf as fitz
    from tests.conftest import build_sample_png_bytes

    doc = fitz.open()
    try:
        page = doc.new_page(width=612, height=792)
        scan_png = build_sample_png_bytes(width=600, height=780)
        page.insert_image(fitz.Rect(10, 10, 602, 782), stream=scan_png)
        return doc.tobytes()
    finally:
        doc.close()


def _build_conflict_doc_pdf_bytes(title: str, body: str) -> bytes:
    """Create a crisp 1-page PDF with deterministic text for multi-doc comparison."""
    import pymupdf as fitz

    doc = fitz.open()
    try:
        page = doc.new_page(width=612, height=792)
        page.insert_text((50, 60), title, fontsize=16, fontname="helv")
        page.insert_text((50, 100), body, fontsize=11, fontname="helv")
        return doc.tobytes()
    finally:
        doc.close()


def _poll_job_completed(
    client: TestClient,
    job_id: str,
    headers: dict[str, str],
    *,
    timeout_s: float = 20.0,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    last_body: dict[str, Any] = {}
    while time.monotonic() < deadline:
        resp = client.get(f"/api/v1/jobs/{job_id}", headers=headers)
        assert resp.status_code == 200
        last_body = resp.json()
        if last_body["status"] in ("COMPLETED", "PARTIAL_SUCCESS", "FAILED", "CANCELLED"):
            return last_body
        time.sleep(0.05)
    raise AssertionError(f"Job {job_id} did not finish within {timeout_s}s; last={last_body}")


def _install_fake_keyring(monkeypatch: pytest.MonkeyPatch) -> dict[tuple[str, str], str]:
    vault: dict[tuple[str, str], str] = {}

    class _FakeWinVault:
        pass

    fake_keyring = SimpleNamespace(
        get_keyring=lambda: _FakeWinVault(),
        get_password=lambda svc, usr: vault.get((svc, usr)),
        set_password=lambda svc, usr, pwd: vault.__setitem__((svc, usr), pwd),
        delete_password=lambda svc, usr: vault.pop((svc, usr), None),
    )
    monkeypatch.setitem(sys.modules, "keyring", fake_keyring)
    return vault


def _setup_desktop_env(
    isolated_env: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
    *,
    token: str = DESKTOP_TEST_TOKEN,
) -> dict[str, Path]:
    monkeypatch.setenv("EXECUTION_MODE", "local")
    monkeypatch.setenv("DESKTOP_MODE", "true")
    monkeypatch.setenv("DESKTOP_IPC_TOKEN", token)
    monkeypatch.setenv("XAI_API_KEY", MOCK_XAI_SECRET)
    get_settings.cache_clear()
    _install_fake_keyring(monkeypatch)
    return isolated_env


class _MockXAIState:
    """Stateful mock transport for xAI /v1/models, /v1/files, and /v1/responses."""

    def __init__(self) -> None:
        self.uploaded_files: dict[str, str] = {}
        self.deleted_files: list[str] = []
        self.fail_delete_for: set[str] = set()
        self.response_requests: list[dict[str, Any]] = []
        self._file_seq = 0
        self.doc_quotes: dict[str, dict[str, Any]] = {}

    def register_doc(
        self, slot: str, doc_id: str, filename: str, quote: str, page_number: int = 1
    ) -> None:
        self.doc_quotes[slot] = {
            "document_id": doc_id,
            "filename": filename,
            "page_number": page_number,
            "quote": quote,
        }

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "GET" and path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "grok-4.7"}]})

        if request.method == "POST" and path == "/v1/files":
            self._file_seq += 1
            fid = f"xai_file_{self._file_seq}"
            raw_body = request.read()
            # Assert xAI multipart order invariant even during E2E flows
            idx_exp = raw_body.find(b'name="expires_after"')
            idx_file = raw_body.find(b'name="file"')
            assert idx_exp != -1 and idx_file != -1 and idx_exp < idx_file
            self.uploaded_files[fid] = "ACTIVE"
            return httpx.Response(
                200,
                json={
                    "id": fid,
                    "filename": f"upload_{self._file_seq}.pdf",
                    "bytes": 1024,
                    "purpose": "assistants",
                    "expires_at": "2026-12-31T00:00:00Z",
                },
            )

        if request.method == "DELETE" and path.startswith("/v1/files/"):
            fid = path.rsplit("/", 1)[-1]
            if fid in self.fail_delete_for:
                return httpx.Response(503, json={"error": {"message": "Upstream offline"}})
            self.uploaded_files.pop(fid, None)
            self.deleted_files.append(fid)
            return httpx.Response(200, json={"id": fid, "deleted": True})

        if request.method == "POST" and path == "/v1/responses":
            body = json.loads(request.read().decode("utf-8"))
            self.response_requests.append(body)
            fmt = (body.get("text") or {}).get("format") or {}
            schema_name = fmt.get("name", "")
            usage = {
                "input_tokens": 600,
                "input_tokens_details": {"cached_tokens": 150},
                "output_tokens": 120,
                "output_tokens_details": {"reasoning_tokens": 20},
                "total_tokens": 720,
            }

            if schema_name == "vision_ocr_page":
                return httpx.Response(
                    200,
                    json={
                        "id": "resp_vision_1",
                        "model": "grok-4.7",
                        "output_text": json.dumps(
                            {
                                "text": "Vision OCR Scanned Addendum: Facility lease expires 2027-06-30.",
                                "confidence": 0.92,
                            }
                        ),
                        "usage": usage,
                    },
                )

            primary = self.doc_quotes.get("primary") or {}
            secondary = self.doc_quotes.get("secondary") or {}

            if schema_name in ("document_summary", "document_summary_response"):
                payload = {
                    "executive_summary": "Acme Corp generated $12.5M in Q1 2026 revenue.",
                    "section_summaries": [
                        {
                            "title": "Financial Highlights",
                            "summary": "Revenue reached $12.5M in Q1 2026.",
                            "document_id": primary.get("document_id"),
                            "page_start": 1,
                            "page_end": 1,
                        }
                    ],
                    "key_findings": [
                        {
                            "finding": "Acme Corp generated $12.5M in Q1 2026 revenue.",
                            "citations": [
                                {
                                    "document_id": primary["document_id"],
                                    "filename": primary["filename"],
                                    "page_number": primary["page_number"],
                                    "sheet_name": None,
                                    "cell_ref": None,
                                    "quoted_text": primary["quote"],
                                }
                            ],
                        }
                    ],
                    "important_dates": [],
                    "important_figures": [
                        {
                            "label": "Q1 2026 Revenue",
                            "value": "$12.5M",
                            "unit": "USD",
                            "context": "North America revenue",
                            "citations": [
                                {
                                    "document_id": primary["document_id"],
                                    "filename": primary["filename"],
                                    "page_number": primary["page_number"],
                                    "sheet_name": None,
                                    "cell_ref": None,
                                    "quoted_text": primary["quote"],
                                }
                            ],
                        }
                    ],
                    "entities": [],
                    "action_items": [],
                    "conclusions": [],
                    "insufficient_evidence": False,
                }
                return httpx.Response(
                    200,
                    json={
                        "id": "resp_sum_1",
                        "model": "grok-4.7",
                        "output_text": json.dumps(payload),
                        "usage": usage,
                    },
                )

            if schema_name == "qa_answer_response":
                turn_count = sum(
                    1
                    for m in body.get("input", [])
                    if isinstance(m, dict) and m.get("role") == "user"
                )
                payload = {
                    "answer_text": (
                        f"Turn {turn_count}: Acme Corp generated $12.5M in Q1 2026 revenue."
                    ),
                    "insufficient_evidence": False,
                    "claims": [
                        {
                            "claim_text": "Acme Corp generated $12.5M in Q1 2026 revenue.",
                            "citations": [
                                {
                                    "document_id": primary["document_id"],
                                    "filename": primary["filename"],
                                    "page_number": primary["page_number"],
                                    "sheet_name": None,
                                    "cell_ref": None,
                                    "quoted_text": primary["quote"],
                                }
                            ],
                        }
                    ],
                    "citations": [
                        {
                            "document_id": primary["document_id"],
                            "filename": primary["filename"],
                            "page_number": primary["page_number"],
                            "sheet_name": None,
                            "cell_ref": None,
                            "quoted_text": primary["quote"],
                        }
                    ],
                }
                return httpx.Response(
                    200,
                    json={
                        "id": f"resp_qa_{turn_count}",
                        "model": "grok-4.7",
                        "output_text": json.dumps(payload),
                        "usage": usage,
                    },
                )

            if schema_name in ("document_comparison", "document_comparison_response"):
                payload = {
                    "common_themes": [
                        {
                            "theme": "Q1 2026 Revenue",
                            "summary": "Both reports discuss Q1 2026 revenue figures.",
                            "citations": [
                                {
                                    "document_id": primary["document_id"],
                                    "filename": primary["filename"],
                                    "page_number": primary["page_number"],
                                    "sheet_name": None,
                                    "cell_ref": None,
                                    "quoted_text": primary["quote"],
                                }
                            ],
                        }
                    ],
                    "comparisons": [
                        {
                            "dimension": "Q1 2026 Revenue",
                            "summary": "Primary reports $12.5M while Secondary reports $10.8M.",
                            "per_document": [
                                {
                                    "document_id": primary["document_id"],
                                    "filename": primary["filename"],
                                    "position": "$12.5M",
                                    "citations": [
                                        {
                                            "document_id": primary["document_id"],
                                            "filename": primary["filename"],
                                            "page_number": primary["page_number"],
                                            "sheet_name": None,
                                            "cell_ref": None,
                                            "quoted_text": primary["quote"],
                                        }
                                    ],
                                },
                                {
                                    "document_id": secondary["document_id"],
                                    "filename": secondary["filename"],
                                    "position": "$10.8M",
                                    "citations": [
                                        {
                                            "document_id": secondary["document_id"],
                                            "filename": secondary["filename"],
                                            "page_number": secondary["page_number"],
                                            "sheet_name": None,
                                            "cell_ref": None,
                                            "quoted_text": secondary["quote"],
                                        }
                                    ],
                                },
                            ],
                        }
                    ],
                    "important_dates": [],
                    "numerical_comparisons": [],
                    "contradictions": [
                        {
                            "conflict_type": "NUMERIC_MISMATCH",
                            "severity": "HIGH",
                            "topic": "Q1 2026 Revenue",
                            "description": "Primary report states $12.5M while draft addendum states $10.8M.",
                            "source_a": {
                                "document_id": primary["document_id"],
                                "filename": primary["filename"],
                                "page_number": primary["page_number"],
                                "sheet_name": None,
                                "cell_ref": None,
                                "claim_summary": "$12.5M",
                                "quoted_text": primary["quote"],
                            },
                            "source_b": {
                                "document_id": secondary["document_id"],
                                "filename": secondary["filename"],
                                "page_number": secondary["page_number"],
                                "sheet_name": None,
                                "cell_ref": None,
                                "claim_summary": "$10.8M",
                                "quoted_text": secondary["quote"],
                            },
                        }
                    ],
                    "insufficient_evidence": False,
                }
                return httpx.Response(
                    200,
                    json={
                        "id": "resp_cmp_1",
                        "model": "grok-4.7",
                        "output_text": json.dumps(payload),
                        "usage": usage,
                    },
                )

            return httpx.Response(200, json={"id": "resp_generic", "output_text": "{}"})

        return httpx.Response(404, json={"error": {"message": f"Unhandled mock path {path}"}})


# ---------------------------------------------------------------------------
# 1. Desktop Security Boundary Tests
# ---------------------------------------------------------------------------


def test_desktop_security_boundary_token_traversal_and_log_redaction(
    isolated_env: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify X-Desktop-Token enforcement, asset ?token= scope, upload safety, and log redaction."""
    paths = _setup_desktop_env(isolated_env, monkeypatch)
    mock_xai = _MockXAIState()
    monkeypatch.setattr(
        GrokProvider,
        "_build_client",
        lambda self: httpx.AsyncClient(
            base_url=self.settings.base_url,
            transport=httpx.MockTransport(mock_xai.handle),
        ),
    )

    log_stream = io.StringIO()
    log_handler = logging.StreamHandler(log_stream)
    log_handler.setFormatter(JsonLogFormatter())
    root_logger = logging.getLogger()
    root_logger.addHandler(log_handler)

    try:
        app = create_app()
        auth_headers = {"X-Desktop-Token": DESKTOP_TEST_TOKEN}
        bad_headers = {"X-Desktop-Token": "wrong-token"}

        with TestClient(app) as client:
            # 1. /api/v1/health is accessible without IPC token
            health = client.get("/api/v1/health")
            assert health.status_code == 200
            assert health.json()["status"] == "ok"

            # 2. Protected routes reject missing, invalid, or query-param tokens
            for route in ("/api/v1/workspaces", "/api/v1/documents", "/api/v1/settings"):
                assert client.get(route).status_code == 401
                assert client.get(route, headers=bad_headers).status_code == 401
                assert client.get(f"{route}?token={DESKTOP_TEST_TOKEN}").status_code == 401

            assert (
                client.post("/api/v1/workspaces", json={"name": "NoAuth"}).status_code == 401
            )

            # 3. Create workspace & upload a real PDF + test executable & traversal rejections
            ws_resp = client.post(
                "/api/v1/workspaces",
                headers=auth_headers,
                json={"name": "Security WS"},
            )
            assert ws_resp.status_code == 201
            ws_id = ws_resp.json()["id"]

            # Reject Windows PE/MZ executable disguised as .exe and disguised as .pdf
            exe_bytes = b"MZ\x90\x00\x03\x00\x00\x00\x04\x00\x00\x00\xff\xff"
            resp_exe = client.post(
                "/api/v1/documents/upload",
                headers=auth_headers,
                data={"workspace_id": ws_id},
                files=[("files", ("payload.exe", exe_bytes, "application/octet-stream"))],
            )
            assert resp_exe.status_code == 400

            resp_disguised = client.post(
                "/api/v1/documents/upload",
                headers=auth_headers,
                data={"workspace_id": ws_id},
                files=[("files", ("fake.pdf", exe_bytes, "application/pdf"))],
            )
            assert resp_disguised.status_code == 400

            # Path traversal upload filename must NOT escape storage_dir
            sensitive_text = "CONFIDENTIAL_DOC_BODY_SHOULD_NEVER_APPEAR_IN_LOGS_9911"
            resp_trav = client.post(
                "/api/v1/documents/upload",
                headers=auth_headers,
                data={"workspace_id": ws_id},
                files=[
                    (
                        "files",
                        ("../../outside_escape.txt", sensitive_text.encode("utf-8"), "text/plain"),
                    )
                ],
            )
            assert resp_trav.status_code == 202
            trav_doc = resp_trav.json()["documents"][0]
            _poll_job_completed(client, trav_doc["job_id"], auth_headers)
            assert not (paths["storage_dir"].parent / "outside_escape.txt").exists()

            # Direct LocalStorageBackend path traversal rejection
            local_storage = LocalStorageBackend(base_dir=paths["storage_dir"])
            for bad_key in ("../escape.txt", "..\\escape.txt", "/abs/path.txt", "C:\\win.txt"):
                with pytest.raises(ValueError):
                    local_storage.save_bytes(bad_key, b"data")

            # 4. Upload PDF to verify ?token= ONLY on GET /content and GET /pages/{n}/image
            pdf_bytes = build_sample_pdf_bytes()
            up_pdf = client.post(
                "/api/v1/documents/upload",
                headers=auth_headers,
                data={"workspace_id": ws_id},
                files=[("files", ("secure.pdf", pdf_bytes, "application/pdf"))],
            )
            assert up_pdf.status_code == 202
            pdf_item = up_pdf.json()["documents"][0]
            pdf_id = pdf_item["document_id"]
            job_done = _poll_job_completed(client, pdf_item["job_id"], auth_headers)
            assert job_done["status"] == "COMPLETED"

            # Without token -> 401
            assert client.get(f"/api/v1/documents/{pdf_id}/content").status_code == 401
            assert client.get(f"/api/v1/documents/{pdf_id}/pages/1/image").status_code == 401
            # Wrong ?token= -> 401
            assert (
                client.get(f"/api/v1/documents/{pdf_id}/content?token=wrong").status_code == 401
            )
            # Valid ?token= on GET /content and GET /pages/1/image -> 200
            content_resp = client.get(
                f"/api/v1/documents/{pdf_id}/content?token={DESKTOP_TEST_TOKEN}"
            )
            assert content_resp.status_code == 200
            assert content_resp.content == pdf_bytes

            img_resp = client.get(
                f"/api/v1/documents/{pdf_id}/pages/1/image?token={DESKTOP_TEST_TOKEN}"
            )
            assert img_resp.status_code == 200
            assert img_resp.content.startswith(b"\x89PNG")

            # ?token= rejected on non-asset document routes
            assert (
                client.get(
                    f"/api/v1/documents/{pdf_id}?token={DESKTOP_TEST_TOKEN}"
                ).status_code
                == 401
            )
            assert (
                client.get(
                    f"/api/v1/documents/{pdf_id}/pages/1?token={DESKTOP_TEST_TOKEN}"
                ).status_code
                == 401
            )

            # 5. Exercise settings + Q&A and confirm logs NEVER leak API key or document content
            raw_api_secret = "xai-log-redaction-secret-5544"
            assert (
                client.put(
                    "/api/v1/settings",
                    headers=auth_headers,
                    json={"api_key": raw_api_secret},
                ).status_code
                == 200
            )
            assert (
                client.post(
                    "/api/v1/settings/test-grok",
                    headers=auth_headers,
                    json={"api_key": raw_api_secret},
                ).status_code
                == 200
            )

        log_output = log_stream.getvalue()
        for line in log_output.splitlines():
            if not line.strip():
                continue
            parsed = json.loads(line)
            assert "message" in parsed
            assert raw_api_secret not in line
            assert MOCK_XAI_SECRET not in line
            assert sensitive_text not in line
    finally:
        root_logger.removeHandler(log_handler)
        reset_local_job_manager(wait=True)


# ---------------------------------------------------------------------------
# 2. Complete Desktop E2E Flow + Restart Persistence + Remote Cleanup/Deletion
# ---------------------------------------------------------------------------


def test_complete_desktop_e2e_flow_persistence_and_deletion(
    isolated_env: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Full Desktop E2E: multi-format ingest + Vision OCR -> search -> consent -> summary -> Q&A -> compare -> restart -> delete."""
    paths = _setup_desktop_env(isolated_env, monkeypatch)
    mock_xai = _MockXAIState()
    monkeypatch.setattr(
        GrokProvider,
        "_build_client",
        lambda self: httpx.AsyncClient(
            base_url=self.settings.base_url,
            transport=httpx.MockTransport(mock_xai.handle),
        ),
    )

    # Wire Vision OCR hook onto LocalJobManager.enqueue_ingestion so scanned PDFs use Grok Vision
    orig_enqueue = LocalJobManager.enqueue_ingestion

    def _enqueue_with_vision(
        self: LocalJobManager,
        document_id: Any,
        job_id: Any,
        workspace_id: Any,
        **kwargs: Any,
    ) -> str:
        if kwargs.get("vision_ocr_fn") is None:

            def _grok_vision_sync(img_bytes: bytes, page_num: int) -> tuple[str, float]:
                provider = GrokProvider()
                txt, conf, _usage = asyncio.run(
                    provider.extract_text_from_image(img_bytes, page_number=page_num)
                )
                return txt, conf

            kwargs["vision_ocr_fn"] = _grok_vision_sync
        return orig_enqueue(self, document_id, job_id, workspace_id, **kwargs)

    monkeypatch.setattr(LocalJobManager, "enqueue_ingestion", _enqueue_with_vision)

    headers = {"X-Desktop-Token": DESKTOP_TEST_TOKEN}
    app = create_app()

    try:
        with TestClient(app) as client:
            # 1. Workspace create
            ws_resp = client.post(
                "/api/v1/workspaces",
                headers=headers,
                json={"name": "Desktop E2E Workspace", "description": "Full flow test"},
            )
            assert ws_resp.status_code == 201
            ws_id = ws_resp.json()["id"]

            # 2. Multi-format upload: digital PDF, scanned PDF, DOCX, XLSX, CSV, TXT
            digital_pdf = build_sample_pdf_bytes()
            scanned_pdf = _build_scanned_only_pdf_bytes()
            docx_bytes = build_sample_docx_bytes()
            xlsx_bytes = build_sample_xlsx_bytes()
            csv_bytes = build_sample_csv_bytes()
            txt_bytes = build_sample_multipage_txt_bytes()
            conflict_pdf = _build_conflict_doc_pdf_bytes(
                "Q1 2026 Draft Addendum",
                "Acme Corp generated $10.8M in Q1 2026 revenue across North America.",
            )

            up_resp = client.post(
                "/api/v1/documents/upload",
                headers=headers,
                data={"workspace_id": ws_id},
                files=[
                    ("files", ("annual_q1.pdf", digital_pdf, "application/pdf")),
                    ("files", ("scanned_lease.pdf", scanned_pdf, "application/pdf")),
                    (
                        "files",
                        (
                            "sla.docx",
                            docx_bytes,
                            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                        ),
                    ),
                    (
                        "files",
                        (
                            "ledger.xlsx",
                            xlsx_bytes,
                            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        ),
                    ),
                    ("files", ("budget.csv", csv_bytes, "text/csv")),
                    ("files", ("notes.txt", txt_bytes, "text/plain")),
                    ("files", ("addendum_q1.pdf", conflict_pdf, "application/pdf")),
                ],
            )
            assert up_resp.status_code == 202
            uploaded = {item["filename"]: item for item in up_resp.json()["documents"]}
            assert len(uploaded) == 7

            for fname, item in uploaded.items():
                done = _poll_job_completed(client, item["job_id"], headers)
                assert done["status"] == "COMPLETED", f"{fname} failed: {done}"

            pdf_id = uploaded["annual_q1.pdf"]["document_id"]
            scanned_id = uploaded["scanned_lease.pdf"]["document_id"]
            conflict_doc_id = uploaded["addendum_q1.pdf"]["document_id"]
            xlsx_id = uploaded["ledger.xlsx"]["document_id"]

            # Verify scanned PDF used Vision fallback OCR and produced OCR_APPLIED coverage
            scanned_page = client.get(
                f"/api/v1/documents/{scanned_id}/pages/1", headers=headers
            )
            assert scanned_page.status_code == 200
            assert "Vision OCR Scanned Addendum" in scanned_page.json()["raw_text"]

            cov_resp = client.get(f"/api/v1/workspaces/{ws_id}/coverage", headers=headers)
            assert cov_resp.status_code == 200
            assert cov_resp.json()["ocr_applied_pages"] >= 1

            # 3. Library search & filtering
            lib_all = client.get(
                f"/api/v1/documents?workspace_id={ws_id}", headers=headers
            )
            assert lib_all.status_code == 200
            assert lib_all.json()["total"] == 7

            lib_pdf = client.get(
                f"/api/v1/documents?workspace_id={ws_id}&file_extension=pdf&status=INDEXED&search=annual",
                headers=headers,
            )
            assert lib_pdf.status_code == 200
            assert lib_pdf.json()["total"] == 1
            assert lib_pdf.json()["items"][0]["id"] == pdf_id

            # 4. Page detail & In-doc FTS5 search
            p1_detail = client.get(f"/api/v1/documents/{pdf_id}/pages/1", headers=headers)
            assert p1_detail.status_code == 200
            assert "$12.5M" in p1_detail.json()["raw_text"]
            assert len(p1_detail.json()["elements"]) > 0

            xlsx_page = client.get(f"/api/v1/documents/{xlsx_id}/pages/1", headers=headers)
            assert xlsx_page.status_code == 200
            assert xlsx_page.json()["sheet_name"] == "Revenue"

            fts_search = client.get(
                f"/api/v1/documents/{pdf_id}/search?q=fulfillment", headers=headers
            )
            assert fts_search.status_code == 200
            matches = fts_search.json()["matches"]
            assert len(matches) == 1
            assert matches[0]["page_number"] == 2

            with get_sync_session_factory()() as s:
                fts_table = s.execute(
                    text("SELECT name FROM sqlite_master WHERE type='table' AND name='pages_fts'")
                ).scalar_one_or_none()
                assert fts_table == "pages_fts"
                fts_count = s.execute(
                    text("SELECT count(*) FROM pages_fts WHERE document_id = :doc_id"),
                    {"doc_id": pdf_id},
                ).scalar_one()
                assert int(fts_count) == 2

            # Register verbatim quotes for mock Grok responses
            mock_xai.register_doc(
                "primary",
                pdf_id,
                "annual_q1.pdf",
                "Acme Corp generated $12.5M in Q1 2026 revenue across North America.",
                page_number=1,
            )
            mock_xai.register_doc(
                "secondary",
                conflict_doc_id,
                "addendum_q1.pdf",
                "Acme Corp generated $10.8M in Q1 2026 revenue across North America.",
                page_number=1,
            )

            # 5. Consent enforcement: 422 when transmission_consent=False, 200 when True
            assert (
                client.post(
                    "/api/v1/summaries/generate",
                    headers=headers,
                    json={
                        "workspace_id": ws_id,
                        "document_ids": [pdf_id],
                        "detail_level": "standard",
                        "transmission_consent": False,
                    },
                ).status_code
                == 422
            )
            assert (
                client.post(
                    "/api/v1/questions/ask",
                    headers=headers,
                    json={
                        "workspace_id": ws_id,
                        "document_ids": [pdf_id],
                        "question": "What was Q1 revenue?",
                        "transmission_consent": False,
                    },
                ).status_code
                == 422
            )
            assert (
                client.post(
                    f"/api/v1/workspaces/{ws_id}/compare",
                    headers=headers,
                    json={
                        "document_ids": [pdf_id, conflict_doc_id],
                        "transmission_consent": False,
                    },
                ).status_code
                == 422
            )

            # 6. Summary generation + reload
            sum_resp = client.post(
                "/api/v1/summaries/generate",
                headers=headers,
                json={
                    "workspace_id": ws_id,
                    "document_ids": [pdf_id],
                    "detail_level": "standard",
                    "transmission_consent": True,
                },
            )
            assert sum_resp.status_code == 200
            sum_body = sum_resp.json()
            summary_id = str(sum_body["summary_id"])
            assert "12.5M" in sum_body["executive_summary"]
            assert sum_body["verification_status"] == "VERIFIED"
            assert any(c["verification_status"] == "VERIFIED" for c in sum_body["citations"])

            sum_list = client.get(f"/api/v1/summaries?workspace_id={ws_id}", headers=headers)
            assert sum_list.status_code == 200
            assert sum_list.json()["total"] >= 1

            sum_get = client.get(f"/api/v1/summaries/{summary_id}", headers=headers)
            assert sum_get.status_code == 200
            assert str(sum_get.json()["summary_id"]) == summary_id

            # 7. Single-doc Q&A + multi-turn conversation history reload
            qa1 = client.post(
                "/api/v1/questions/ask",
                headers=headers,
                json={
                    "workspace_id": ws_id,
                    "document_ids": [pdf_id],
                    "question": "What was Q1 2026 revenue?",
                    "transmission_consent": True,
                },
            )
            assert qa1.status_code == 200
            qa1_body = qa1.json()
            conv_id = str(qa1_body["conversation_id"])
            assert qa1_body["citations"][0]["verification_status"] == "VERIFIED"

            qa2 = client.post(
                "/api/v1/questions/ask",
                headers=headers,
                json={
                    "workspace_id": ws_id,
                    "document_ids": [pdf_id],
                    "question": "And which region was that in?",
                    "conversation_id": conv_id,
                    "transmission_consent": True,
                },
            )
            assert qa2.status_code == 200
            assert str(qa2.json()["conversation_id"]) == conv_id
            # Verify prompt_cache_key was set to conversation_id
            assert mock_xai.response_requests[-1].get("prompt_cache_key") == conv_id

            conv_detail = client.get(f"/api/v1/conversations/{conv_id}", headers=headers)
            assert conv_detail.status_code == 200
            msgs = conv_detail.json()["messages"]
            assert len(msgs) == 4
            assert [m["role"] for m in msgs] == ["user", "assistant", "user", "assistant"]

            # 8. Multi-doc compare & contradiction detection preserving BOTH sources
            cmp_resp = client.post(
                "/api/v1/workspaces/{}/compare".format(ws_id),
                headers=headers,
                json={
                    "document_ids": [pdf_id, conflict_doc_id],
                    "focus_topic": "Q1 2026 Revenue",
                    "transmission_consent": True,
                },
            )
            assert cmp_resp.status_code == 200
            cmp_body = cmp_resp.json()
            assert len(cmp_body["contradictions"]) == 1
            assert cmp_body["contradictions"][0]["source_a"]["document_id"] == pdf_id
            assert cmp_body["contradictions"][0]["source_b"]["document_id"] == conflict_doc_id

            conflicts_resp = client.get(f"/api/v1/conflicts/{ws_id}", headers=headers)
            assert conflicts_resp.status_code == 200
            conflicts_body = conflicts_resp.json()
            assert conflicts_body["total"] == 1
            c0 = conflicts_body["conflicts"][0]
            assert c0["evidence_a"]["document_id"] == pdf_id
            assert c0["evidence_b"]["document_id"] == conflict_doc_id
            assert "$12.5M" in c0["evidence_a"]["exact_source_text"]
            assert "$10.8M" in c0["evidence_b"]["exact_source_text"]

            # Seed active AIRemoteFile rows to test remote cleanup & deletion paths
            with get_sync_session_factory()() as s:
                s.add_all(
                    [
                        AIRemoteFile(
                            id=uuid4(),
                            workspace_id=UUID(ws_id),
                            document_id=UUID(pdf_id),
                            provider="grok",
                            remote_file_id="xai_file_pdf_1",
                            upload_strategy="FILES_API",
                            status="ACTIVE",
                            byte_size=1024,
                        ),
                        AIRemoteFile(
                            id=uuid4(),
                            workspace_id=UUID(ws_id),
                            document_id=UUID(conflict_doc_id),
                            provider="grok",
                            remote_file_id="xai_file_conflict_1",
                            upload_strategy="FILES_API",
                            status="ACTIVE",
                            byte_size=1024,
                        ),
                    ]
                )
                s.commit()

        # 9. Simulate Desktop App Restart on the same SQLite DB file
        asyncio.run(reset_db_engines())
        reset_local_job_manager(wait=True)
        get_settings.cache_clear()
        restarted_app = create_app()

        with TestClient(restarted_app) as restarted_client:
            ws_list = restarted_client.get("/api/v1/workspaces", headers=headers)
            assert ws_list.status_code == 200
            assert any(w["id"] == ws_id for w in ws_list.json()["workspaces"])

            docs_after = restarted_client.get(
                f"/api/v1/documents?workspace_id={ws_id}", headers=headers
            )
            assert docs_after.status_code == 200
            assert docs_after.json()["total"] == 7

            sum_after = restarted_client.get(
                f"/api/v1/summaries/{summary_id}", headers=headers
            )
            assert sum_after.status_code == 200

            conv_after = restarted_client.get(
                f"/api/v1/conversations/{conv_id}", headers=headers
            )
            assert conv_after.status_code == 200
            assert len(conv_after.json()["messages"]) == 4

            conflicts_after = restarted_client.get(
                f"/api/v1/conflicts/{ws_id}", headers=headers
            )
            assert conflicts_after.status_code == 200
            assert conflicts_after.json()["total"] == 1

            # 10. Remote file cleanup + Document deletion + Offline graceful failure
            # 10a. Cleanup remote files for conflict_doc_id while keeping local document intact
            cleanup_resp = restarted_client.post(
                f"/api/v1/documents/{conflict_doc_id}/remote-files/cleanup",
                headers=headers,
            )
            assert cleanup_resp.status_code == 200
            assert len(cleanup_resp.json()["remote_files_deleted"]) >= 1
            assert (
                restarted_client.get(
                    f"/api/v1/documents/{conflict_doc_id}", headers=headers
                ).status_code
                == 200
            )

            # 10b. Delete pdf_id with delete_remote_files=true -> deletes DB rows, local files, and xAI file
            pdf_dir = paths["storage_dir"] / "workspaces" / ws_id / "documents" / pdf_id
            assert pdf_dir.is_dir()

            del_ok = restarted_client.delete(
                f"/api/v1/documents/{pdf_id}?delete_remote_files=true",
                headers=headers,
            )
            assert del_ok.status_code == 200
            del_body = del_ok.json()
            assert del_body["local_deleted"] is True
            assert len(del_body["remote_files_deleted"]) >= 1
            assert del_body["remote_files_failed"] == []
            assert not pdf_dir.exists()
            assert (
                restarted_client.get(f"/api/v1/documents/{pdf_id}", headers=headers).status_code
                == 404
            )

            # 10c. Offline remote delete failure still deletes local document and reports remote_files_failed
            with get_sync_session_factory()() as s:
                s.add(
                    AIRemoteFile(
                        id=uuid4(),
                        workspace_id=UUID(ws_id),
                        document_id=UUID(conflict_doc_id),
                        provider="grok",
                        remote_file_id="xai_offline_fail_99",
                        upload_strategy="FILES_API",
                        status="ACTIVE",
                        byte_size=512,
                    )
                )
                s.commit()

            mock_xai.fail_delete_for.add("xai_offline_fail_99")
            del_offline = restarted_client.delete(
                f"/api/v1/documents/{conflict_doc_id}?delete_remote_files=true",
                headers=headers,
            )
            assert del_offline.status_code == 200
            offline_body = del_offline.json()
            assert offline_body["local_deleted"] is True
            assert len(offline_body["remote_files_failed"]) == 1
            assert offline_body["remote_files_failed"][0]["remote_file_id"] == "xai_offline_fail_99"
            assert (
                restarted_client.get(
                    f"/api/v1/documents/{conflict_doc_id}", headers=headers
                ).status_code
                == 404
            )
    finally:
        reset_local_job_manager(wait=True)


# ---------------------------------------------------------------------------
# 3. LocalJobManager Cancellation & Interrupted Startup Recovery Tests
# ---------------------------------------------------------------------------


def test_local_job_manager_cancellation_and_startup_recovery(
    isolated_env: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify POST /api/v1/jobs/{id}/cancel and recover_interrupted_jobs on startup."""
    paths = _setup_desktop_env(isolated_env, monkeypatch)
    headers = {"X-Desktop-Token": DESKTOP_TEST_TOKEN}
    storage = LocalStorageBackend(base_dir=paths["storage_dir"])
    sf = get_sync_session_factory()

    ws_id = uuid4()
    queued_doc_id = uuid4()
    queued_job_id = uuid4()
    interrupted_doc_id = uuid4()
    interrupted_job_id = uuid4()

    pdf_bytes = build_sample_pdf_bytes()
    q_key = build_safe_storage_key(ws_id, queued_doc_id, "pdf")
    q_uri = storage.save_bytes(q_key, pdf_bytes, content_type="application/pdf")
    r_key = build_safe_storage_key(ws_id, interrupted_doc_id, "pdf")
    r_uri = storage.save_bytes(r_key, pdf_bytes, content_type="application/pdf")

    with sf() as s:
        ws = Workspace(id=ws_id, name="Recovery WS", status="ACTIVE")
        s.add(ws)
        s.flush()

        # 1. A QUEUED job (not yet started) to test cancelling via API
        s.add(
            Document(
                id=queued_doc_id,
                workspace_id=ws_id,
                filename="queued.pdf",
                mime_type="application/pdf",
                file_extension="pdf",
                file_size_bytes=len(pdf_bytes),
                sha256_checksum="a" * 64,
                storage_uri=q_uri,
                page_count=2,
                ingestion_status="PENDING",
            )
        )
        s.add(
            ProcessingJob(
                id=queued_job_id,
                workspace_id=ws_id,
                document_id=queued_doc_id,
                job_type="INGESTION",
                status="QUEUED",
                current_stage="UPLOADED",
            )
        )

        # 2. An interrupted RUNNING job with page 1 already committed -> should resume page 2 cleanly!
        s.add(
            Document(
                id=interrupted_doc_id,
                workspace_id=ws_id,
                filename="interrupted.pdf",
                mime_type="application/pdf",
                file_extension="pdf",
                file_size_bytes=len(pdf_bytes),
                sha256_checksum="b" * 64,
                storage_uri=r_uri,
                page_count=2,
                ingestion_status="PROCESSING",
            )
        )
        p1_id = uuid4()
        s.add(
            Page(
                id=p1_id,
                workspace_id=ws_id,
                document_id=interrupted_doc_id,
                page_number=1,
                extraction_method="PYMUPDF",
                raw_text="Page 1 persisted before crash",
            )
        )
        s.add(
            CoverageRecord(
                id=uuid4(),
                workspace_id=ws_id,
                document_id=interrupted_doc_id,
                page_id=p1_id,
                page_number=1,
                status="INDEXED",
                elements_extracted=1,
            )
        )
        s.add(
            ProcessingJob(
                id=interrupted_job_id,
                workspace_id=ws_id,
                document_id=interrupted_doc_id,
                job_type="INGESTION",
                status="RUNNING",
                current_stage="PARSING",
                progress_percent=50.0,
                total_units=2,
                processed_units=1,
                failed_units=0,
            )
        )
        s.commit()

    try:
        # Cancel queued_job_id directly via LocalJobManager BEFORE startup recovery runs
        # AND test API cancel endpoint on an active cooperative job
        mgr = get_local_job_manager()
        assert mgr.cancel_job(queued_job_id, session_factory=sf) is True
        with sf() as s:
            q_job = s.get(ProcessingJob, queued_job_id)
            assert q_job is not None
            assert q_job.status == "CANCELLED"

        # Now start FastAPI app in EXECUTION_MODE="local": lifespan calls recover_interrupted_jobs()
        app = create_app()
        with TestClient(app) as client:
            resumed = _poll_job_completed(client, str(interrupted_job_id), headers)
            assert resumed["status"] == "COMPLETED"

            # Ensure no duplicate page 1 was created and page 2 was extracted
            with sf() as s:
                pages = list(
                    s.scalars(
                        select(Page)
                        .where(Page.document_id == interrupted_doc_id)
                        .order_by(Page.page_number.asc())
                    ).all()
                )
                assert [p.page_number for p in pages] == [1, 2]

            # Test POST /api/v1/jobs/{job_id}/cancel on a running multi-batch job
            # Create a 6-page PDF with batch size 1 and a slow pause so we catch it mid-run
            monkeypatch.setenv("INGESTION_BATCH_PAGES", "1")
            get_settings.cache_clear()

            import pymupdf as fitz

            slow_doc = fitz.open()
            try:
                for idx in range(1, 7):
                    pg = slow_doc.new_page()
                    pg.insert_text((50, 60), f"Batch page {idx} content", fontsize=12)
                slow_bytes = slow_doc.tobytes()
            finally:
                slow_doc.close()

            gate_entered = threading.Event()
            allow_continue = threading.Event()
            from app.services.extraction import pdf_extractor

            orig_extract_tables = pdf_extractor._extract_tables

            def _slow_extract_tables(page: Any) -> Any:
                gate_entered.set()
                allow_continue.wait(timeout=5.0)
                return orig_extract_tables(page)

            monkeypatch.setattr(pdf_extractor, "_extract_tables", _slow_extract_tables)

            up_slow = client.post(
                "/api/v1/documents/upload",
                headers=headers,
                data={"workspace_id": str(ws_id)},
                files=[("files", ("slow_multi.pdf", slow_bytes, "application/pdf"))],
            )
            assert up_slow.status_code == 202
            slow_job_id = up_slow.json()["documents"][0]["job_id"]

            assert gate_entered.wait(timeout=5.0), "Background worker did not start batch"
            cancel_resp = client.post(
                f"/api/v1/jobs/{slow_job_id}/cancel", headers=headers
            )
            assert cancel_resp.status_code == 200
            assert cancel_resp.json()["cancelled"] is True
            allow_continue.set()

            final_slow = _poll_job_completed(client, slow_job_id, headers)
            assert final_slow["status"] == "CANCELLED"
    finally:
        reset_local_job_manager(wait=True)


def test_local_job_manager_transient_retry_recovery(
    isolated_env: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify LocalJobManager retries TransientIngestionError with backoff and completes."""
    paths = _setup_desktop_env(isolated_env, monkeypatch)
    storage = LocalStorageBackend(base_dir=paths["storage_dir"])
    sf = get_sync_session_factory()

    ws_id = uuid4()
    doc_id = uuid4()
    job_id = uuid4()
    pdf_bytes = build_sample_pdf_bytes()
    uri = storage.save_bytes(
        build_safe_storage_key(ws_id, doc_id, "pdf"),
        pdf_bytes,
        content_type="application/pdf",
    )

    with sf() as s:
        s.add(Workspace(id=ws_id, name="Retry WS", status="ACTIVE"))
        s.flush()
        s.add(
            Document(
                id=doc_id,
                workspace_id=ws_id,
                filename="retry_test.pdf",
                mime_type="application/pdf",
                file_extension="pdf",
                file_size_bytes=len(pdf_bytes),
                sha256_checksum="c" * 64,
                storage_uri=uri,
                page_count=0,
                ingestion_status="PENDING",
            )
        )
        s.add(
            ProcessingJob(
                id=job_id,
                workspace_id=ws_id,
                document_id=doc_id,
                job_type="INGESTION",
                status="QUEUED",
                current_stage="UPLOADED",
            )
        )
        s.commit()

    from app.workers import ingestion_runner, local_job_manager as ljm_mod

    attempts = 0
    orig_runner = ljm_mod.run_document_ingestion

    def _flaky_runner(*args: Any, **kwargs: Any) -> None:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise ingestion_runner.TransientIngestionError("Simulated transient disk lock")
        return orig_runner(*args, **kwargs)

    monkeypatch.setattr(ljm_mod, "run_document_ingestion", _flaky_runner)

    mgr = LocalJobManager(
        max_workers=1,
        session_factory=sf,
        storage=storage,
        max_retries=2,
        backoff_base_seconds=0.01,
        backoff_max_seconds=0.05,
    )
    try:
        mgr.enqueue_ingestion(doc_id, job_id, ws_id)
        assert mgr.wait_for_job(job_id, timeout=15.0) is True
        assert attempts == 2

        with sf() as s:
            job = s.get(ProcessingJob, job_id)
            doc = s.get(Document, doc_id)
            assert job is not None and job.status == "COMPLETED"
            assert doc is not None and doc.ingestion_status == "INDEXED"
            assert doc.page_count == 2
    finally:
        mgr.shutdown(wait=True)


def test_intelligence_routes_wire_storage_for_files_api(
    isolated_env: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify intelligence routes wire StorageBackend so eligible PDFs upload to /v1/files."""
    _setup_desktop_env(isolated_env, monkeypatch)
    mock_xai = _MockXAIState()
    monkeypatch.setattr(
        GrokProvider,
        "_build_client",
        lambda self: httpx.AsyncClient(
            base_url=self.settings.base_url,
            transport=httpx.MockTransport(mock_xai.handle),
        ),
    )
    headers = {"X-Desktop-Token": DESKTOP_TEST_TOKEN}
    app = create_app()
    try:
        with TestClient(app) as client:
            ws_id = client.post(
                "/api/v1/workspaces", headers=headers, json={"name": "Files API WS"}
            ).json()["id"]
            up = client.post(
                "/api/v1/documents/upload",
                headers=headers,
                data={"workspace_id": ws_id},
                files=[("files", ("files_api.pdf", build_sample_pdf_bytes(), "application/pdf"))],
            )
            assert up.status_code == 202
            doc_item = up.json()["documents"][0]
            _poll_job_completed(client, doc_item["job_id"], headers)

            doc_id = doc_item["document_id"]
            mock_xai.register_doc(
                "primary",
                doc_id,
                "files_api.pdf",
                "Acme Corp generated $12.5M in Q1 2026 revenue across North America.",
                page_number=1,
            )

            resp = client.post(
                "/api/v1/summaries/generate",
                headers=headers,
                json={
                    "workspace_id": ws_id,
                    "document_ids": [doc_id],
                    "detail_level": "brief",
                    "transmission_consent": True,
                },
            )
            assert resp.status_code == 200
            assert len(mock_xai.uploaded_files) >= 1, (
                "BUG: intelligence.py invokes grok_summarizer/grok_qa/grok_comparator without "
                "passing storage, so build_document_context receives storage=None and never "
                "uploads eligible PDF/TXT files to POST /v1/files or populates ai_remote_files."
            )
    finally:
        reset_local_job_manager(wait=True)


def test_dispatch_wires_vision_ocr_fallback_only_with_api_key(
    isolated_env: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify deps._build_optional_vision_ocr_fn wires Grok Vision OCR when PaddleOCR is absent and a key is set."""
    from app.api import deps as deps_mod
    from app.ai_providers.provider_config import CredentialStore

    monkeypatch.setattr("app.services.ocr.paddle_adapter.is_paddleocr_available", lambda: False)
    monkeypatch.setattr(CredentialStore, "_load_keyring_module", lambda self: None)
    monkeypatch.delenv("XAI_API_KEY", raising=False)
    assert deps_mod._build_optional_vision_ocr_fn() is None

    mock_xai = _MockXAIState()
    monkeypatch.setattr(
        GrokProvider,
        "_build_client",
        lambda self: httpx.AsyncClient(
            base_url=self.settings.base_url,
            transport=httpx.MockTransport(mock_xai.handle),
        ),
    )
    monkeypatch.setenv("XAI_API_KEY", MOCK_XAI_SECRET)
    cb = deps_mod._build_optional_vision_ocr_fn()
    assert cb is not None
    text, conf = cb(build_sample_png_bytes(), 1)
    assert "Vision OCR Scanned Addendum" in text
    assert 0.0 < conf <= 1.0


# ---------------------------------------------------------------------------
# 4. Live xAI Grok API Smoke Test (strictly opt-in via XAI_API_KEY env var)
# ---------------------------------------------------------------------------


@pytest.mark.skipif(not os.getenv("XAI_API_KEY"), reason="Live XAI_API_KEY not configured")
async def test_live_xai_grok_connection_smoke() -> None:
    """Opt-in live smoke test verifying real xAI API connectivity when XAI_API_KEY is set."""
    provider = GrokProvider()
    res = await provider.test_connection()
    assert res.ok is True
    assert res.latency_ms >= 0
