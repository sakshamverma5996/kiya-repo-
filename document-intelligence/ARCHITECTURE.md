# ARCHITECTURE.md — Windows Desktop + Grok API Architecture

**Product**: Document Intelligence (Windows Desktop Application)  
**Primary AI Engine**: xAI Grok API (`https://api.x.ai/v1`)  
**Desktop Shell**: Electron + React + TypeScript + Vite (with local Python FastAPI Sidecar packaged via PyInstaller)

> **Desktop Framework Feasibility Finding**: Microsoft Edge WebView2 (`159.0.4402.55`), Node.js (`v24.19.0`), npm (`11.17.0`), and Python (`3.14.6`) are present on this Windows build environment, whereas `rustc`, `cargo`, `cl.exe`, `msbuild`, and Windows SDK 10 are not installed. Therefore **Electron** is selected as the runnable, packagable Windows desktop shell on this workstation, while keeping the React UI (`frontend/src/`) cleanly decoupled over `http://127.0.0.1:<port>` so Tauri v2 remains drop-in compatible if Rust/MSVC build tools are provisioned later.

---

## 1. End-to-End Runtime Topology

```
+-------------------------------------------------------------------+
|  Electron Windows Desktop App (frontend/electron/)                |
|  - Main process picks free 127.0.0.1 port + generates 32-byte     |
|    per-launch DESKTOP_IPC_TOKEN                                   |
|  - Spawns Python FastAPI sidecar (uvicorn / PyInstaller exe)      |
|  - Terminates child backend cleanly on app exit / crash           |
|  - Hosts React + TypeScript + Vite UI (frontend/src/)             |
+-------------------------------+-----------------------------------+
                                | HTTP JSON + multipart over 127.0.0.1
                                | Auth header: X-Desktop-Token
+-------------------------------v-----------------------------------+
|  Local Python Backend (backend/app/)                              |
|  - FastAPI REST API + Desktop Auth Middleware (core/, api/v1/)    |
|  - LocalJobManager: async/thread/process pool + cancel + resume   |
|  - Extraction Engine: PyMuPDF, python-docx, OpenPyXL, CSV/TXT     |
|  - Persistence: SQLite WAL mode + SQLite FTS5 + AppData storage   |
|  - Credential Store: Windows Credential Manager via keyring       |
|  - AI Layer: ai_providers/grok_provider.py + CitationValidator    |
+-------------------------------+-----------------------------------+
                                | HTTPS TLS (explicit user consent)
                                v
                   xAI API (https://api.x.ai/v1)
```

---

## 2. Non-Overlapping Agent File Ownership Matrix

| Specialist Role | Exclusive Owned Paths (`document-intelligence/`) |
|---|---|
| **Agent 1 — Backend & Local Storage** | `backend/app/api/`, `backend/app/core/`, `backend/app/models/`, `backend/app/schemas/`, `backend/migrations/`, `backend/app/main.py`, `backend/pyproject.toml`, `backend/requirements.txt` |
| **Agent 2 — Document Processing** | `backend/app/services/document/`, `backend/app/services/extraction/`, `backend/app/services/ocr/`, `backend/app/services/tables/`, `backend/app/workers/` |
| **Agent 3 — Grok API & Intelligence** | `backend/app/ai_providers/`, `backend/ai_providers/` (bridge), `backend/app/services/evidence/`, `backend/app/services/verification/`, `backend/app/services/summarization/`, `backend/app/services/conflicts/` |
| **Agent 4 — Windows Desktop & Frontend** | `frontend/` excluding `frontend/tests/` (`frontend/src/`, `frontend/electron/`, `frontend/index.html`, `frontend/package.json`, `frontend/tsconfig.json`, `frontend/vite.config.ts`) |
| **Agent 5 — QA, Security & Integration** | `backend/tests/`, `frontend/tests/`, `evaluation/` |
| **Coordinator** | Root docs (`ARCHITECTURE.md`, `API_CONTRACTS.md`, `DATABASE_DESIGN.md`, `DESKTOP_SETUP.md`, `USER_GUIDE.md`, `PROJECT_STATUS.md`, `AGENTS.md`), `reviews/`, `shared/`, packaging scripts, cross-module integration |

---

## 3. Shared Cross-Layer Interfaces

### 3.1 Agent 2 (`LocalJobManager`) <-> Agent 1 (`api/v1/{documents,jobs}`)
`backend/app/workers/local_job_manager.py`:
- `class LocalJobManager`:
  - `enqueue_ingestion(document_id: UUID, job_id: UUID, workspace_id: UUID, *, force_ocr: bool = False, allow_reprocess: bool = False) -> str`
  - `cancel_job(job_id: UUID, session_factory: Any = None) -> bool` (signals cooperative cancellation token; updates `ProcessingJob.status = "CANCELLED"` if `QUEUED` or stops running batch cleanly)
  - `recover_interrupted_jobs(session_factory: Any = None) -> int` (called in FastAPI lifespan when desktop starts to resume `QUEUED` / interrupted `RUNNING` ingestion jobs cleanly using Phase 2A batch skip-pages logic)
  - `shutdown(wait: bool = False) -> None`
- `ingestion_runner.run_document_ingestion(..., cancel_check: Callable[[], bool] | None = None, vision_ocr_fn: Callable[[bytes, int], tuple[str, float]] | None = None)`:
  - Checks `cancel_check()` before every batch so cancellation stops cleanly between batches without losing committed progress.
  - Keeps Phase 1/2A `EXECUTION_MODE in {"inprocess", "celery"}` compatibility while defaulting desktop mode to `"local"`.

### 3.2 Agent 3 (`ai_providers` + `intelligence services`) <-> Agent 1 (`api/v1/{intelligence,settings}`)
- `backend/app/ai_providers/`:
  - `exceptions.py`: `AIProviderError`, `AIAuthenticationError`, `AIRateLimitError`, `AITimeoutError`, `AIValidationError`, `AIPayloadTooLargeError`
  - `provider_config.py`: `ProviderSettings`, Windows Credential Manager (`keyring` service `"DocumentIntelligence"`, key `"xai_api_key"` with env `XAI_API_KEY` fallback and in-memory override for tests), `get_masked_key_info()`, `save_api_key()`, `clear_api_key()`, `get_api_key()`, safe pricing estimator.
  - `base.py`: `AIProvider` ABC + DTOs (`RemoteFileInfo`, `AIResponse`, `AIUsageMetrics`, `ConnectionTestResult`).
  - `grok_provider.py`: `GrokProvider(AIProvider)` using `httpx.AsyncClient` against `https://api.x.ai/v1`:
    - `test_connection(model: str | None = None) -> ConnectionTestResult`
    - `upload_file(file_path: Path, *, filename: str, expires_after_seconds: int | None = None) -> RemoteFileInfo` (`expires_after` BEFORE `file` in multipart body; `<= 50 MB` guard)
    - `delete_file(remote_file_id: str) -> bool`
    - `generate_response(*, messages: list[dict], model: str | None = None, file_ids: list[str] | None = None, json_schema: dict | None = None, schema_name: str | None = None, prompt_cache_key: str | None = None) -> AIResponse`
    - `extract_text_from_image(image_bytes: bytes, *, page_number: int, model: str | None = None) -> tuple[str, float, AIUsageMetrics]` (Vision fallback OCR for scanned PDFs)
- **Intelligence Orchestration Services (called cleanly by `api/v1/intelligence.py`)**:
  - `backend/app/services/summarization/grok_summarizer.py`: `generate_summary(db, *, workspace_id, document_ids, detail_level, transmission_consent, provider)`
  - `backend/app/services/evidence/grok_qa.py`: `ask_question(db, *, workspace_id, document_ids, question, conversation_id, transmission_consent, provider)`
  - `backend/app/services/conflicts/grok_comparator.py`: `compare_and_detect_contradictions(db, *, workspace_id, document_ids, transmission_consent, provider)`
  - `backend/app/services/verification/citation_validator.py`: `CitationValidator` validating `document_id`, `page_number`, `sheet_name`/`cell_ref`, and quoted excerpt against local SQLite `documents`, `pages`, and `document_elements` tables.

---

## 4. Security & Privacy Boundaries

1. FastAPI binds to `127.0.0.1` only. When `DESKTOP_IPC_TOKEN` is set, all routes except `/api/v1/health` require valid `X-Desktop-Token` header (or `?token=` query parameter on binary `GET /content` & `GET /pages/*/image` routes).
2. `XAI_API_KEY` lives exclusively in Windows Credential Manager (`keyring`) or process env, is never written to SQLite `app_settings` or returned in API responses, and is masked (`configured: true`, `last4`) in `GET /api/v1/settings`.
3. Every Grok transmission endpoint requires `transmission_consent: true` (or workspace/global user consent confirmation in UI) before sending document content or `POST /v1/files` uploads to xAI, tracks uploaded `file_id`s in `ai_remote_files`, and supports deleting remote files independently or alongside local deletion.
