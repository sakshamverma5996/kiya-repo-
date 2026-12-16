# API_CONTRACTS.md — REST API Specification (`/api/v1`)

**Base Path**: `/api/v1`
**Content-Type**: `application/json` (except `POST /api/v1/documents/upload` which uses `multipart/form-data`)
**Schema Source of Truth**: `document-intelligence/shared/api-contracts/*.schema.json` and `document-intelligence/shared/schemas/*.schema.json`
**Deployment Boundary (`F1-2`)**: Phase 1 routes authenticate/authorize by trusted-local / private-network boundary only (`APP_HOST=127.0.0.1`, `DEPLOYMENT_BOUNDARY=trusted_local`, `127.0.0.1` Compose bindings). Do not expose on public/untrusted networks until authenticated principal & workspace membership checks are added.

---

## 1. Standard Error Format & HTTP Status Codes

All non-2xx responses MUST return the canonical error envelope (`shared/schemas/error_response.schema.json`):

```json
{
  "error": {
    "code": "VALIDATION_ERROR",
    "message": "Human-readable description of the error.",
    "details": [
      {
        "field": "workspace_id",
        "issue": "Must be a valid UUID."
      }
    ],
    "request_id": "req_8f92c1b0",
    "timestamp": "2026-12-16T11:05:00Z"
  }
}
```

| HTTP Status | Error Code | Usage |
|---|---|---|
| `400` | `BAD_REQUEST` | Malformed multipart payload, unsupported MIME/extension |
| `404` | `NOT_FOUND` | Workspace, document, job, summary, citation, or evaluation ID not found |
| `409` | `CONFLICT` | Duplicate document checksum in workspace (unless `allow_duplicate=true`) |
| `413` | `PAYLOAD_TOO_LARGE` | File exceeds `MAX_UPLOAD_FILE_MB` or combined batch exceeds `MAX_UPLOAD_BATCH_MB` |
| `422` | `VALIDATION_ERROR` | Pydantic / schema validation failure |
| `429` | `RATE_LIMITED` | Upstream LLM or API rate limit exceeded |
| `500` | `INTERNAL_ERROR` | Unhandled server error (never leaks stack traces or env secrets) |
| `503` | `DEPENDENCY_UNAVAILABLE` | PostgreSQL, Redis, storage, or LLM provider unreachable |

---

## 2. Canonical Job States (`processing_jobs`)

- **Allowed `status` values**: `QUEUED`, `RUNNING`, `PARTIAL_SUCCESS`, `COMPLETED`, `FAILED`, `CANCELLED`
- **Allowed `current_stage` values**: `UPLOADED`, `PARSING`, `OCR`, `EVIDENCE_EXTRACTION`, `INDEXING`, `SUMMARIZING`, `VERIFYING`, `DONE`
- **Transitions**: `QUEUED -> RUNNING -> (COMPLETED | PARTIAL_SUCCESS | FAILED | CANCELLED)`

---

## 3. Initial 11 Endpoints (+ Health & Controlled Page Asset Endpoints)

### 3.0 `GET /api/v1/health` & `GET /api/v1/ready`
Liveness and dependency readiness probes (`shared/api-contracts/health.schema.json`).
- `GET /api/v1/health` (`200 OK`): `{ "status": "ok", "service": "document-intelligence-api", "version": str, "integrity_mode": str, "timestamp": iso8601 }`.
- `GET /api/v1/ready` (`200 OK` or `503 Service Unavailable`): `{ "status": "ready" | "degraded", "checks": { "database": { "status": ..., "detail": ... }, "storage": { "status": ..., "detail": ... } }, "timestamp": iso8601 }`.

### 3.1 `POST /api/v1/workspaces`
Create a document workspace.
- **Request (`application/json`)**:
  - `name` (`string`, required, 1–255 chars)
  - `description` (`string | null`, optional, max 2000 chars)
  - `config` (`object`, optional: `embedding_model`, `llm_model`, `ocr_mode` in `["auto","always","never"]`)
- **Response (`201 Created`)**: `{ "id": uuid, "name": str, "description": str|null, "status": "ACTIVE", "config": {...}, "created_at": iso8601, "updated_at": iso8601 }`

### 3.2 `POST /api/v1/documents/upload`
Upload one or more heterogeneous documents (`pdf`, `docx`, `xlsx`, `csv`, `txt`, `png`, `jpg`, `jpeg`, `tiff`) into a workspace and enqueue async ingestion.
- **Request (`multipart/form-data`)**:
  - `workspace_id` (`uuid`, required)
  - `files` (`file[]`, required, 1–50 files per request, each `<= MAX_UPLOAD_FILE_MB`; combined bytes `<= MAX_UPLOAD_BATCH_MB`)
  - `force_ocr` (`boolean`, optional, default `false`)
  - `allow_duplicate` (`boolean`, optional, default `false`) — bypasses `409 CONFLICT` on duplicate SHA-256 checksum within the workspace
- **Validation**: Verify magic bytes/container signature + extension match allowed set; compute SHA-256 checksum; persist raw file under UUID storage key before queueing ingestion (`EXECUTION_MODE=inprocess` FastAPI `BackgroundTasks` invoking `ingestion_runner` in Phase 1, or `EXECUTION_MODE=celery` worker queue in Phase 2+). Always returns `ingestion_status: "PENDING"` in `202 Accepted`; never pretends synchronous completion. If OCR runtime is unavailable in Phase 1, scanned pages are explicitly marked `FAILED` in `coverage_records` rather than silently dropped.
- **Response (`202 Accepted`)**:
  ```json
  {
    "workspace_id": "uuid",
    "documents": [
      {
        "document_id": "uuid",
        "filename": "annual_report.pdf",
        "mime_type": "application/pdf",
        "file_size_bytes": 4192000,
        "sha256_checksum": "...",
        "ingestion_status": "PENDING",
        "job_id": "uuid"
      }
    ]
  }
  ```

### 3.3 `GET /api/v1/documents/{id}` (& Controlled Asset Routes)
Retrieve document metadata, ingestion status, and page-level summary list.
- **Path Param**: `id` (`uuid`)
- **Query Params**: `include_pages` (`bool`, default `true`), `page_offset` (`int >= 0`, default `0`), `page_limit` (`int 1..200`, default `50`)
- **Response (`200 OK`)**: Document metadata + `pages[]` (`page_id`, `page_number`, `sheet_name`, `extraction_method`, `width`, `height`, `rendered_image_url`, `ocr_confidence`, `element_count`). Raw storage paths are never returned; `rendered_image_url` resolves through the controlled API below.
- **Controlled Asset Routes**:
  - `GET /api/v1/documents/{id}/pages/{page_number}/image` (`200 OK`, `image/png`, or `404 NOT_FOUND`) — serves the rendered page PNG bytes from the configured `StorageBackend`.
  - `GET /api/v1/documents/{id}/content` (`200 OK`, original MIME type, or `404 NOT_FOUND`) — streams/returns the original uploaded document bytes via `StorageBackend`.

### 3.4 `GET /api/v1/jobs/{id}`
Poll asynchronous ingestion, summarization, conflict scan, or evaluation job progress.
- **Path Param**: `id` (`uuid`)
- **Response (`200 OK`)**: `{ "id": uuid, "workspace_id": uuid, "document_id": uuid|null, "job_type": str, "status": str, "current_stage": str, "progress_percent": float, "total_units": int, "processed_units": int, "failed_units": int, "error_details": object|null, "started_at": iso8601|null, "completed_at": iso8601|null, "created_at": iso8601 }`

### 3.5 `GET /api/v1/workspaces/{id}/coverage`
Return workspace-wide and per-document page coverage manifest (`coverage_records`).
- **Path Param**: `id` (`uuid`, workspace ID)
- **Response (`200 OK`)**:
  - `workspace_id`, `total_documents`, `total_pages`, `indexed_pages`, `ocr_applied_pages`, `skipped_pages`, `failed_pages`, `coverage_percentage` (`0.0..100.0`)
  - `documents[]`: per-document coverage breakdown + `failed_or_skipped_items[]` (`page_number`, `sheet_name`, `status`, `error_reason`).

### 3.6 `POST /api/v1/summaries/generate`
Trigger 3-level hierarchical summarization (Page Batch -> Document -> Collection + Coverage Manifest + Claim Verification) for a workspace or subset of documents.
- **Request (`application/json`)**:
  - `workspace_id` (`uuid`, required)
  - `document_ids` (`uuid[] | null`, optional — defaults to all indexed documents in workspace)
  - `title` (`string`, optional, default `"Collection Summary"`)
  - `include_conflicts` (`boolean`, default `true`)
  - `strict_verification` (`boolean`, default `true`)
- **Validation**: Fails with `422` if workspace has zero indexed pages.
- **Response (`202 Accepted`)**: `{ "summary_id": uuid, "job_id": uuid, "status": "QUEUED" }`

### 3.7 `GET /api/v1/summaries/{id}`
Retrieve a generated Level 3 `collection_summaries` record along with Level 2 `document_summaries`, verified `claims`, `citations`, and `coverage_manifest`.
- **Path Param**: `id` (`uuid`, `collection_summaries.id`)
- **Response (`200 OK`)**: Full hierarchical summary object, `coverage_manifest`, `document_summaries[]`, and `claims[]` (each with `verification_status` and `citations[]`).

### 3.8 `POST /api/v1/questions/ask`
Execute evidence-first hybrid retrieval (PostgreSQL FTS + pgvector -> RRF -> cross-encoder rerank), generate grounded response, verify every claim against source pages, and return structured claims + citations.
- **Request (`application/json`)**:
  - `workspace_id` (`uuid`, required)
  - `question` (`string`, required, 3–2000 chars)
  - `document_ids` (`uuid[] | null`, optional scope filter)
  - `top_k` (`int`, optional, `1..30`, default `10`)
  - `strict_verification` (`boolean`, optional, default `true`)
- **Response (`200 OK`)**:
  - `query_id` (`uuid`), `workspace_id` (`uuid`), `question` (`str`)
  - `answer_text` (`str`)
  - `insufficient_evidence` (`boolean`) — `true` if no supporting evidence exists (never fabricates citations)
  - `claims[]`: `{ "claim_id": uuid, "claim_text": str, "verification_status": str, "confidence": float, "citations": [ { "citation_id": uuid, "document_id": uuid, "document_name": str, "page_number": int, "element_id": uuid|null, "evidence_id": uuid|null, "quoted_text": str, "location_metadata": object } ] }`
  - `related_conflict_ids[]`, `latency_ms` (`int`)

### 3.9 `GET /api/v1/citations/{id}`
Inspect full provenance for a single citation — exact `document_id`, `page_number`, rendered page image URL, bounding-box/spreadsheet coordinates, linked 14-field `evidence_record`, and surrounding page text context for exact-page PDF viewer highlighting.
- **Path Param**: `id` (`uuid`, `citations.id`)
- **Response (`200 OK`)**: Complete citation object + `evidence_record` (14 fields) + `page_context` (`rendered_image_url`, `width`, `height`, `excerpt_window`).

### 3.10 `GET /api/v1/conflicts/{workspace_id}`
List detected contradictions in a workspace, preserving **both** conflicting `evidence_records` (`evidence_a`, `evidence_b`).
- **Path Param**: `workspace_id` (`uuid`)
- **Query Params**: `severity` (`CRITICAL|HIGH|MEDIUM|LOW`), `status` (`OPEN|ACKNOWLEDGED|RESOLVED_EXPLAINED`), `limit` (`1..100`), `offset` (`>=0`)
- **Response (`200 OK`)**: `{ "workspace_id": uuid, "total": int, "conflicts": [ { "id": uuid, "conflict_type": str, "detection_method": str, "severity": str, "description": str, "resolution_status": str, "evidence_a": <14-field EvidenceRecord>, "evidence_b": <14-field EvidenceRecord>, "metadata": object } ] }`

### 3.11 `GET /api/v1/evaluations/{id}`
Retrieve benchmark and comparison results (Baseline Chunk-and-Summarize RAG vs. Evidence-First Pipeline) generated by the QA/Evaluation harness.
- **Path Param**: `id` (`uuid` or run slug `^[a-zA-Z0-9_-]{3,64}$`)
- **Response (`200 OK`)**: `{ "evaluation_id": str, "workspace_id": uuid, "integrity_mode": str, "generated_at": iso8601, "dataset_summary": {...}, "baseline_rag_metrics": {...}, "evidence_first_metrics": {...}, "performance_benchmarks": { "qa_p95_ms": float, "summarization_total_ms": float, "ingestion_1000p_ms": float|null }, "executed": true }`
- **Integrity Rule**: Must return `404` if no real executed evaluation artifact exists; never return fabricated or hardcoded metrics.

---

## 4. Windows Desktop & Grok Extensions (`/api/v1`)

Existing endpoints `3.0`–`3.5` and document asset routes remain unchanged and backwards-compatible. The endpoints below power the 6 desktop workflows and Grok API integration:

### 4.1 Workspaces & Jobs Management
- `GET /api/v1/workspaces` -> `{ "workspaces": [WorkspaceResponse & { "document_count": int, "total_pages": int }] }`
- `GET /api/v1/jobs?workspace_id=&limit=` -> `{ "jobs": ProcessingJobStatusResponse[] }`
- `POST /api/v1/jobs/{job_id}/cancel` -> Cancels `QUEUED` or cooperatively stops `RUNNING` job (`{ "job_id": uuid, "status": "CANCELLED" | str, "cancelled": bool }`)

### 4.2 Document Library, Page Content, In-Doc Search & Deletion
- `GET /api/v1/documents?workspace_id=&search=&status=&file_extension=&limit=&offset=` -> `{ "items": DocumentLibraryItem[], "total": int }`
- `GET /api/v1/documents/{id}/pages/{page_number}` -> Full page view (`raw_text`, `rendered_image_url`, `ocr_confidence`, `elements[]` with `bbox` and `spreadsheet_ref` tables/cells)
- `GET /api/v1/documents/{id}/search?q=...` -> In-document matches `{ "document_id": uuid, "query": str, "matches": [{ "page_number": int, "sheet_name": str|null, "element_id": uuid|null, "snippet": str }] }`
- `DELETE /api/v1/documents/{id}?delete_remote_files=true` -> Deletes local DB records & local files, and when requested calls `DELETE /v1/files/{file_id}` for tracked xAI files (`{ "document_id": uuid, "local_deleted": bool, "remote_files_deleted": str[], "remote_files_failed": object[] }`)

### 4.3 Intelligence & Analysis (Grok + Local CitationValidator)
All intelligence responses validate citations locally before returning: each citation `{ "document_id": uuid, "filename": str, "page_number": int|null, "sheet_name": str|null, "cell_ref": str|null, "quoted_text": str, "verification_status": "VERIFIED"|"PARTIALLY_SUPPORTED"|"UNSUPPORTED" }`.
- `POST /api/v1/summaries/generate` -> Request `{ "workspace_id": uuid, "document_id"?: uuid, "document_ids"?: uuid[], "detail_level": "brief"|"standard"|"detailed", "transmission_consent": bool }` -> Synchronous-friendly or persisted `SummaryDetailResponse` (`executive_summary`, `section_summaries[]`, `key_findings[]`, `important_dates[]`, `important_figures[]`, `entities[]`, `action_items[]`, `conclusions[]`, `citations[]`, `insufficient_evidence`, `usage`).
- `GET /api/v1/summaries?workspace_id=&document_id=` -> List persisted summaries for Library / Intelligence reload.
- `GET /api/v1/summaries/{id}` -> Retrieve persisted summary by ID.
- `POST /api/v1/questions/ask` -> Request `{ "workspace_id": uuid, "document_ids": uuid[], "question": str, "conversation_id"?: uuid, "transmission_consent": bool }` -> Returns `{ "conversation_id": uuid, "message_id": uuid, "answer_text": str, "insufficient_evidence": bool, "citations": VerifiedCitation[], "usage": AIUsageSummary, "latency_ms": int }`.
- `GET /api/v1/conversations?workspace_id=` & `GET /api/v1/conversations/{conversation_id}` -> List and reload persisted Q&A conversations & messages.
- `POST /api/v1/workspaces/{workspace_id}/compare` -> Request `{ "document_ids": uuid[], "focus_topic"?: str, "transmission_consent": bool }` -> Combined comparison (`common_themes[]`, `comparisons[]`, `important_dates[]`, `numerical_comparisons[]`, `contradictions[]` preserving both sources `source_a` & `source_b`, `insufficient_evidence`, `usage`).
- `GET /api/v1/conflicts/{workspace_id}` -> Persisted contradiction list for the workspace.

### 4.4 Settings, Credentials & Usage Telemetry
- `GET /api/v1/settings` -> `{ "api_key_configured": bool, "api_key_last4": str|null, "credential_backend": str, "selected_model": str, "available_models": string[], "storage_path": str, "database_path": str, "execution_mode": str, "require_transmission_consent": bool, "auto_delete_remote_files": bool, "usage_summary": UsageTotalsDTO }` (NEVER emits raw secret)
- `PUT /api/v1/settings` -> Updates `selected_model`, `storage_path`, `require_transmission_consent`, `auto_delete_remote_files`, and optionally `api_key` (stores in Windows Credential Manager) or `clear_api_key: true`.
- `POST /api/v1/settings/test-grok` -> Tests Grok connection (`{ "api_key"?: str, "model"?: str }`) -> `{ "ok": bool, "model": str, "latency_ms": int, "message": str }` (never echoes API key).
- `POST /api/v1/documents/{document_id}/remote-files/cleanup` -> Deletes remote xAI `file_id`s associated with a local document while keeping the document intact locally.

