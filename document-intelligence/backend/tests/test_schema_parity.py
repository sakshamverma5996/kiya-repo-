"""JSON Schema Draft 2020-12 validity and live API / DTO schema parity tests."""

from __future__ import annotations

from datetime import datetime
import importlib
import json
from pathlib import Path
from typing import Any
from uuid import uuid4

from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator, FormatChecker
import pytest
from referencing import Registry
from referencing.jsonschema import DRAFT202012

from app.core.config import get_settings
from app.services.document.pipeline import DocumentProcessingPipeline
from app.services.document.storage import LocalStorageBackend
from tests.conftest import (
    SHARED_DIR,
    build_sample_csv_bytes,
    build_sample_docx_bytes,
    build_sample_multipage_txt_bytes,
    build_sample_pdf_bytes,
    build_sample_png_bytes,
    build_sample_xlsx_bytes,
)


def _all_shared_schema_paths() -> list[Path]:
    paths = sorted((SHARED_DIR / "schemas").glob("*.json"))
    paths.extend(sorted((SHARED_DIR / "api-contracts").glob("*.json")))
    return paths


def _build_registry_and_checker() -> tuple[Registry, FormatChecker]:
    resources: list[tuple[str, Any]] = []
    for path in _all_shared_schema_paths():
        schema = json.loads(path.read_text(encoding="utf-8"))
        schema_id = schema.get("$id")
        if schema_id:
            resources.append((schema_id, DRAFT202012.create_resource(schema)))

    registry = Registry().with_resources(resources)
    checker = FormatChecker(formats=Draft202012Validator.FORMAT_CHECKER.checkers)

    @checker.checks("date-time", ValueError)
    def _check_datetime(value: object) -> bool:
        if not isinstance(value, str):
            return False
        normalized = value[:-1] + "+00:00" if value.endswith("Z") else value
        datetime.fromisoformat(normalized)
        return True

    return registry, checker


def _validate_against_schema(
    payload: Any,
    schema_id: str,
    def_name: str | None = None,
) -> None:
    registry, checker = _build_registry_and_checker()
    ref = f"{schema_id}#/$defs/{def_name}" if def_name else schema_id
    wrapper_schema = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$ref": ref,
    }
    validator = Draft202012Validator(
        wrapper_schema,
        registry=registry,
        format_checker=checker,
    )
    validator.validate(payload)


@pytest.mark.parametrize(
    "schema_path",
    _all_shared_schema_paths(),
    ids=lambda p: f"{p.parent.name}/{p.name}",
)
def test_all_shared_schemas_are_valid_draft_2020_12(schema_path: Path) -> None:
    """Every checked-in schema in shared/ must be valid JSON Schema Draft 2020-12."""
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    assert schema.get("$schema") == "https://json-schema.org/draft/2020-12/schema"
    Draft202012Validator.check_schema(schema)


def test_live_api_success_responses_match_contracts(
    client: TestClient,
    sample_pdf_bytes: bytes,
) -> None:
    """Validate health, ready (200), workspace, upload (202), doc detail, job, and coverage."""
    health_resp = client.get("/api/v1/health")
    assert health_resp.status_code == 200
    _validate_against_schema(
        health_resp.json(),
        "https://document-intelligence.local/api-contracts/health.schema.json",
        "HealthResponse",
    )

    ready_resp = client.get("/api/v1/ready")
    assert ready_resp.status_code == 200
    _validate_against_schema(
        ready_resp.json(),
        "https://document-intelligence.local/api-contracts/health.schema.json",
        "ReadinessResponse",
    )

    ws_resp = client.post(
        "/api/v1/workspaces",
        json={"name": "Schema Parity Workspace", "description": "Contract check"},
    )
    assert ws_resp.status_code == 201
    ws_data = ws_resp.json()
    _validate_against_schema(
        ws_data,
        "https://document-intelligence.local/api-contracts/workspaces.schema.json",
        "WorkspaceResponse",
    )
    ws_id = ws_data["id"]

    upload_resp = client.post(
        "/api/v1/documents/upload",
        data={"workspace_id": ws_id},
        files=[("files", ("report.pdf", sample_pdf_bytes, "application/pdf"))],
    )
    assert upload_resp.status_code == 202
    upload_data = upload_resp.json()
    _validate_against_schema(
        upload_data,
        "https://document-intelligence.local/api-contracts/documents.schema.json",
        "UploadDocumentsResponse",
    )
    doc_id = upload_data["documents"][0]["document_id"]
    job_id = upload_data["documents"][0]["job_id"]

    job_resp = client.get(f"/api/v1/jobs/{job_id}")
    assert job_resp.status_code == 200
    _validate_against_schema(
        job_resp.json(),
        "https://document-intelligence.local/api-contracts/jobs.schema.json",
    )

    doc_resp = client.get(f"/api/v1/documents/{doc_id}")
    assert doc_resp.status_code == 200
    _validate_against_schema(
        doc_resp.json(),
        "https://document-intelligence.local/api-contracts/documents.schema.json",
        "DocumentDetailResponse",
    )

    cov_resp = client.get(f"/api/v1/workspaces/{ws_id}/coverage")
    assert cov_resp.status_code == 200
    _validate_against_schema(
        cov_resp.json(),
        "https://document-intelligence.local/api-contracts/workspaces.schema.json",
        "WorkspaceCoverageResponse",
    )


def test_ready_503_response_matches_contract(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GET /api/v1/ready returning 503 degraded must conform to ReadinessResponse."""
    monkeypatch.setenv("STORAGE_BACKEND", "minio")
    monkeypatch.setenv("MINIO_ACCESS_KEY", "")
    monkeypatch.setenv("MINIO_SECRET_KEY", "")
    get_settings.cache_clear()

    resp = client.get("/api/v1/ready")
    assert resp.status_code == 503
    body = resp.json()
    assert body["status"] == "degraded"
    assert body["checks"]["storage"]["status"] == "unavailable"
    _validate_against_schema(
        body,
        "https://document-intelligence.local/api-contracts/health.schema.json",
        "ReadinessResponse",
    )


def test_error_responses_match_canonical_envelope(
    client: TestClient,
    sample_pdf_bytes: bytes,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Validate 400, 404, 409, 413, 422, and 503 responses against error_response.schema.json."""
    error_schema_id = "https://document-intelligence.local/schemas/error_response.schema.json"

    ws_id = client.post("/api/v1/workspaces", json={"name": "Error Envelope WS"}).json()["id"]

    # 400 BAD_REQUEST: empty file upload
    r400 = client.post(
        "/api/v1/documents/upload",
        data={"workspace_id": ws_id},
        files=[("files", ("empty.pdf", b"", "application/pdf"))],
    )
    assert r400.status_code == 400
    assert r400.json()["error"]["code"] == "BAD_REQUEST"
    _validate_against_schema(r400.json(), error_schema_id)

    # 404 NOT_FOUND: missing document
    r404 = client.get(f"/api/v1/documents/{uuid4()}")
    assert r404.status_code == 404
    assert r404.json()["error"]["code"] == "NOT_FOUND"
    _validate_against_schema(r404.json(), error_schema_id)

    # 409 CONFLICT: duplicate checksum upload
    first_up = client.post(
        "/api/v1/documents/upload",
        data={"workspace_id": ws_id},
        files=[("files", ("first.pdf", sample_pdf_bytes, "application/pdf"))],
    )
    assert first_up.status_code == 202
    r409 = client.post(
        "/api/v1/documents/upload",
        data={"workspace_id": ws_id},
        files=[("files", ("dup.pdf", sample_pdf_bytes, "application/pdf"))],
    )
    assert r409.status_code == 409
    assert r409.json()["error"]["code"] == "CONFLICT"
    _validate_against_schema(r409.json(), error_schema_id)

    # 413 PAYLOAD_TOO_LARGE: > MAX_UPLOAD_FILE_MB
    monkeypatch.setenv("MAX_UPLOAD_FILE_MB", "1")
    get_settings.cache_clear()
    oversized = b"%PDF-1.7\n" + (b"0" * (1024 * 1024 + 64))
    r413 = client.post(
        "/api/v1/documents/upload",
        data={"workspace_id": ws_id},
        files=[("files", ("oversized.pdf", oversized, "application/pdf"))],
    )
    assert r413.status_code == 413
    assert r413.json()["error"]["code"] == "PAYLOAD_TOO_LARGE"
    _validate_against_schema(r413.json(), error_schema_id)

    # 422 VALIDATION_ERROR: invalid workspace payload
    r422 = client.post("/api/v1/workspaces", json={"name": ""})
    assert r422.status_code == 422
    assert r422.json()["error"]["code"] == "VALIDATION_ERROR"
    _validate_against_schema(r422.json(), error_schema_id)

    # 503 DEPENDENCY_UNAVAILABLE: celery execution mode with unconfigured task
    monkeypatch.setenv("EXECUTION_MODE", "celery")
    monkeypatch.setenv("MAX_UPLOAD_FILE_MB", "10")
    get_settings.cache_clear()
    celery_mod = importlib.import_module("app.workers.celery_app")
    ingestion_mod = importlib.import_module("app.workers.ingestion_runner")
    monkeypatch.setattr(celery_mod, "ingest_document_task", None)
    monkeypatch.setattr(ingestion_mod, "run_document_ingestion_task", None, raising=False)
    distinct_txt = b"Distinct text payload for 503 check."
    r503 = client.post(
        "/api/v1/documents/upload",
        data={"workspace_id": ws_id},
        files=[("files", ("celery_check.txt", distinct_txt, "text/plain"))],
    )
    assert r503.status_code == 503
    assert r503.json()["error"]["code"] == "DEPENDENCY_UNAVAILABLE"
    _validate_against_schema(r503.json(), error_schema_id)


@pytest.mark.parametrize(
    ("filename", "builder", "claimed_mime"),
    [
        ("sample.pdf", build_sample_pdf_bytes, "application/pdf"),
        ("sample.xlsx", build_sample_xlsx_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
        ("sample.csv", build_sample_csv_bytes, "text/csv"),
        ("sample.docx", build_sample_docx_bytes, "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
        ("sample.txt", build_sample_multipage_txt_bytes, "text/plain"),
        ("sample.png", build_sample_png_bytes, "image/png"),
    ],
)
def test_extraction_result_dto_matches_schema(
    tmp_path: Path,
    filename: str,
    builder: Any,
    claimed_mime: str,
) -> None:
    """Serialized ExtractionResultDTO across all formats must match extraction_result.schema.json."""
    storage = LocalStorageBackend(tmp_path / "dto_storage")
    pipeline = DocumentProcessingPipeline()
    dto = pipeline.process_bytes(
        workspace_id=uuid4(),
        document_id=uuid4(),
        data=builder(),
        filename=filename,
        storage=storage,
        claimed_mime=claimed_mime,
    )
    serialized = dto.model_dump(mode="json")
    _validate_against_schema(
        serialized,
        "https://document-intelligence.local/schemas/extraction_result.schema.json",
    )
