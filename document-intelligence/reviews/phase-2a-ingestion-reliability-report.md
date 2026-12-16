# Phase 2A — Durable Document Processing and Ingestion Reliability Report

- **Branch**: `develop`
- **Base Commit (Phase 1.1)**: `ce6609b0e09c784d5444c251db4021303d57bd9d`
- **Phase 2A Implementation Commit**: `955a2ca9be40daf7cb33fa5a3b831cdae1394345`
- **Status**: COMPLETE (Pending Project-Owner Review; Phase 2B not started)

---

## 1. Executive Summary

Phase 2A hardened the existing document ingestion pipeline against large multi-batch PDFs, duplicate Celery task deliveries, transient infrastructure failures, permanent extraction failures, worker interruptions, and partial page failures without altering the existing PostgreSQL/pgvector schema or adding new infrastructure services.

Key deliverables verified against both the isolated SQLite test suite (`61 passed, 4 skipped`) and live PostgreSQL 16 + `pgvector` + Redis 7 + live Celery `--pool=solo` worker tests (`4 passed`, including 60-page multi-batch PDF ingestion, duplicate live task delivery, and mid-batch resume from page 26):

- Batch-streaming PDF extraction (`INGESTION_BATCH_PAGES=25` default) using direct filesystem path streaming (`fitz.open(str(file_path))`) and per-batch commits.
- Bounded exponential-backoff Celery retries with `acks_late`, `task_reject_on_worker_lost`, `worker_prefetch_multiplier=1`, and configurable soft/hard task time limits.
- Row-locked (`SELECT ... FOR UPDATE`), idempotent task execution preventing duplicate `pages` or `coverage_records` and skipping already-completed pages on resume.
- Enforced `ProcessingJob` state transitions via `app/workers/job_state.py`.
- Safe structured JSON observability logs emitting `job_id`, `document_id`, `task_id`, `stage`, `page_range`, `retry_count`, `failure_reason`, and `duration_ms` without logging document contents or secrets.

---

## 2. Existing Architecture Inspected

Inspected across the existing Phase 1 / Phase 1.1 repository:

- Configuration and logging: `backend/app/core/config.py`, `backend/app/core/logging.py`, `.env.example`
- Storage and extraction routing: `backend/app/services/document/storage.py`, `backend/app/services/document/router.py`, `backend/app/services/document/pipeline.py`, `backend/app/services/extraction/pdf_extractor.py`
- Worker and Celery integration: `backend/app/workers/celery_app.py`, `backend/app/workers/ingestion_runner.py`
- ORM constraints and API routes: `backend/app/models/entities.py`, `backend/app/api/v1/documents.py`, `backend/app/api/v1/workspaces.py`, `backend/app/schemas/workspaces.py`
- Existing tests: `backend/tests/conftest.py`, `backend/tests/test_api_integration.py`, `backend/tests/test_extraction_pipeline.py`, `backend/tests/test_postgres_redis_integration.py`

---

## 3. Problems Identified

1. **Whole-document memory & single monolithic commit**: `ingestion_runner.py` loaded full document bytes via `storage.read_bytes(...)` and accumulated all extracted pages and elements in memory before performing one full delete-and-reinsert at the end.
2. **Non-resumable retries**: `_run_sync_session` and `_run_async_session` unconditionally deleted all existing `CoverageRecord`, `DocumentElement`, and `Page` rows for `document_id`, discarding previously completed batch progress on retry.
3. **Missing Celery reliability controls**: `celery_app.py` lacked `task_acks_late`, `task_reject_on_worker_lost`, `worker_prefetch_multiplier=1`, soft/hard time limits, retry exception binding, and exponential retry backoff.
4. **No transient vs. permanent failure distinction**: Transient errors (e.g., DB disconnects, timeouts, soft time limits) were collapsed straight to `FAILED` without retry when executing in Celery, whereas retryable/permanent semantics needed clear separation.
5. **Unenforced job state machine & mid-batch coverage distortion**:
   - `ProcessingJob.status` assignments had no state-transition guard against illegal transitions such as `COMPLETED -> RUNNING` or `CANCELLED -> COMPLETED`.
   - `GET /api/v1/workspaces/{id}/coverage` computed `doc_total = len(doc_records) if doc_records else doc.page_count`, which inflated mid-batch progress (e.g., 25 committed pages of a 65-page PDF reported as 100% covered until remaining batches committed).
6. **Constraint and module pitfalls caught during testing**:
   - `processing_jobs.current_stage` enforces `ck_jobs_current_stage` (`'QUEUED', 'UPLOADED', 'PARSING', 'OCR', 'EVIDENCE_EXTRACTION', 'INDEXING', 'SUMMARIZING', 'VERIFYING', 'DONE'`), so retry-wait metadata is persisted in `error_details["retry_stage"] = "RETRY_WAIT"` while keeping DB `current_stage = "PARSING"`.
   - `app.workers.celery_app` exports a `Celery` instance named `celery_app`, shadowing the submodule attribute when imported via `from app.workers import celery_app`.

---

## 4. Changes Implemented

- **Settings & Env Configuration** (`config.py`, `.env.example`): Added `CELERY_TASK_MAX_RETRIES`, `CELERY_RETRY_BACKOFF_BASE_SECONDS`, `CELERY_RETRY_BACKOFF_MAX_SECONDS`, `CELERY_TASK_SOFT_TIME_LIMIT_SECONDS`, `CELERY_TASK_TIME_LIMIT_SECONDS`, `CELERY_WORKER_PREFETCH_MULTIPLIER`, `CELERY_TASK_ACKS_LATE`, `CELERY_TASK_REJECT_ON_WORKER_LOST`.
- **Safe Structured Logging** (`logging.py`, `ingestion_runner.py`): Extended `JsonLogFormatter` with `SAFE_OBSERVABILITY_FIELDS` (`job_id`, `document_id`, `task_id`, `stage`, `page_range`, `retry_count`, `failure_reason`, `duration_ms`) and added `_log_ingestion_event` avoiding document text or secret fields.
- **Local Path Streaming** (`storage.py`, `pdf_extractor.py`, `pipeline.py`):
  - Added `StorageBackend.resolve_local_path` and `LocalStorageBackend.resolve_local_path`.
  - Updated `extract_pdf` to accept `file_path`, `skip_pages`, and `batch_callback`, opening local PDFs directly via `fitz.open(str(file_path))`, flushing batch-local DTOs per `batch_size` pages, and skipping already-completed pages on resume.
  - Updated `DocumentProcessingPipeline.process_bytes` to detect PDF headers from the first 32 bytes when `file_path` is provided so large PDFs do not load full bytes into RAM.
- **Job State Machine** (`job_state.py`): Implemented `TERMINAL_JOB_STATUSES`, `NON_RETRYABLE_TERMINAL_STATUSES`, `ALLOWED_JOB_TRANSITIONS`, `InvalidJobStateTransitionError`, `validate_job_transition`, and `transition_job_state`.
- **Durable Batched Runner** (`ingestion_runner.py`):
  - Added `TransientIngestionError`, `PermanentIngestionError`, `classify_ingestion_exception`, and `finalize_failed_job`.
  - Enforced `with_for_update()` locking on `ProcessingJob` and `Document`, idempotent short-circuit for `COMPLETED`/`CANCELLED` jobs and already-`INDEXED` documents (when `allow_reprocess=False`), per-batch upsert replacement scoped strictly to `batch_page_numbers`, non-PDF batch chunking, and strict final status resolution (`COMPLETED` only when `failed_units == 0` and `remaining_units == 0`, else `PARTIAL_SUCCESS` or `FAILED`).
- **Celery Reliability & Backoff** (`celery_app.py`): Configured `task_acks_late`, `task_reject_on_worker_lost`, `worker_prefetch_multiplier=1`, time limits, bound `ingest_document_task` retrying `TransientIngestionError` / `SoftTimeLimitExceeded` with bounded exponential backoff + jitter (`compute_retry_countdown`), and finalizing `FAILED` on `MaxRetriesExceededError` without retrying permanent errors.
- **Accurate Coverage During Partial/Mid-Batch Runs** (`workspaces.py`): Updated `doc_total = max(doc.page_count, len(doc_records))` preserving `workspaces.schema.json` contract parity (`additionalProperties: false`).

---

## 5. Files Modified

Modified in `document-intelligence/`:
- `.env.example`
- `backend/app/api/v1/workspaces.py`
- `backend/app/core/config.py`
- `backend/app/core/logging.py`
- `backend/app/services/document/pipeline.py`
- `backend/app/services/document/storage.py`
- `backend/app/services/extraction/pdf_extractor.py`
- `backend/app/workers/celery_app.py`
- `backend/app/workers/ingestion_runner.py`
- `backend/tests/test_postgres_redis_integration.py`

Added in `document-intelligence/`:
- `backend/app/workers/job_state.py`
- `backend/tests/test_phase2a_reliability.py`
- `reviews/phase-2a-ingestion-reliability-report.md`

---

## 6. Database Migrations

None required or applied. The existing Phase 1 schema (`backend/migrations/versions/0001_initial_schema.py`) already defines `UNIQUE (document_id, page_number)` on `pages` and `coverage_records`, `ProcessingJob.status` (`QUEUED`, `RUNNING`, `PARTIAL_SUCCESS`, `COMPLETED`, `FAILED`, `CANCELLED`), `error_details` JSONB, and `CoverageRecord.status` (`PENDING`, `INDEXED`, `OCR_APPLIED`, `SKIPPED`, `FAILED`).

---

## 7. Celery Reliability Behavior

- **Worker & Broker Settings**:
  - `task_acks_late=True` (`CELERY_TASK_ACKS_LATE`)
  - `task_reject_on_worker_lost=True` (`CELERY_TASK_REJECT_ON_WORKER_LOST`)
  - `worker_prefetch_multiplier=1` (`CELERY_WORKER_PREFETCH_MULTIPLIER`)
  - `task_soft_time_limit=600` (`CELERY_TASK_SOFT_TIME_LIMIT_SECONDS`)
  - `task_time_limit=660` (`CELERY_TASK_TIME_LIMIT_SECONDS`)
- **Retry Policy**:
  - `TransientIngestionError` (`ConnectionError`, `TimeoutError`, SQLAlchemy `OperationalError`/`InterfaceError`, transient `OSError`, Celery `SoftTimeLimitExceeded`) triggers `self.retry(exc=..., countdown=compute_retry_countdown(...), max_retries=...)` using bounded exponential backoff (`min(base * 2^retry_count, max_seconds)` with jitter, defaults `base=5s`, `max=120s`, `max_retries=3`).
  - Retry exhaustion (`MaxRetriesExceededError` or `retry_count >= configured_max_retries`) invokes `finalize_failed_job(...)` so `ProcessingJob` and `Document` transition cleanly to `FAILED` while preserving already-committed batches.
  - `PermanentIngestionError` (`UnsupportedFormatError`, `FileNotFoundError`, `ValueError`, PyMuPDF stream/format errors, `IntegrityError`, `InvalidJobStateTransitionError`) marks `FAILED` on the first attempt with `retryable=False` and does not retry.
  - Missing `ProcessingJob` / `Document` rows raise `ValueError` before ingestion starts so Celery records `FAILURE` as verified by `test_postgres_redis_integration.py`.
- **Redis Dispatch Failure**:
  - In `upload_documents` (`EXECUTION_MODE != "inprocess"`), broker dispatch errors mark un-enqueued `ProcessingJob` and `Document` records as `FAILED` and return HTTP `503` (`DependencyUnavailableError`).

---

## 8. Idempotency Strategy

1. Row locks (`SELECT ... FOR UPDATE` on PostgreSQL; no-op in SQLite single-writer transactions) serialize concurrent delivery on `(ProcessingJob, Document)`.
2. Jobs in `NON_RETRYABLE_TERMINAL_STATUSES` (`COMPLETED`, `CANCELLED`) short-circuit immediately before opening files or deleting/inserting rows.
3. New `QUEUED` jobs for an already-`INDEXED` document whose persisted `coverage_records` match `page_count` with zero failed/remaining units short-circuit to `COMPLETED` unless `allow_reprocess=True`.
4. Explicit reprocessing (`allow_reprocess=True`) deletes prior `CoverageRecord`, `DocumentElement`, and `Page` rows for that document before re-extracting.
5. Per-batch writes delete/replace rows scoped strictly to `page_number IN batch_page_numbers`, enforcing `UNIQUE (document_id, page_number)` without disturbing earlier committed batches.

---

## 9. Large-Document Batching Strategy

- Default `INGESTION_BATCH_PAGES=25` (configurable via settings/environment).
- Local storage PDFs open via `fitz.open(str(file_path))` instead of loading full PDF bytes into memory.
- `extract_pdf` yields each batch of up to `batch_size` pages to `batch_callback`, updates/commits `Page`, `DocumentElement`, `CoverageRecord`, `Document.page_count`, and `ProcessingJob` counters in PostgreSQL/SQLite, clears batch lists, and invokes `gc.collect()` between batches.
- On resume (`RUNNING`, `FAILED`, or `PARTIAL_SUCCESS` retry), persisted `coverage_records` with status in `{"INDEXED", "OCR_APPLIED", "SKIPPED"}` populate `skip_pages` so completed pages are neither deleted nor re-extracted.

---

## 10. Page Coverage Behavior

- Every extracted page persists one `CoverageRecord` with status `INDEXED`, `OCR_APPLIED`, `SKIPPED`, or `FAILED`.
- `total_units` accounts for expected `page_count` across interrupted/partial documents (`max(expected_total_units, completed_ok + failed_count)`), preventing `WorkspaceCoverageResponse` from overstating coverage while batches remain.
- `ProcessingJob` resolves to `COMPLETED` (`Document.ingestion_status="INDEXED"`) **only** when `effective_total > 0`, `failed_units == 0`, and `remaining_units == 0`.
- Mixed outcomes resolve to `PARTIAL_SUCCESS`; zero completed units with failures/remaining or empty 0-page PDFs resolve to `FAILED`.

---

## 11. Test Results

### A. Unit, State Machine & Isolated SQLite Suite (No External Infra)

- Command: `cd document-intelligence\backend; .\.venv\Scripts\pytest.exe -v`
- Result: **61 passed, 4 skipped, 0 failed** (5 warnings, duration `90.18s`).
- Breakdown:
  - `tests/test_phase2a_reliability.py`: **11 passed** (covering all 12 Phase 2A scenarios plus safe structured JSON logging verification; `Mock`/`monkeypatch` isolated to broker/flaky/crash simulation helpers).
  - Existing API integration, extraction pipeline, migrations, provenance integrity, and schema parity suites: **50 passed**.
  - `tests/test_postgres_redis_integration.py`: **4 skipped** when `PG_VERIFY_*` unset (intentional separation).

### B. Live Infrastructure Suite (PostgreSQL 16 + `pgvector` + Redis 7 + Live Celery `--pool=solo` Worker)

- Command:
  ```powershell
  cd document-intelligence\backend
  $env:PG_VERIFY_SYNC_URL='postgresql+psycopg://doc_intel_user:CHANGE_ME_LOCAL_ONLY@127.0.0.1:5432/doc_intel_verify'
  $env:PG_VERIFY_ASYNC_URL='postgresql+asyncpg://doc_intel_user:CHANGE_ME_LOCAL_ONLY@127.0.0.1:5432/doc_intel_verify'
  $env:REDIS_VERIFY_URL='redis://127.0.0.1:6379/0'
  $env:CELERY_VERIFY_BACKEND_URL='redis://127.0.0.1:6379/1'
  .\.venv\Scripts\pytest.exe -v tests/test_postgres_redis_integration.py
  ```
- Result: **4 passed, 0 failed, 0 skipped** (1 warning, duration `51.04s`).
- Live Phase 2A assertions verified inside `test_redis_and_live_celery_worker_dispatch_execution_and_failure`:
  - 60-page PDF uploaded via HTTP -> enqueued in Redis -> processed in batches (`INGESTION_BATCH_PAGES=25`) by real Celery worker subprocess (`--pool=solo`) -> persisted `60` pages & `60` coverage records in PostgreSQL `doc_intel_verify` -> `COMPLETED` / `INDEXED`.
  - Live duplicate Celery delivery (`ingest_document_task.delay(...)`) for completed job -> idempotent `60` pages & `60` coverage records (zero duplicates).
  - Live mid-batch resume: seeded `60`-page PDF with prior pages `1..25` persisted -> dispatched via Redis to live Celery worker -> resumed pages `26..60` without altering seeded page 1 -> `COMPLETED` with `60` total pages.

### C. Hygiene Check

- Command: `cd document-intelligence; git diff --check`
- Result: Exited with code `0` (no whitespace/conflict-marker issues).

---

## 12. Live Infrastructure Verification

- Docker Compose (`docker compose ps`):
  - `docintel-postgres` (`pgvector/pgvector:pg16`, port `127.0.0.1:5432`): Up & healthy.
  - `docintel-redis` (`redis:7-alpine`, port `127.0.0.1:6379`): Up & healthy.
- Verified against isolated database `doc_intel_verify` (existing user database untouched).
- Celery worker on Windows host verified with `--pool=solo` (`os.fork` unavailable on Win32); Linux containers in `docker-compose.yml` remain supported.

---

## 13. Remaining Limitations

1. Authentication and workspace authorization remain deferred per Phase 1 boundary (`trusted-local` deployment mode).
2. `DOCX`, `XLSX`, `CSV`, `TXT`, and single-image extractors still parse payloads into memory before batch DB persistence; streaming optimization targeted PDFs (the primary 1,000+ page collection bottleneck).
3. Non-local storage backends (`MinioS3StorageBackend`) fall back to `storage.read_bytes(...)` because `resolve_local_path` returns `None`.
4. Live Celery retries via real `worker_proc` were exercised by unit/mocked retry tests and live resume seeding; full time-delayed live Celery retry backoff wait inside the worker subprocess was not waited out to avoid slow `sleep` delays in automated runs.
5. Note on `alembic`: Alembic's default `fileConfig` disables pre-existing Python loggers unless `disable_existing_loggers=False` is set in `migrations/env.py`; `test_phase2a_reliability.py` explicitly ensures logger enabled state after migration tests.

---

## 14. Recommended Next Phase

Await project-owner review and approval of Phase 2A (`reviews/phase-2a-ingestion-reliability-report.md`). Upon approval, proceed to **Phase 2B — Advanced Document Extraction, OCR, Layout Analysis, and Structured Spreadsheet Processing** (Docling layout enrichment, PaddleOCR quality tuning, complex multi-sheet spreadsheet normalization, and extraction validation benchmarks).
