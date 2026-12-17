"""Unit & mocked HTTP tests for GrokProvider, CredentialStore, and CitationValidator."""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
import sys
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from app.ai_providers.exceptions import (
    AIAuthenticationError,
    AIPayloadTooLargeError,
    AIRateLimitError,
    AITimeoutError,
    AIValidationError,
)
from app.ai_providers.grok_provider import GrokProvider
from app.ai_providers.provider_config import (
    DEFAULT_MAX_FILE_UPLOAD_BYTES,
    CredentialStore,
    ProviderSettings,
    estimate_cost_usd,
    mask_api_key,
)
from app.core.database import get_async_session_factory
from app.core.logging import JsonLogFormatter
from app.main import create_app
from app.models.entities import Document, DocumentElement, Page, Workspace
from app.services.verification.citation_validator import CitationValidator


def _make_provider(
    handler: Any,
    *,
    api_key: str = "xai-test-secret-key-9999",
    max_retries: int = 2,
    retry_base_seconds: float = 0.01,
    max_file_upload_bytes: int = DEFAULT_MAX_FILE_UPLOAD_BYTES,
) -> GrokProvider:
    settings = ProviderSettings(
        base_url="https://api.x.ai/v1",
        default_model="grok-4.7",
        vision_model="grok-4.7",
        max_retries=max_retries,
        retry_base_seconds=retry_base_seconds,
        retry_max_seconds=0.05,
        max_file_upload_bytes=max_file_upload_bytes,
    )
    transport = httpx.MockTransport(handler)
    return GrokProvider(api_key=api_key, settings=settings, transport=transport)


# ---------------------------------------------------------------------------
# GrokProvider tests (mocked httpx.AsyncClient via MockTransport)
# ---------------------------------------------------------------------------


async def test_grok_test_connection_ok_401_no_retry_and_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify test_connection handles 200 OK, 401 without retry, and timeouts cleanly."""
    sleep_calls: list[float] = []

    async def _fast_sleep(delay: float) -> None:
        sleep_calls.append(delay)

    monkeypatch.setattr(asyncio, "sleep", _fast_sleep)

    # 1. 200 OK
    def ok_handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.path == "/v1/models"
        assert request.headers["Authorization"] == "Bearer xai-test-secret-key-9999"
        return httpx.Response(
            200,
            json={"data": [{"id": "grok-4.7"}, {"id": "grok-4.6"}]},
        )

    provider_ok = _make_provider(ok_handler)
    res_ok = await provider_ok.test_connection()
    assert res_ok.ok is True
    assert res_ok.provider == "grok"
    assert res_ok.model == "grok-4.7"
    assert "grok-4.7" in res_ok.available_models

    # 2. 401 auth error -> MUST NOT retry
    auth_calls = 0

    def auth_fail_handler(_request: httpx.Request) -> httpx.Response:
        nonlocal auth_calls
        auth_calls += 1
        return httpx.Response(
            401,
            json={"error": {"message": "Invalid xAI API key"}},
        )

    provider_401 = _make_provider(auth_fail_handler, max_retries=3)
    res_401 = await provider_401.test_connection()
    assert res_401.ok is False
    assert auth_calls == 1, "401 authentication failure must not be retried"
    assert "401" in res_401.message or "authentication" in res_401.message.lower()
    assert "xai-test-secret-key-9999" not in res_401.message

    # 3. Timeout error across retries -> test_connection returns ok=False; generate_response raises AITimeoutError
    timeout_calls = 0

    def timeout_handler(request: httpx.Request) -> httpx.Response:
        nonlocal timeout_calls
        timeout_calls += 1
        raise httpx.ReadTimeout("Simulated read timeout", request=request)

    provider_timeout = _make_provider(timeout_handler, max_retries=2)
    res_timeout = await provider_timeout.test_connection()
    assert res_timeout.ok is False
    assert timeout_calls == 3  # 1 initial + 2 retries
    assert "timed out" in res_timeout.message.lower()

    timeout_calls = 0
    with pytest.raises(AITimeoutError):
        await provider_timeout.generate_response(
            messages=[{"role": "user", "content": "Hello"}]
        )
    assert timeout_calls == 3


async def test_grok_upload_file_multipart_ordering_and_size_limit(tmp_path: Path) -> None:
    """Assert expires_after precedes file in multipart body and >50 MB raises AIPayloadTooLargeError."""
    sample_file = tmp_path / "report.pdf"
    sample_file.write_bytes(b"%PDF-1.4\n%sample\n")

    captured_body = b""
    captured_content_type = ""

    def upload_handler(request: httpx.Request) -> httpx.Response:
        nonlocal captured_body, captured_content_type
        assert request.method == "POST"
        assert request.url.path == "/v1/files"
        captured_content_type = request.headers.get("Content-Type", "")
        captured_body = request.read()
        return httpx.Response(
            200,
            json={
                "id": "file_abc123",
                "filename": "report.pdf",
                "bytes": len(sample_file.read_bytes()),
                "purpose": "assistants",
                "expires_at": "2026-12-20T00:00:00Z",
            },
        )

    provider = _make_provider(upload_handler)
    assert provider.settings.max_file_upload_bytes == 50 * 1024 * 1024

    info = await provider.upload_file(
        sample_file,
        filename="report.pdf",
        expires_after_seconds=3600,
    )
    assert info.remote_file_id == "file_abc123"
    assert info.filename == "report.pdf"
    assert info.status == "ACTIVE"
    assert "multipart/form-data" in captured_content_type

    idx_expires = captured_body.find(b'name="expires_after"')
    idx_purpose = captured_body.find(b'name="purpose"')
    idx_file = captured_body.find(b'name="file"')
    assert idx_expires != -1, "expires_after multipart field missing"
    assert idx_file != -1, "file multipart field missing"
    assert idx_expires < idx_file, "xAI requires expires_after BEFORE file in multipart body"
    assert idx_purpose < idx_file
    assert b'"anchor": "created_at"' in captured_body
    assert b'"seconds": 3600' in captured_body

    # Exceeding 50 MB limit -> AIPayloadTooLargeError without making HTTP call
    oversized_file = tmp_path / "huge.pdf"
    with open(oversized_file, "wb") as fh:
        fh.seek((50 * 1024 * 1024))
        fh.write(b"X")

    def fail_if_called(_request: httpx.Request) -> httpx.Response:
        raise AssertionError("HTTP call must not be made for >50 MB files")

    provider_limit = _make_provider(fail_if_called)
    with pytest.raises(AIPayloadTooLargeError):
        await provider_limit.upload_file(oversized_file, filename="huge.pdf")


async def test_grok_delete_file_outcomes() -> None:
    """Verify delete_file handles 200 deleted=true, 204, 404->False, and empty id validation."""
    def delete_handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "DELETE"
        if request.url.path == "/v1/files/file_200":
            return httpx.Response(200, json={"id": "file_200", "deleted": True})
        if request.url.path == "/v1/files/file_204":
            return httpx.Response(204)
        if request.url.path == "/v1/files/file_404":
            return httpx.Response(404, json={"error": {"message": "Not found"}})
        return httpx.Response(500)

    provider = _make_provider(delete_handler)
    assert await provider.delete_file("file_200") is True
    assert await provider.delete_file("file_204") is True
    assert await provider.delete_file("file_404") is False

    with pytest.raises(AIValidationError):
        await provider.delete_file("   ")


async def test_grok_generate_response_attachment_search_schema_cache_usage_and_429(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify input_file payload, json_schema, prompt_cache_key, cached_tokens, and 429 Retry-After."""
    sleep_delays: list[float] = []

    async def _record_sleep(delay: float) -> None:
        sleep_delays.append(delay)

    monkeypatch.setattr(asyncio, "sleep", _record_sleep)

    # 1. Recover on 429 Retry-After -> 200 OK
    attempts = 0
    captured_payload: dict[str, Any] = {}

    def recover_handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts, captured_payload
        attempts += 1
        assert request.method == "POST"
        assert request.url.path == "/v1/responses"
        if attempts == 1:
            return httpx.Response(
                429,
                headers={"Retry-After": "0.03"},
                json={"error": {"message": "Rate limit exceeded"}},
            )
        captured_payload = json.loads(request.read().decode("utf-8"))
        return httpx.Response(
            200,
            json={
                "id": "resp_001",
                "model": "grok-4.7",
                "status": "completed",
                "output": [
                    {
                        "type": "message",
                        "status": "completed",
                        "content": [
                            {
                                "type": "output_text",
                                "text": '```json\n{"answer": "Revenue was $12.5M.", "confidence": 0.98}\n```',
                            }
                        ],
                    }
                ],
                "usage": {
                    "input_tokens": 1000,
                    "input_tokens_details": {"cached_tokens": 400},
                    "output_tokens": 250,
                    "output_tokens_details": {"reasoning_tokens": 50},
                    "total_tokens": 1250,
                },
            },
        )

    schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["answer", "confidence"],
        "properties": {
            "answer": {"type": "string"},
            "confidence": {"type": "number"},
        },
    }
    provider = _make_provider(recover_handler, max_retries=2)
    resp = await provider.generate_response(
        messages=[
            {"role": "system", "content": "You are grounded."},
            {"role": "user", "content": "What was Q1 revenue?"},
        ],
        file_ids=["file_doc_1", "file_doc_2"],
        json_schema=schema,
        schema_name="qa_result",
        prompt_cache_key="conv-123",
    )

    assert attempts == 2
    assert len(sleep_delays) == 1
    assert sleep_delays[0] >= 0.03

    # Verify attachment_search input_file items in last user message
    assert captured_payload["model"] == "grok-4.7"
    assert captured_payload["prompt_cache_key"] == "conv-123"
    assert captured_payload["text"]["format"] == {
        "type": "json_schema",
        "name": "qa_result",
        "schema": schema,
        "strict": True,
    }
    user_content = captured_payload["input"][1]["content"]
    assert {"type": "input_text", "text": "What was Q1 revenue?"} in user_content
    assert {"type": "input_file", "file_id": "file_doc_1"} in user_content
    assert {"type": "input_file", "file_id": "file_doc_2"} in user_content

    # Verify parsed_json & usage + cached_tokens billing
    assert resp.response_id == "resp_001"
    assert resp.parsed_json == {"answer": "Revenue was $12.5M.", "confidence": 0.98}
    assert resp.usage.input_tokens == 1000
    assert resp.usage.cached_tokens == 400
    assert resp.usage.output_tokens == 250
    assert resp.usage.reasoning_tokens == 50
    assert resp.usage.total_tokens == 1250
    expected_cost = estimate_cost_usd(
        "grok-4.7",
        input_tokens=1000,
        cached_tokens=400,
        output_tokens=250,
    )
    assert resp.usage.estimated_cost_usd == expected_cost

    # 2. Exhaustion on repeated 429 -> AIRateLimitError
    exhaust_calls = 0

    def always_429(_request: httpx.Request) -> httpx.Response:
        nonlocal exhaust_calls
        exhaust_calls += 1
        return httpx.Response(
            429,
            headers={"Retry-After": "0.02"},
            json={"error": {"message": "Too many requests"}},
        )

    provider_429 = _make_provider(always_429, max_retries=2)
    with pytest.raises(AIRateLimitError) as exc_info:
        await provider_429.generate_response(
            messages=[{"role": "user", "content": "Hello"}]
        )
    assert exhaust_calls == 3
    assert exc_info.value.retry_after_seconds == pytest.approx(0.02)


async def test_grok_vision_extract_text_from_image(sample_png_bytes: bytes = b"") -> None:
    """Verify Vision OCR encodes base64 data URI, enforces schema, and clamps confidence."""
    from tests.conftest import build_sample_png_bytes

    png_data = sample_png_bytes or build_sample_png_bytes()
    captured_body: dict[str, Any] = {}

    def vision_handler(request: httpx.Request) -> httpx.Response:
        nonlocal captured_body
        captured_body = json.loads(request.read().decode("utf-8"))
        return httpx.Response(
            200,
            json={
                "id": "resp_ocr_1",
                "model": "grok-4.7",
                "output_text": json.dumps(
                    {
                        "text": "Scanned Invoice #1042\nTotal: $4,500.00",
                        "confidence": 0.94,
                    }
                ),
                "usage": {
                    "input_tokens": 500,
                    "output_tokens": 40,
                    "total_tokens": 540,
                },
            },
        )

    provider = _make_provider(vision_handler)
    text, conf, usage = await provider.extract_text_from_image(png_data, page_number=3)
    assert "Scanned Invoice #1042" in text
    assert conf == pytest.approx(0.94)
    assert usage.total_tokens == 540

    user_blocks = captured_body["input"][1]["content"]
    img_blocks = [b for b in user_blocks if b.get("type") == "input_image"]
    assert len(img_blocks) == 1
    assert img_blocks[0]["image_url"].startswith("data:image/png;base64,")
    assert captured_body["text"]["format"]["name"] == "vision_ocr_page"

    with pytest.raises(AIValidationError):
        await provider.extract_text_from_image(b"", page_number=1)


# ---------------------------------------------------------------------------
# CredentialStore & API settings masking / secret redaction tests
# ---------------------------------------------------------------------------


def test_credential_store_masking_save_clear_env_fallback_and_no_leak(
    isolated_env: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Verify CredentialStore save/clear/env fallback and zero secret leakage in logs & /settings."""
    raw_secret = "xai-super-secret-token-4821"
    env_secret = "xai-env-fallback-token-7733"

    # Mock keyring in-memory so host Windows Credential Manager is never modified
    vault: dict[tuple[str, str], str] = {}

    class _FakeWinVaultKeyring:
        pass

    fake_keyring = SimpleNamespace(
        get_keyring=lambda: _FakeWinVaultKeyring(),
        get_password=lambda svc, usr: vault.get((svc, usr)),
        set_password=lambda svc, usr, pwd: vault.__setitem__((svc, usr), pwd),
        delete_password=lambda svc, usr: vault.pop((svc, usr), None),
    )
    monkeypatch.setitem(sys.modules, "keyring", fake_keyring)
    monkeypatch.delenv("XAI_API_KEY", raising=False)

    assert mask_api_key(raw_secret) == (True, "4821")
    assert mask_api_key(None) == (False, None)
    assert mask_api_key("   ") == (False, None)

    store = CredentialStore()
    assert store.get_api_key() is None
    assert store.get_masked_key_info()[0] is False

    # Env fallback when keyring is empty
    monkeypatch.setenv("XAI_API_KEY", env_secret)
    assert store.get_api_key() == env_secret
    assert store.get_masked_key_info() == (True, "7733", "env")

    # Save into keyring -> takes precedence over env, repr never leaks secret
    backend_used = store.save_api_key(raw_secret)
    assert backend_used == "windows_credential_manager"
    assert store.get_api_key() == raw_secret
    assert store.get_masked_key_info()[:2] == (True, "4821")
    assert raw_secret not in repr(store)
    assert env_secret not in repr(store)

    # Clear key from keyring -> falls back to env, then completely empty when env unset
    assert store.clear_api_key() is True
    assert store.get_api_key() == env_secret
    monkeypatch.delenv("XAI_API_KEY", raising=False)
    assert store.get_api_key() is None
    assert store.get_masked_key_info()[0] is False

    # Verify /api/v1/settings and /api/v1/settings/test-grok never leak raw secret
    caplog.set_level(logging.DEBUG)
    formatter = JsonLogFormatter()
    app = create_app()
    with TestClient(app) as client:
        put_resp = client.put(
            "/api/v1/settings",
            json={"api_key": raw_secret, "selected_model": "grok-4.7"},
        )
        assert put_resp.status_code == 200
        put_body = put_resp.json()
        assert put_body["api_key_configured"] is True
        assert put_body["api_key_last4"] == "4821"
        assert raw_secret not in json.dumps(put_body)

        get_resp = client.get("/api/v1/settings")
        assert get_resp.status_code == 200
        get_body = get_resp.json()
        assert get_body["api_key_configured"] is True
        assert get_body["api_key_last4"] == "4821"
        assert raw_secret not in json.dumps(get_body)

        # Even if Grok test-connection echoes the candidate secret in an error, endpoint sanitizes it
        def leaky_error_transport(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                401,
                json={"error": {"message": f"Rejected key {raw_secret} on upstream"}},
            )

        monkeypatch.setattr(
            GrokProvider,
            "_build_client",
            lambda self: httpx.AsyncClient(
                base_url=self.settings.base_url,
                transport=httpx.MockTransport(leaky_error_transport),
            ),
        )
        test_resp = client.post(
            "/api/v1/settings/test-grok",
            json={"api_key": raw_secret, "model": "grok-4.7"},
        )
        assert test_resp.status_code == 200
        test_body = test_resp.json()
        assert test_body["ok"] is False
        assert raw_secret not in json.dumps(test_body)

        clear_resp = client.put("/api/v1/settings", json={"clear_api_key": True})
        assert clear_resp.status_code == 200
        assert clear_resp.json()["api_key_configured"] is False

    for record in caplog.records:
        formatted = formatter.format(record)
        assert raw_secret not in formatted


# ---------------------------------------------------------------------------
# CitationValidator tests against real SQLite DB records
# ---------------------------------------------------------------------------


async def test_citation_validator_verified_partial_and_rejections(
    async_isolated_env: dict[str, Path],
) -> None:
    """Verify CitationValidator accepts grounded quotes/cells and rejects hallucinations."""
    del async_isolated_env
    session_factory = get_async_session_factory()

    ws_id = uuid4()
    pdf_doc_id = uuid4()
    xlsx_doc_id = uuid4()
    out_of_scope_doc_id = uuid4()

    async with session_factory() as db:
        ws = Workspace(id=ws_id, name="Validation WS", status="ACTIVE")
        pdf_doc = Document(
            id=pdf_doc_id,
            workspace_id=ws_id,
            filename="q1_report.pdf",
            mime_type="application/pdf",
            file_extension="pdf",
            file_size_bytes=2048,
            sha256_checksum=uuid4().hex + uuid4().hex,
            storage_uri=f"local://workspaces/{ws_id}/documents/{pdf_doc_id}/original.pdf",
            page_count=2,
            ingestion_status="INDEXED",
        )
        xlsx_doc = Document(
            id=xlsx_doc_id,
            workspace_id=ws_id,
            filename="revenue.xlsx",
            mime_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            file_extension="xlsx",
            file_size_bytes=1024,
            sha256_checksum=uuid4().hex + uuid4().hex,
            storage_uri=f"local://workspaces/{ws_id}/documents/{xlsx_doc_id}/original.xlsx",
            page_count=1,
            ingestion_status="INDEXED",
        )
        other_doc = Document(
            id=out_of_scope_doc_id,
            workspace_id=ws_id,
            filename="secret_other.pdf",
            mime_type="application/pdf",
            file_extension="pdf",
            file_size_bytes=512,
            sha256_checksum=uuid4().hex + uuid4().hex,
            storage_uri=f"local://workspaces/{ws_id}/documents/{out_of_scope_doc_id}/original.pdf",
            page_count=1,
            ingestion_status="INDEXED",
        )
        db.add_all([ws, pdf_doc, xlsx_doc, other_doc])
        await db.flush()

        p1_id = uuid4()
        p2_id = uuid4()
        sheet_page_id = uuid4()
        other_page_id = uuid4()

        db.add_all(
            [
                Page(
                    id=p1_id,
                    workspace_id=ws_id,
                    document_id=pdf_doc_id,
                    page_number=1,
                    extraction_method="PYMUPDF",
                    raw_text=(
                        "Acme Corp generated $12.5M in Q1 2026 revenue across North America. "
                        "Operating margin improved by 3.2% year over year."
                    ),
                ),
                Page(
                    id=p2_id,
                    workspace_id=ws_id,
                    document_id=pdf_doc_id,
                    page_number=2,
                    extraction_method="PYMUPDF",
                    raw_text="Supply chain lead times averaged 14 days during Q1 2026.",
                ),
                Page(
                    id=sheet_page_id,
                    workspace_id=ws_id,
                    document_id=xlsx_doc_id,
                    page_number=1,
                    sheet_name="Revenue",
                    extraction_method="OPENPYXL",
                    raw_text="Quarter | Revenue\nQ1 | 1000\nQ2 | 1500",
                ),
                Page(
                    id=other_page_id,
                    workspace_id=ws_id,
                    document_id=out_of_scope_doc_id,
                    page_number=1,
                    extraction_method="PYMUPDF",
                    raw_text="Confidential merger target price is $99M.",
                ),
            ]
        )
        await db.flush()

        pdf_el_id = uuid4()
        cell_el_id = uuid4()
        db.add_all(
            [
                DocumentElement(
                    id=pdf_el_id,
                    workspace_id=ws_id,
                    document_id=pdf_doc_id,
                    page_id=p1_id,
                    page_number=1,
                    element_index=0,
                    element_type="paragraph",
                    content_text="Acme Corp generated $12.5M in Q1 2026 revenue across North America.",
                    bbox={"x0": 50.0, "y0": 90.0, "x1": 450.0, "y1": 110.0, "unit": "pt"},
                ),
                DocumentElement(
                    id=cell_el_id,
                    workspace_id=ws_id,
                    document_id=xlsx_doc_id,
                    page_id=sheet_page_id,
                    page_number=1,
                    element_index=0,
                    element_type="table_cell",
                    content_text="1000",
                    spreadsheet_ref={
                        "sheet_name": "Revenue",
                        "row_index": 2,
                        "column_index": 2,
                        "cell_range": "Revenue!B2",
                        "column_header": "Revenue",
                    },
                ),
            ]
        )
        await db.commit()

        raw_citations = [
            # 0: Exact match -> VERIFIED + element_id attached
            {
                "document_id": str(pdf_doc_id),
                "filename": "q1_report.pdf",
                "page_number": 1,
                "quoted_text": "Acme Corp generated $12.5M in Q1 2026 revenue across North America.",
            },
            # 1: High-overlap (>=0.85, matching numbers) -> VERIFIED
            {
                "document_id": str(pdf_doc_id),
                "filename": "q1_report.pdf",
                "page_number": 1,
                "quoted_text": "Acme Corp generated $12.5M in Q1 2026 revenue North America margin",
            },
            # 2: Partial overlap / numeric mismatch -> PARTIALLY_SUPPORTED
            {
                "document_id": str(pdf_doc_id),
                "filename": "q1_report.pdf",
                "page_number": 2,
                "quoted_text": "Supply chain lead times averaged 28 days during Q1 2026.",
            },
            # 3: Valid sheet_name + cell_ref -> VERIFIED
            {
                "document_id": str(xlsx_doc_id),
                "filename": "revenue.xlsx",
                "page_number": 1,
                "sheet_name": "Revenue",
                "cell_ref": "B2",
                "quoted_text": "1000",
            },
            # 4: Hallucinated page_number > page_count -> UNSUPPORTED
            {
                "document_id": str(pdf_doc_id),
                "filename": "q1_report.pdf",
                "page_number": 9,
                "quoted_text": "Acme Corp generated $12.5M",
            },
            # 5: Non-scoped document_id -> UNSUPPORTED
            {
                "document_id": str(out_of_scope_doc_id),
                "filename": "secret_other.pdf",
                "page_number": 1,
                "quoted_text": "Confidential merger target price is $99M.",
            },
            # 6: Bad sheet_name -> UNSUPPORTED
            {
                "document_id": str(xlsx_doc_id),
                "filename": "revenue.xlsx",
                "page_number": 1,
                "sheet_name": "NonExistentSheet",
                "cell_ref": "B2",
                "quoted_text": "1000",
            },
            # 7: Bad cell_ref -> UNSUPPORTED
            {
                "document_id": str(xlsx_doc_id),
                "filename": "revenue.xlsx",
                "page_number": 1,
                "sheet_name": "Revenue",
                "cell_ref": "Z99",
                "quoted_text": "1000",
            },
            # 8: Fabricated quote -> UNSUPPORTED
            {
                "document_id": str(pdf_doc_id),
                "filename": "q1_report.pdf",
                "page_number": 1,
                "quoted_text": "Quantum blockchain synergy reached 400 billion units globally.",
            },
        ]

        verified = await CitationValidator.validate_citations(
            db,
            raw_citations,
            allowed_doc_ids={pdf_doc_id, xlsx_doc_id},
        )

        assert len(verified) == 9

        assert verified[0].verification_status == "VERIFIED"
        assert verified[0].support_score == 1.0
        assert verified[0].element_id == pdf_el_id

        assert verified[1].verification_status == "VERIFIED"
        assert verified[1].support_score >= 0.85

        assert verified[2].verification_status == "PARTIALLY_SUPPORTED"
        assert verified[2].reason == "numeric_mismatch_in_quote"

        assert verified[3].verification_status == "VERIFIED"
        assert verified[3].element_id == cell_el_id
        assert verified[3].sheet_name == "Revenue"
        assert verified[3].cell_ref == "B2"

        assert verified[4].verification_status == "UNSUPPORTED"
        assert verified[4].reason == "page_number_out_of_bounds"

        assert verified[5].verification_status == "UNSUPPORTED"
        assert verified[5].reason == "document_id_not_allowed"

        assert verified[6].verification_status == "UNSUPPORTED"
        assert verified[6].reason == "sheet_name_mismatch"

        assert verified[7].verification_status == "UNSUPPORTED"
        assert verified[7].reason == "cell_ref_not_found"

        assert verified[8].verification_status == "UNSUPPORTED"
        assert verified[8].reason == "quote_not_found_on_page"
