# AGENT_RESPONSIBILITIES.md — Specialist Roles, Non-Overlapping Ownership & Phase Allocation

**Team Structure**: Coordinator / Technical Lead + 5 Specialist Agents + Independent Auditor (Codex)

---

## 1. Non-Overlapping File Ownership Matrix

All paths are relative to `document-intelligence/`. Overlap is strictly prohibited.

| Agent | Exclusive File Ownership | Forbidden Paths |
|---|---|---|
| **Agent 1: Backend Developer** | `backend/app/api/`<br>`backend/app/core/`<br>`backend/app/models/`<br>`backend/app/schemas/`<br>`backend/migrations/`<br>`backend/pyproject.toml`, `backend/requirements.txt`, `backend/Dockerfile`, `backend/alembic.ini`, `backend/app/main.py`, `backend/app/__init__.py`, `backend/app/services/__init__.py` (package marker only) | `backend/app/services/*/*`, `backend/app/workers/*`, `frontend/*`, `evaluation/*`, `backend/tests/*` |
| **Agent 2: Document Processing Developer** | `backend/app/services/document/`<br>`backend/app/services/extraction/`<br>`backend/app/services/ocr/`<br>`backend/app/services/tables/`<br>`backend/app/workers/` | `backend/app/api/*`, `backend/app/models/*`, `backend/migrations/*`, `backend/app/services/{evidence,indexing,retrieval,summarization,conflicts,verification}/*`, `frontend/*`, `backend/tests/*` |
| **Agent 3: Intelligence Developer** | `backend/app/services/evidence/`<br>`backend/app/services/indexing/`<br>`backend/app/services/retrieval/`<br>`backend/app/services/summarization/`<br>`backend/app/services/conflicts/`<br>`backend/app/services/verification/` | `backend/app/api/*`, `backend/app/models/*`, `backend/migrations/*`, `backend/app/services/{document,extraction,ocr,tables}/*`, `backend/app/workers/*`, `frontend/*`, `backend/tests/*` |
| **Agent 4: Frontend Developer** | `frontend/` **excluding** `frontend/tests/` (`frontend/src/`, `frontend/public/`, `frontend/index.html`, `frontend/package.json`, `frontend/tsconfig.json`, `frontend/vite.config.ts`, `frontend/Dockerfile`) | `backend/*`, `frontend/tests/*`, `evaluation/*`, `shared/*` |
| **Agent 5: QA and Integration Developer** | `evaluation/`<br>`backend/tests/`<br>`frontend/tests/` | `backend/app/*`, `backend/migrations/*`, `frontend/src/*` |
| **Coordinator (Tech Lead)** | `../AGENTS.md`, `../agent-communication/` (`protocol/`, `status.json`, outbound writes to `codex.md`, reading/archiving `antigravity.md` into `archive/antigravity/`), `AGENTS.md`, `SYSTEM_DESIGN.md`, `DATABASE_SCHEMA.md`, `API_CONTRACTS.md`, `AGENT_RESPONSIBILITIES.md`, `GIT_WORKFLOW.md`, `ACCEPTANCE_CRITERIA.md`, `PROJECT_STRUCTURE.md`, `README.md`, `docker-compose.yml`, `.env.example`, `shared/`, `reviews/` (coordination & `review-status.md`), `scripts/`, `storage/.gitkeep` (runtime directory scaffold) | Application & test implementations (delegated to Agents 1–5); Codex-owned `../agent-communication/antigravity.md` outbound writes & `../agent-communication/archive/codex/` |
| **Codex (Senior Code Auditor)** | `reviews/latest-review.md` (write-only for active review report; read-only everywhere else); `../agent-communication/antigravity.md` (append outbound messages); `../agent-communication/archive/codex/` & `codex.md` cleanup after archiving | **ALL** source, migration, schema, config, and test files; `../agent-communication/archive/antigravity/` |

---

## 2. Specialist Scope & Phase-by-Phase Task Allocation

> **Note**: Phase 0 was audited by Codex (`REVIEW REJECTED` with `F0-1`..`F0-4` in `reviews/latest-review.md`); the human project owner explicitly authorized starting Phase 1 (`MSG-CODEX-20261216-0008`) while keeping `F0-1`..`F0-4` tracked to closure. Phases 2–5 remain gated on Codex milestone approvals.

### Agent 1 — Backend Developer (`feature/backend`)
- **Phase 1**: FastAPI skeleton (`main.py`), `core/` config (env-based DB/Redis/storage/execution settings, logging, error envelope middleware), SQLAlchemy 2.0 ORM models for all 14 core entities with `F0-2` composite provenance FKs & `F0-3` claim parent integrity, unified Alembic migration (`0001_initial_schema.py`), Pydantic v2 schemas matching `shared/`, and wired `/api/v1/health`, `/api/v1/ready`, `/api/v1/workspaces`, `/api/v1/documents/upload`, `/api/v1/documents/{id}` (+ controlled `/pages/{page_number}/image` & `/content`), `/api/v1/jobs/{id}`, and `/api/v1/workspaces/{id}/coverage` endpoints.
- **Phase 2–3**: Wire `summaries`, `questions/ask`, `citations`, `conflicts`, `evaluations` endpoints to Agent 2 & Agent 3 service interfaces; add page image serving endpoint/signed URL helper for the PDF viewer.
- **Phase 4–5**: Performance tuning (DB pooling, query projection, async streaming/timeouts) and Codex review fixes in owned backend files.

### Agent 2 — Document Processing Developer (`feature/document-processing`)
- **Phase 1**: Format router by content signature/magic bytes (`document/router.py`), storage abstraction (`local` implemented + MinIO S3-compatible env config), vertical digital PDF extractor via PyMuPDF (`extraction/`), fixture-verified XLSX/CSV (`tables/` via OpenPyXL/csv), DOCX (`python-docx`), and TXT adapters emitting `ExtractionResultDTO v1.0.0` with `page_number`, `bbox`, and `sheet_name`/`row_index`/`column_index`/`cell_range`, plus `ocr/paddle_adapter.py` interface (emitting explicit `FAILED` coverage if PaddleOCR runtime is unavailable) and `workers/ingestion_runner.py` (in-process execution in Phase 1 + Celery `celery_app.py` scaffold).
- **Phase 2**: Full Celery worker batching (`INGESTION_BATCH_PAGES`) across Redis, Docling layout enrichment, live PaddleOCR scanned-PDF/image batch execution, and 1,000+ page throughput tuning.
- **Phase 3–5**: High-volume memory optimization and Codex review fixes in owned processing/worker modules.

### Agent 3 — Intelligence Developer (`feature/intelligence`)
- **Phase 2**: Configurable LLM/embedding client abstraction (Gemini primary via env vars) + 14-field Evidence Ledger extractor (`evidence/`) + PostgreSQL FTS/BM25 and `pgvector` indexer (`indexing/`).
- **Phase 3**: Hybrid retrieval with RRF (`k=60`) and cross-encoder reranking (`retrieval/`), 3-level hierarchical summarizer with coverage manifest (`summarization/`), deterministic + LLM conflict detector preserving both sources (`conflicts/`), and page-level claim verifier creating `claims` and `citations` (`verification/`).
- **Phase 4–5**: Prompt/verification latency optimization (meeting Q&A p95 `<= 10s`, collection summary `<= 5m`) and Codex review fixes.

### Agent 4 — Frontend Developer (`feature/frontend`)
- **Phase 2**: Vite + React + TypeScript scaffold, typed API client generated/aligned with `shared/api-contracts/`, View 1 (**Document Workspace**) and View 2 (**Processing Dashboard**).
- **Phase 3**: View 3 (**Summary Explorer**), View 4 (**Evidence-Based Q&A with Exact-Page PDF Viewer** + bbox highlight & spreadsheet cell inspector), and View 5 (**Conflict & Evaluation Explorer**).
- **Phase 4–5**: UX polish, loading/error states, accessibility, and Codex review fixes in `frontend/src/`.

### Agent 5 — QA and Integration Developer (`feature/qa-evaluation`)
- **Phase 1**: Backend contract/migration tests (`backend/tests/`), schema validation tests verifying Pydantic models against `shared/api-contracts/*.schema.json`.
- **Phase 2–3**: End-to-end ingestion, OCR, hybrid retrieval, citation verification, and conflict preservation integration tests; frontend component/E2E tests (`frontend/tests/`).
- **Phase 4–5**: Baseline chunk-and-summarize RAG implementation **inside `evaluation/`** for fair comparison against the Evidence-First pipeline, multi-document benchmark suite (1,000-page stretch ingestion, Q&A p95 `<= 10s`, summary `<= 5m`), and regression tests for every Codex finding.

---

## 3. Coordinator Merge & Conflict Resolution Workflow (Phases 1–5)

1. **Pre-Phase Contract Sync**: Coordinator locks any `shared/` schema or `DATABASE_SCHEMA.md` updates on `develop` before specialists branch/rebase.
2. **Branch Isolation**: Each specialist commits only within their exclusive paths on their designated feature branch (`feature/backend`, `feature/document-processing`, `feature/intelligence`, `feature/frontend`, `feature/qa-evaluation`).
3. **Merge Order**:
   - Step A: `feature/backend` (models, migrations, API routes, service interfaces) -> `develop`
   - Step B: `feature/document-processing` & `feature/intelligence` -> `develop` (Coordinator verifies zero path overlap)
   - Step C: `feature/frontend` & `feature/qa-evaluation` -> `develop`
4. **Conflict Resolution**: If a specialist encounters an interface mismatch or needs a schema change (including shared package manifests such as Agent 5 requesting Vitest/Playwright devDependencies in Agent 4's `frontend/package.json`):
   - The specialist does **NOT** edit another agent's file.
   - The specialist notifies the Coordinator with the proposed contract delta.
   - Coordinator arbitrates, updates `shared/` or routes the change to the owning agent, and updates `reviews/review-status.md` if affected.
5. **Milestone Gate**: After merging to `develop`, Coordinator runs integrated smoke checks and initiates the 12-step Codex review cycle before advancing to the next phase or merging to `main`.

---

## 4. File-Based Agent Communication Protocol (`../agent-communication/`)

While `document-intelligence/reviews/` remains the authoritative formal audit/review channel, asynchronous structured coordination between Antigravity (Coordinator) and Codex uses `../agent-communication/`:

- **Antigravity (Coordinator)**:
  - Reads `../agent-communication/antigravity.md` before major tasks (starting/completing a milestone, receiving a review request, integration, after fixing reported issues).
  - Writes outbound `IMPLEMENTATION_UPDATE`, `CODE_REVIEW_REQUEST`, `FIX_CONFIRMATION`, `ARCHITECTURE_QUESTION`, `APPROVAL_REQUEST`, `BLOCKER`, and `ACKNOWLEDGMENT` messages with unique `Message-ID`s to `../agent-communication/codex.md`.
  - Archives every processed message from `antigravity.md` into `../agent-communication/archive/antigravity/<Message-ID>.md` and acknowledges it in `codex.md` before removing it from `antigravity.md`.
  - Updates `../agent-communication/status.json` accurately and **never** modifies `../agent-communication/archive/codex/` or overwrites/deletes unread messages.
- **Codex (Senior Code Auditor)**:
  - Reads `../agent-communication/codex.md`, writes `SUPERVISION`, `BUG_REPORT`, `ARCHITECTURE_QUESTION`, `BLOCKER`, or `ACKNOWLEDGMENT` messages to `../agent-communication/antigravity.md`, and archives processed messages into `../agent-communication/archive/codex/`.
- **Specialists (Agents 1–5)**: Communicate with the Coordinator; they do not edit `../agent-communication/` or `reviews/` directly. See `../agent-communication/protocol/README.md` and `../agent-communication/protocol/MESSAGE_FORMAT.md`.
