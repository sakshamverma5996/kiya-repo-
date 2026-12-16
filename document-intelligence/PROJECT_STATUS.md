# PROJECT STATUS — Document Intelligence Platform

- **Active Product Direction**: Windows Desktop Application (Tauri v2 + React/TypeScript target) + Local Python Backend (SQLite + PyMuPDF/DOCX/OpenPyXL) + xAI Grok API
- **Current Stage**: Stage 1 — Architecture Assessment (COMPLETE; ready for Stage 2 approval)
- **Git Branch**: `develop`
- **Last Verified Test Baseline**:
  - Phase 2A Isolated SQLite + Reliability Suite: `61 passed, 4 skipped, 0 failed` (`90.18s`)
  - Live PostgreSQL 16 + `pgvector` + Redis 7 + Celery (`--pool=solo`) Suite: `4 passed, 0 failed, 0 skipped` (`51.04s`)

---

## Milestone Progress

| Milestone / Stage | Status | Notes / Verification |
|---|---|---|
| Phase 0 — Architecture & Shared Contracts | DONE (Superseded direction in Stage 1) | Original multi-agent architecture docs & schemas archived cleanly in Git history |
| Phase 1 & 1.1 — Core Backend, Schema Migrations & Live PG/Redis Check | DONE (`ce6609b`) | Verified FastAPI API, 14 ORM models, Alembic migrations, PostgreSQL 16 + pgvector, Redis + Celery |
| Phase 2A — Durable Document Processing & Ingestion Reliability | DONE (`955a2ca`, `5623a41`) | Streaming batch PDF ingestion, retry/backoff, idempotency, state machine, `reviews/phase-2a-ingestion-reliability-report.md` |
| **Stage 1 — Desktop + Grok Architecture Assessment** | **DONE** | Assessed repo, Windows toolchain, Tauri vs Electron, SQLite, local jobs, and `docs.x.ai` Grok API in `reviews/desktop-grok-architecture-assessment.md` |
| Stage 2 — Grok Provider Integration Foundation | NEXT (Pending review) | Build `ai_providers/` abstraction, Windows Credential Manager (`keyring`), mocked & live API smoke checks |
| Stage 3 — Windows Desktop Shell & Local Job Manager | PENDING | Rust/Tauri v2 toolchain check, React+TS setup, FastAPI sidecar lifecycle, `LocalJobManager` |
| Stage 4 — Local Persistence (SQLite WAL + FTS5 + Usage/Remote File Tables) | PENDING | Preserve existing data; migrate desktop defaults without breaking schema parity |
| Stage 5 — Intelligence Workflows & Citation Validator | PENDING | Grok summarization, single/multi-doc Q&A, structured extraction, contradiction comparison, Vision OCR fallback |
| Stage 6 — Desktop UI (6 Screens) | PENDING | Dashboard, Library, Viewer, Intelligence, Multi-Doc Workspace, Settings |
| Stage 7 — End-to-End Windows Packaging & Acceptance Tests | PENDING | Live E2E Windows verification before deprecating Redis/Celery/PostgreSQL runtime dependencies |

---

## Current Architecture Snapshot

- **Backend Implemented**: FastAPI (`/api/v1/health`, `/ready`, `/workspaces`, `/documents/upload`, `/documents/{id}`, `/documents/{id}/pages/{n}/image`, `/documents/{id}/content`, `/jobs/{id}`), PyMuPDF/DOCX/XLSX/CSV/TXT extraction pipeline, batch-resumable `ingestion_runner.py`, Celery integration, dialect-portable ORM (`PostgreSQL 16` and `SQLite`).
- **Scaffolds Not Yet Populated**: `frontend/` and `backend/app/services/{evidence,indexing,retrieval,summarization,conflicts,verification}/` contain `.gitkeep` markers only.
- **Environment Tooling Verified on Windows**:
  - `node v24.19.0`, `npm 11.17.0`
  - Python `3.14.6` (`.venv` with `fastapi`, `uvicorn`, `pymupdf`, `openpyxl`, `python-docx`, `sqlalchemy`, `aiosqlite`; `keyring` to be added in Stage 2)
  - Microsoft Edge WebView2 `159.0.4402.55` installed
  - `rustc` / `cargo` not yet installed (required for Tauri v2 in Stage 3)
  - Docker (`docintel-postgres`, `docintel-redis`) preserved running/intact during assessment
