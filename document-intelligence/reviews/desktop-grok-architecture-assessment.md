# Architecture Assessment: Windows Desktop Application + Grok API

- **Date**: 2026-12-16
- **Branch**: `develop`
- **Baseline Phase 2A Commits**: Implementation `955a2ca9be40daf7cb33fa5a3b831cdae1394345`, Report `5623a41d56bd1fb204a53dce6b823dd4f0d434d0`
- **Stage**: Stage 1 — Architecture Assessment (No infrastructure deleted; no PostgreSQL data altered; no Phase 2B/Stage 2 source rewrites started)

---

## 1. Executive Summary & Completed Phase 2A Status

Phase 2A (**Durable Document Processing and Ingestion Reliability**) is complete and verified:
- **SQLite / Unit / Contract Suite**: `61 passed, 4 skipped, 0 failed` (including all 11 new Phase 2A reliability scenarios in `backend/tests/test_phase2a_reliability.py`).
- **Live PostgreSQL 16 (`pgvector`) + Redis 7 + Live Celery (`--pool=solo`) Suite**: `4 passed, 0 failed, 0 skipped` in `backend/tests/test_postgres_redis_integration.py` against isolated database `doc_intel_verify` (including 60-page multi-batch ingestion, duplicate Celery task delivery, and mid-batch resume from page 26).
- **Hygiene**: `git diff --check` clean (`0` errors).

**Strategic Architectural Finding**: The repository is at an ideal inflection point to pivot to a **Windows Desktop Application powered by the xAI Grok API**. The core Phase 1/2A backend (`workspaces`, `documents`, `jobs`, deterministic extractors, local storage, schema parity, and durable batch ingestion) is fully built and tested, while all cloud-oriented RAG subsystems (`evidence/`, `indexing/`, `retrieval/`, `summarization/`, `conflicts/`, `verification/`) and `frontend/` are currently empty `.gitkeep` scaffolds. Consequently, zero complex RAG or frontend code has to be thrown away or rewritten.

---

## 2. Current Architecture (Baseline Observed in Repo)

| Layer | Current Implementation | Observed State on Disk |
|---|---|---|
| **Desktop / Frontend** | `frontend/src/.gitkeep`, `frontend/tests/.gitkeep` | Empty scaffold; no `package.json`, React code, or desktop shell yet |
| **API Backend** | FastAPI (`backend/app/main.py`), `api/v1/{health,workspaces,documents,jobs}.py` | Working REST API: health/readiness, workspace create & coverage, multi-file upload, doc detail, rendered PNG & raw content serving, job polling |
| **Document Extraction** | `services/document/{router,pipeline,storage}.py`, `services/extraction/{pdf,docx,text}_extractor.py`, `services/tables/spreadsheet_extractor.py`, `services/ocr/paddle_adapter.py` | Complete deterministic parsing for PDF (PyMuPDF), DOCX (`python-docx`), XLSX/CSV (`openpyxl`/`csv`), TXT, images + rendered 150 DPI page PNGs + honest OCR fallback hook |
| **Workers / Async** | `workers/{celery_app,ingestion_runner,job_state}.py` | Durable 25-page batched PDF streaming, `skip_pages` resume, state machine, `inprocess` or `celery` modes |
| **Database** | `models/entities.py`, `core/database.py`, `migrations/versions/0001_initial_schema.py` | 14 ORM tables using dialect-portable `PortableUUID`, `PortableJSONB`, `PortableUUIDArray`, `PortableVector`, `PortableTSVector` supporting both PostgreSQL 16 and SQLite |
| **Intelligence** | `services/{evidence,indexing,retrieval,summarization,conflicts,verification}/` | Empty packages (`__init__.py` + `.gitkeep` only) |
| **Infrastructure** | `docker-compose.yml` (`postgres`, `redis`, `minio`, profiles) | Requires Docker Desktop + Redis + Postgres + Celery `--pool=solo` worker on Windows when in `celery` mode |

---

## 3. Target Windows Desktop Architecture + Grok API

```
+-------------------------------------------------------------------+
|  Windows Desktop App (Tauri v2 + React + TypeScript + WebView2)   |
|  - 6 Screens: Dashboard, Library, Viewer, Intelligence,           |
|    Multi-Doc Workspace, Settings                                  |
|  - Reads local PDF page PNGs & citations from 127.0.0.1 API       |
+-------------------------------+-----------------------------------+
                                | HTTP/JSON over 127.0.0.1:<port>
                                | (per-launch IPC bearer token)
+-------------------------------v-----------------------------------+
|  Local Python Sidecar Backend (FastAPI + Uvicorn)                 |
|  +---------------------------+  +------------------------------+  |
|  | Local Job Manager         |  | Extraction & Provenance      |  |
|  | (asyncio + thread/process |  | (PyMuPDF, python-docx,       |  |
|  |  pool; crash recovery)    |  |  openpyxl, local/Vision OCR) |  |
|  +-------------+-------------+  +--------------+---------------+  |
|                |                               |                  |
|  +-------------v-------------+  +--------------v---------------+  |
|  | SQLite (WAL mode) +       |  | AI Provider Layer            |  |
|  | AppData Local File Store  |  | (ai_providers/grok_provider) |  |
|  | + Local Citation Verifier |  | + Windows Credential Manager |  |
|  +---------------------------+  +--------------+---------------+  |
+------------------------------------------------+------------------+
                                                 | HTTPS (explicit user consent)
                                                 v
                                    xAI API (https://api.x.ai/v1)
                                    - POST /v1/files, DELETE /v1/files/{id}
                                    - POST /v1/responses (attachment_search,
                                      Structured Outputs, Vision)
```

---

## 4. Component Mapping (Reuse / Adapt / Remove Later / Replace / New)

### A. Reuse As-Is (High Value Preserved)
- **Extraction & Routing Pipeline**: `router.py`, `pipeline.py`, `pdf_extractor.py`, `docx_extractor.py`, `text_extractor.py`, `spreadsheet_extractor.py`, `paddle_adapter.py`, `extraction_dto.py`.
- **SQLAlchemy Models & Dialect Portability**: `PortableUUID`, `PortableJSONB`, `PortableUUIDArray`, `PortableVector`, `PortableTSVector` in `core/database.py` and core entities in `models/entities.py`.
- **Existing API Endpoints & Contracts**: `health.py`, `workspaces.py`, `documents.py` (upload, metadata, `/content`, `/pages/{n}/image`), `jobs.py`, `errors.py`, `logging.py`.
- **Durable Batch Runner Core**: `_persist_batch_*`, `job_state.py`, `skip_pages` resume, and per-page `CoverageRecord` integrity in `ingestion_runner.py`.

### B. Adapt for Desktop & Grok
- **Storage Backend (`services/document/storage.py`)**: Default `LOCAL_STORAGE_PATH` on Windows to `%LOCALAPPDATA%\DocumentIntelligence\storage\` (configurable in Settings), with clean cascade cleanup on user document deletion.
- **Database Engine (`core/database.py`)**: Default to local SQLite file under `%LOCALAPPDATA%\DocumentIntelligence\db\doc_intel.db` with `PRAGMA foreign_keys=ON;`, `PRAGMA journal_mode=WAL;`, and `PRAGMA busy_timeout=5000;` while preserving PostgreSQL compatibility for regression tests.
- **Backend Binding & CORS (`main.py`, `core/config.py`)**: Bind strictly to `127.0.0.1` (prefer ephemeral port passed to the desktop shell on launch), restrict CORS to Tauri/local origins (`tauri://localhost`, `http://tauri.localhost`, dev `http://localhost:5173`), and enforce a per-launch local IPC secret header.
- **OCR / Scanned PDF Handling**: Keep optional local `PaddleOCRAdapter`, and add an opt-in **Grok Vision OCR fallback** using already-rendered page PNGs when local `paddleocr` is not installed (avoiding 1–2 GB PaddlePaddle runtime bloat in the Windows installer).

### C. Propose for Removal / Deprecation (Only After Replacement Verified in Stages 3–4)
- **Redis + Celery + `docker-compose.yml` runtime dependency**: Unnecessary operational overhead for a single-user Windows desktop app (`prefork` fails on Windows and forces `--pool=solo` + separate broker processes). Keep intact until `LocalJobManager` passes Stage 3/4 reliability parity tests.
- **pgvector / Self-hosted Embeddings / Cross-Encoder Reranking**: Deferred and omitted unless real-world multi-document Grok limits fail acceptance benchmarks.
- **MinIO Object Storage (`minio` profile)**: Replace with Windows local filesystem storage as default desktop path.

### D. Replace / New Components Required
1. **Desktop Shell + React UI (`frontend/`, `src-tauri/`)**: React + TypeScript + Vite SPA hosted inside Tauri v2, implementing the 6 required screens + clickable exact-page PDF/page-preview citation navigation.
2. **AI Provider Abstraction (`backend/app/ai_providers/` — cleanly mapped in existing `app/` package)**: `base.py`, `provider_config.py`, `grok_provider.py`, plus credential wrapper backed by Windows Credential Manager (`keyring`). (Note: Keep package inside `backend/app/ai_providers/` to match `pyproject.toml` `include = ["app*"]`, or expose re-export at `backend/ai_providers/` if needed.)
3. **Local Job Manager (`backend/app/workers/local_job_manager.py`)**: Asyncio + bounded worker pool supporting multi-file queueing, live progress polling, cancellation (`POST /api/v1/jobs/{id}/cancel`), and interrupted-job recovery on desktop startup.
4. **Local Citation Validator (`backend/app/services/verification/citation_validator.py`)**: Validates every Grok-returned claim and citation against locally stored `documents`, `pages`, and `document_elements` so ungrounded/hallucinated page references are never presented as verified facts.
5. **Remote File Lifecycle & Token Usage Store**: New local tables/migrations (Stage 4) for `ai_remote_files` (tracking `document_id` <-> xAI `file_id`, `expires_after`, upload timestamp, deletion status) and `ai_usage_logs` (input, cached, output, reasoning tokens, estimated cost).
6. **Additional REST APIs**: Workspace/Document list, search/filter, delete (local vs remote xAI file delete choice), document/multi-document summarize, single/multi-document Q&A, contradiction analysis, usage & settings/connection test endpoints.

---

## 5. Desktop Framework Feasibility Decision (Tauri v2 vs Electron)

### Observed Local Toolchain State
- OS: Windows (x64)
- **Microsoft Edge WebView2 Runtime**: **Installed** (`159.0.4402.55` detected in registry)
- **Node.js / npm**: **Installed** (`node v24.19.0`, `npm 11.17.0`)
- **Python**: **Installed** (`3.14.6`, `.venv` with `fastapi`, `uvicorn`, `pymupdf`, `openpyxl`, `python-docx`)
- **Rust Toolchain (`rustc`, `cargo`)**: **NOT installed** on this workstation yet

### Trade-Off Comparison

| Criterion | Tauri v2 (Recommended) | Electron (Fallback) |
|---|---|---|
| **Installer & Footprint** | ~10–25 MB shell (reuses built-in Windows WebView2 `159.0.4402.55`) + Python sidecar | ~150+ MB Chromium + Node bundle + Python sidecar |
| **Idle Memory Usage** | ~50–100 MB WebView2 process (leaves RAM headroom for PyMuPDF multi-page PDFs) | ~300–500 MB multi-process Chromium |
| **Python Backend Lifecycle** | Native Rust Sidecar / `Command` management spawns bundled FastAPI server on dynamic loopback port and terminates cleanly on window close | Node `child_process` spawning; needs careful orphan process cleanup on Windows crashes |
| **Security Posture** | Strict Tauri v2 capability permissions, no Node runtime in renderer | Requires careful `contextIsolation`, `sandbox`, disabling `nodeIntegration` |
| **Existing Code Compatibility** | `frontend/` is completely empty (`.gitkeep` only) -> zero Electron migration cost | Zero migration cost either |
| **Build Prerequisites** | **Blocker until Stage 3**: Requires installing `rustup` (`rustc` + `cargo`) & MSVC C++ Build Tools on build machine | Ready immediately with `node v24.19.0` |

**Decision**: **Adopt Tauri v2 + React + TypeScript** as the primary desktop shell, contingent on verifying `rustup` + MSVC C++ Build Tools installation at the start of Stage 3. Retain **Electron** strictly as the fallback if Rust compilation/packaging cannot be provisioned on the target Windows build machine.

---

## 6. Grok API Integration Findings (Official xAI Docs Survey)

Surveyed from `docs.x.ai` documentation on 2026-12-16 (exact live behavior still to be verified with an actual API key in Stage 2):

1. **Endpoints & SDK**:
   - Base URL: `https://api.x.ai/v1`
   - Primary endpoint: **Responses API** (`POST /v1/responses`), supporting stateful/turn-based context, automatic server-side **`attachment_search`** when `input_file` (`file_id`) is supplied, prompt prefix caching (`prompt_cache_key`), and strict **Structured Outputs** via JSON Schema / Pydantic (`response_format` / text format).
   - Python SDK options: Official `xai-sdk` (`client.files.upload`, `client.chat.create`, `user(..., file(file_id))`) or OpenAI-compatible HTTP/SDK (`httpx` async or `openai` client pointed at `https://api.x.ai/v1`). Building `grok_provider.py` directly on `httpx.AsyncClient` (already in `requirements.txt`!) or `xai-sdk` gives exact control over timeouts, retries, multipart ordering, and usage header parsing.
2. **Files API (`POST /v1/files`, `GET /v1/files`, `DELETE /v1/files/{file_id}`)**:
   - **Upload Limit Conflict to Verify**: Core xAI Files API reference specifies **50 MB** per uploaded file, while a separate developer guide notes **512 MB** agentic upload ceiling (and **100 MB** per file for persistent Collections API). **Engineering rule**: Enforce a conservative **50 MB** per-file upload check on `/v1/files` until validated live in Stage 2, falling back to local extracted structured text/tables for oversized or binary spreadsheet files!
   - **Multipart Ordering Constraint**: If sending `expires_after` on `POST /v1/files`, **`expires_after` MUST precede the `file` multipart field**; placing it after triggers `400 Bad Request`.
   - **Retention & Cleanup**: Files persist in xAI storage until explicitly deleted via `DELETE /v1/files/{file_id}` or `expires_after` elapses. **Do NOT use `file_url`** for desktop documents because `file_url` requires a publicly reachable `https://` endpoint; local Windows files must use `file_id` (via `/v1/files`) or extracted text/images.
3. **Supported Formats & Local Extraction Rule**:
   - Files API + `attachment_search` natively supports **PDF**, plain text, Markdown, CSV, JSON, and code files; `.xlsx` and `.docx` can lack reliable deterministic sheet/cell structure or native spreadsheet parsing in raw LLM search.
   - **Architecture Rule**: Preserve deterministic local extraction (`PyMuPDF`, `python-docx`, `OpenPyXL`, `csv`) as the system of record for `pages` and `document_elements` (`page_number`, `sheet_name`, cell refs, bboxes).
   - **Dispatch Policy**:
     - PDF (<= 50 MB, non-scanned or scanned): Upload original PDF via `POST /v1/files` (`attachment_search`) **when user enables direct file mode**, OR send locally extracted page-tagged Markdown/JSON chunks (`[Page N] ...`) for deterministic page grounding & prompt caching; for scanned PDFs without local PaddleOCR, optionally send 150–200 DPI page PNGs via Grok Vision.
     - DOCX / XLSX / CSV / TXT: Send structured local extraction (`[Sheet: Name | Row N]` / `[Page N]`) directly or as normalized `.txt`/`.csv`/`.json` context so sheet names, formulas, and row/column provenance are never lost.
4. **Models, Context, Vision & Pricing Baseline (verify live `/v1/models` in Stage 2)**:
   - Flagship frontier model referenced in docs: `grok-4.7` (**500,000-token** context window; earlier `grok-4.5`/`grok-4.6` also listed up to 500k tokens, with dated `grok-4.20` variants up to 1M).
   - Reported `grok-4.7` baseline pricing: `< 200k` prompt tokens at `$2.00 / 1M` input (`$0.50 / 1M` cached), `$6.00 / 1M` output; `>= 200k` long-context tier at `$4.00 / 1M` input (`$1.00 / 1M` cached), `$12.00 / 1M` output (`cached_tokens` reported in `usage.input_tokens_details`).
   - Vision constraints: JPEG, PNG, WebP, ICO; max **25 MiB** per image; min `8px` dimension / `512px` total area.
   - Rate limits: Enforced via both **RPS** and **TPM** per spend tier -> `grok_provider.py` must parse HTTP `429` / `Retry-After` / reset headers and apply exponential backoff + jitter.

---

## 7. Local Persistence Evaluation (SQLite vs PostgreSQL)

**Recommendation**: **SQLite in WAL mode is sufficient and strongly preferred** for a single-user Windows desktop installation, using the codebase's existing dialect-portable schema (`core/database.py` + `models/entities.py`).

| Aspect | Assessment |
|---|---|
| **Schema Compatibility** | `PortableUUID`, `PortableJSONB`, `PortableUUIDArray`, `PortableVector`, `PortableTSVector`, and SQLite FK/provenance triggers ALREADY exist and pass all 61 unit/integration/migration tests. |
| **Scale (1,000+ pages / user collections)** | 1,000 pages (~10k–30k `document_elements`) is ~20–100 MB in SQLite — trivial with indexed `workspace_id`, `document_id`, `page_number`. |
| **Concurrency on Windows** | Setting `PRAGMA journal_mode=WAL;`, `PRAGMA synchronous=NORMAL;`, `PRAGMA busy_timeout=5000;`, and `PRAGMA foreign_keys=ON;` avoids write-lock contention between FastAPI polling reads and background ingestion writes. |
| **Keyword Search (Local Search Bar)** | SQLite **FTS5** virtual index over `pages.raw_text` & `document_elements.content_text` can power Screen 2 library search locally without PostgreSQL `TSVECTOR`. |
| **Safe Transition** | Existing PostgreSQL + `pgvector` Docker database (`doc_intel` / `doc_intel_verify`) stays untouched; SQLite becomes default desktop profile (`STORAGE_BACKEND=local`, `EXECUTION_MODE=local`), and optional SQLite migration scripts will preserve data if needed later. |

---

## 8. AI & RAG Simplification + Citation Validation

Can the initial Windows desktop version launch **without** local LLMs, local embedding models, `pgvector`, or custom cross-encoder reranking?
- **Yes** — for single documents and typical desktop collections fitting Grok's 500k context window + `attachment_search` over uploaded files (`file_id`), direct Grok analysis + structured outputs delivers high quality with minimal local compute and installer size.
- **Mandatory Guardrail (`Local Citation Validator`)**: Grok-generated citations MUST NEVER be trusted blindly. In Stage 5, all structured responses returning claims/citations (`document_id`, `page_number`, `quote` / `snippet`, `sheet_name` / `cell_ref`) must pass deterministic verification:
  1. Confirm `document_id` belongs to the active workspace/request set.
  2. Confirm `1 <= page_number <= document.page_count` (or valid `sheet_name`).
  3. Fuzzy/substring verify `quote` against locally stored `Page.raw_text` / `DocumentElement.content_text` before marking a claim `VERIFIED`; flag mismatched citations as `UNSUPPORTED` / `PARTIALLY_SUPPORTED`.
- **Escalation Trigger**: Re-introduce lightweight local hybrid retrieval (SQLite FTS5 + Grok chunk pre-filtering) ONLY if multi-document collections (e.g., 2,000+ pages across 50 files) exhibit degraded recall or exceed Grok context/Files limits during Stage 5/7 benchmarking.

---

## 9. Security & Privacy Architecture

1. **API Key Storage**: Use Python `keyring` (Windows Credential Manager backend via `WinVaultKeyring`) in Stage 2; store keys under a dedicated service namespace (`DocumentIntelligence/xai_api_key`). Never store raw API keys in SQLite, `.env` defaults, logs, or React/Tauri frontend storage (`localStorage`), and redact secrets in `JsonLogFormatter`. Settings endpoint exposes masked metadata only (e.g., `configured: true`, `last4: "...9f2a"`).
2. **Local IPC Hardening**: Bind FastAPI strictly to `127.0.0.1` on an ephemeral port at desktop launch; require an `X-Desktop-Token` generated by the desktop shell in memory and passed to both FastAPI env and frontend runtime so arbitrary local browser tabs cannot invoke local file APIs or spend Grok credits.
3. **Upload Consent & Transparency**: Before sending any document or extracted text to `https://api.x.ai/v1`, show a clear privacy notice / toggle indicating which documents are transmitted to xAI and under what retention mode (`ephemeral` via `DELETE /v1/files/{id}` after session vs `expires_after` TTL vs manual cleanup).
4. **Dual Deletion Semantics**: Deleting a document in the Desktop Library removes local SQLite rows + local files (`original`, `pages/*.png`), AND offers/executes best-effort remote `DELETE /v1/files/{file_id}` when an associated `file_id` exists — explicitly reporting if remote cleanup is offline/failed so users are never misled about cloud copies.
5. **Existing Protections Retained**: File magic-byte/MIME verification (`router.py`), executable blocking (`MZ`, `ELF`, `Mach-O`), streaming bounded upload size caps (`documents.py`), and path-traversal guards (`storage.py`).

---

## 10. UI Workflow Mapping (6 Required Screens)

1. **Screen 1 — Dashboard**: Calls `GET /api/v1/workspaces`, `GET /api/v1/documents?recent=...`, `GET /api/v1/jobs`, multi-file drag-and-drop -> `POST /api/v1/documents/upload`.
2. **Screen 2 — Document Library**: Search/filter via local SQLite/FTS5 query, document status badges (`PENDING`, `PROCESSING`, `INDEXED`, `PARTIAL_SUCCESS`, `FAILED`), workspace assignment, delete (with optional xAI remote file cleanup), reopen.
3. **Screen 3 — Document Viewer**: Left page thumbnails / page jumper (`1..N`), center original PDF (PDF.js or high-DPI `GET /api/v1/documents/{id}/pages/{p}/image`), right side extracted text & preserved tables/cells (`DocumentDetail` + page elements), plus jump-to-page anchor from any citation link.
4. **Screen 4 — Document Intelligence**: Trigger & display per-document Grok analysis (summary, key findings, entities, dates & numbers, single-document Q&A) backed by verified citations & evidence snippets.
5. **Screen 5 — Multi-Document Workspace**: Multi-document selector -> combined summary, cross-document comparison, contradiction explorer preserving both conflicting sources side-by-side (`evidence_a` vs `evidence_b` provenance), and multi-doc Q&A.
6. **Screen 6 — Settings**: Masked Grok API key save/clear (Windows Credential Manager), model selector, live connection test button (`POST /api/v1/settings/test-grok`), local token/usage ledger display, storage folder selector/info, remote-file retention & cleanup controls.

---

## 11. Implementation Roadmap (Stages 2–7)

- **Stage 2 — Grok Provider Foundation**: Add `backend/app/ai_providers/{base.py,provider_config.py,grok_provider.py}`, Windows Credential Manager integration (`keyring`), `POST /v1/settings/test-grok`, `POST /v1/files` + `POST /v1/responses` client with retry/rate-limit/usage tracking, and mocked HTTP unit tests.
- **Stage 3 — Desktop & Local Execution Foundation**: Implement `LocalJobManager` (parallel to existing `celery_app.py`), verify Rust/Tauri v2 build on Windows (or Electron fallback), initialize Vite + React + TS in `frontend/`, launch/shutdown Python FastAPI sidecar cleanly on `127.0.0.1`.
- **Stage 4 — Local Persistence Migration**: Configure Windows AppData SQLite WAL default path, add desktop workspace/list/delete/FTS5 endpoints plus migrations for `ai_remote_files` and `ai_usage_logs` while preserving existing 14 entities.
- **Stage 5 — Grok Intelligence Workflows**: Implement single-doc & multi-doc summarization, structured facts/entities/dates extraction, Q&A, contradiction detection, Grok Vision fallback OCR for scanned PDFs, and deterministic `CitationValidator`.
- **Stage 6 — Frontend Integration**: Build all 6 React + TypeScript screens wired end-to-end to the local FastAPI API with clickable page-level citation navigation and xAI upload consent/deletion UX.
- **Stage 7 — End-to-End Windows Verification**: Test Windows packaging/startup, real multi-format ingestion (digital PDF, scanned PDF, DOCX, XLSX, CSV, TXT), live Grok API workflows, citation verification, restart recovery, error handling, deletion, and credential storage.

---

## 12. Risks & Unresolved Questions

1. **Rust Toolchain Missing (`rustc`/`cargo`)**: Packaging Tauri v2 on Windows requires installing `rustup` and MSVC C++ Build Tools; must verify build tooling at Stage 3 kickoff (Electron remains fallback).
2. **Python Sidecar Distribution on Windows**: End users should not need manual Python virtual environments; Stage 3/7 must validate bundling the FastAPI backend + `pymupdf`/`openpyxl`/`python-docx` cleanly (e.g., PyInstaller one-dir sidecar) and test DLL loading on clean Windows.
3. **xAI Files API Exact Upload Ceiling & Non-PDF Support**: Docs mention both `50 MB` and `512 MB` limits across guides, and `.xlsx`/`.docx` parsing behavior varies; Stage 2 must probe live xAI `/v1/models` and `/v1/files` endpoints (with user's API key) before fixing hard limits.
4. **PaddleOCR Bundling Weight**: Bundling full PaddlePaddle/PaddleOCR adds 1–2 GB+ to a Windows installer; offering lightweight built-in digital/table extraction + opt-in Grok Vision OCR (with local PaddleOCR as an optional plugin/extra) resolves installer bloat while keeping 100% scanned PDF capability.
5. **Context & Token Cost Control on 1,000+ Page Collections**: Multi-document collections exceeding 500k tokens cannot fit raw into one prompt; hierarchical map-reduce batching over locally extracted summaries/pages + `attachment_search` + prompt caching (`prompt_cache_key`) will keep latency and cost predictable.
