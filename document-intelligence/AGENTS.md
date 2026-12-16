# AGENTS.md — Document Intelligence Platform Rules

> Canonical mirror of `../AGENTS.md` at the repository root. Both files are maintained identically by the Coordinator so any agent or auditor inspecting either the repository root or `document-intelligence/` sees the exact same binding rules.

**Project**: Document Intelligence Platform (`document-intelligence`)
**Phase Status**: Phase 0 (Bootstrap, Architecture, Contracts, and Review Setup)
**Integrity Mode**: `demo` (strict honesty: never fabricate citations, evaluation metrics, or test execution results)
**Prohibition**: Do NOT copy code from existing open-source projects for core logic.

---

## 1. Non-Overlapping File Ownership Matrix (Paths Relative to `document-intelligence/`)

1. **Backend Developer (Agent 1)**: `backend/app/api/`, `backend/app/core/`, `backend/app/models/`, `backend/app/schemas/`, `backend/migrations/`, and backend configuration (`backend/pyproject.toml`, `backend/requirements.txt`, `backend/Dockerfile`, `backend/alembic.ini`, `backend/app/main.py`, `backend/app/__init__.py`).
2. **Document Processing Developer (Agent 2)**: `backend/app/services/document/`, `backend/app/services/extraction/`, `backend/app/services/ocr/`, `backend/app/services/tables/`, `backend/app/workers/`.
3. **Intelligence Developer (Agent 3)**: `backend/app/services/evidence/`, `backend/app/services/indexing/`, `backend/app/services/retrieval/`, `backend/app/services/summarization/`, `backend/app/services/conflicts/`, `backend/app/services/verification/`.
4. **Frontend Developer (Agent 4)**: `frontend/` excluding `frontend/tests/` (`frontend/src/`, `frontend/public/`, `frontend/index.html`, `frontend/package.json`, `frontend/tsconfig.json`, `frontend/vite.config.ts`, `frontend/Dockerfile`).
5. **QA and Integration Developer (Agent 5)**: `evaluation/`, `backend/tests/`, `frontend/tests/`.
6. **Coordinator (Tech Lead)**: `../AGENTS.md`, `../agent-communication/` (`protocol/`, `status.json`, outbound writes to `codex.md`, reading/archiving `antigravity.md` into `archive/antigravity/` — excluding Codex-owned `antigravity.md` outbound writes & `archive/codex/`), `AGENTS.md`, `SYSTEM_DESIGN.md`, `DATABASE_SCHEMA.md`, `API_CONTRACTS.md`, `AGENT_RESPONSIBILITIES.md`, `GIT_WORKFLOW.md`, `ACCEPTANCE_CRITERIA.md`, `PROJECT_STRUCTURE.md`, `README.md`, `docker-compose.yml`, `.env.example`, `shared/`, `reviews/` coordination, `scripts/`, integration decisions, and merge approvals.

See `AGENT_RESPONSIBILITIES.md` and `GIT_WORKFLOW.md` for full task allocations, branch policies, and the 12-step Codex independent review cycle.

---

## 2. Shared Code Review Workflow (Codex Independent Audit)

- Sole formal audit/review channel: `document-intelligence/reviews/` (reports in `latest-review.md`, triage/status in `review-status.md`, immutable history in `review-history/`).
- Asynchronous structured coordination channel: `../agent-communication/` (`antigravity.md` = Antigravity's inbox written by Codex; `codex.md` = Codex's inbox written by Antigravity; `status.json`; `archive/antigravity/`; `archive/codex/` owned exclusively by Codex).
- Before major tasks (starting/completing a milestone, receiving a review request, integration, after fixes), Antigravity must read `../agent-communication/antigravity.md`, `reviews/review-status.md`, and `reviews/latest-review.md`, acknowledge processed messages in `../agent-communication/codex.md`, archive them to `../agent-communication/archive/antigravity/` before removing from `antigravity.md`, update `../agent-communication/status.json`, and never modify `../agent-communication/archive/codex/` or overwrite/delete unread messages. See `../agent-communication/protocol/README.md`.
- Do not start Phase 1 before Phase 0 approval.
- Follow the 12-step cycle: `READY_FOR_REVIEW` -> Codex audit -> log findings (`CRITICAL`, `HIGH`, `MEDIUM`, `LOW`, `INFORMATIONAL`) -> `FIXING` within ownership boundaries -> regression tests (actually executed) -> verify fixes -> archive prior `latest-review.md` in `reviews/review-history/` before any overwrite -> re-review -> `APPROVED` only with zero unresolved `CRITICAL`/`HIGH` findings, passing regression tests, documented `MEDIUM`/`LOW` dispositions, and human project owner visibility (Codex provides independent technical review, not final project authorization).
- Never dismiss findings without code examination and documented evidence.
- Never allow Codex to modify source files.
- Never claim a test passed without executing it.
