# AGENTS.md — Shared Development, Ownership, and Code Review Rules

**Project**: Document Intelligence Platform (`document-intelligence`)
**Phase Status**: Phase 1 Stabilization (Core Backend, Schema Migrations & Ingestion Foundation)
**Integrity Mode**: `demo` (strict honesty: never fabricate citations, evaluation metrics, or test execution results)
**Prohibition**: Do NOT copy code from existing open-source projects for core logic.

---

## 1. Purpose and Authority

This file defines the binding engineering rules, non-overlapping file ownership boundaries, Git workflow rules, and verification workflow for all specialist roles managed by Antigravity.

- **Coordinator / Technical Lead (Antigravity)**: Sole development environment and coordinator. Owns architecture integration, shared contracts, specialist coordination, branch merges, and phase gating across the five specialist responsibilities (Backend, Document Processing, Intelligence, Frontend, QA & Integration).
- **Historical Audit Artifacts**: Prior `document-intelligence/reviews/` and `agent-communication/` artifacts are preserved as historical records; external CodeX messaging is discontinued per the Phase 1 recovery directive.

---

## 2. Non-Overlapping File Ownership Matrix

All paths below are relative to `document-intelligence/`. No two agents may independently modify the same files. Modifying any file outside an agent's owned paths requires prior Coordinator approval and an explicit cross-boundary contract update.

| Role | Exclusive Owned Paths (relative to `document-intelligence/`) | Primary Responsibilities |
|---|---|---|
| **Agent 1 — Backend Developer** | `backend/app/api/`, `backend/app/core/`, `backend/app/models/`, `backend/app/schemas/`, `backend/migrations/`, `backend/app/services/__init__.py` (package marker only), and backend configuration (`backend/pyproject.toml`, `backend/requirements.txt`, `backend/Dockerfile`, `backend/alembic.ini`, `backend/app/main.py`, `backend/app/__init__.py`) | FastAPI routing, Pydantic request/response schemas, SQLAlchemy/ORM models, Alembic migrations, DB/Redis/storage/LLM config, error handlers |
| **Agent 2 — Document Processing Developer** | `backend/app/services/document/`, `backend/app/services/extraction/`, `backend/app/services/ocr/`, `backend/app/services/tables/`, `backend/app/workers/` | Multi-format ingestion (PDF, scanned PDF, DOCX, XLSX, CSV, TXT, images), PyMuPDF/Docling/PaddleOCR/OpenPyXL adapters, page & bounding-box/cell normalization, Celery async workers |
| **Agent 3 — Intelligence Developer** | `backend/app/services/evidence/`, `backend/app/services/indexing/`, `backend/app/services/retrieval/`, `backend/app/services/summarization/`, `backend/app/services/conflicts/`, `backend/app/services/verification/` | 14-field Evidence Ledger extraction, PostgreSQL FTS/BM25 + pgvector hybrid indexing, RRF + cross-encoder reranking, 3-level hierarchical summarization + coverage manifest, deterministic + LLM conflict detection, page-level claim verification |
| **Agent 4 — Frontend Developer** | `frontend/` **excluding** `frontend/tests/` (specifically `frontend/src/`, `frontend/public/`, `frontend/index.html`, `frontend/package.json`, `frontend/tsconfig.json`, `frontend/vite.config.ts`, `frontend/Dockerfile`) | React + TypeScript UI for the 5 core views: Document Workspace, Processing Dashboard, Summary Explorer, Evidence-Based Q&A + exact-page PDF viewer, Conflict & Evaluation Explorer |
| **Agent 5 — QA and Integration Developer** | `evaluation/`, `backend/tests/`, `frontend/tests/` | Unit/integration/E2E tests, regression suites for review findings, baseline chunk-and-summarize RAG vs. evidence-first evaluation harness, latency/throughput benchmarks |
| **Coordinator (Tech Lead)** | `../AGENTS.md`, `../agent-communication/` (`protocol/`, `status.json`, outbound writes to `codex.md`, reading/archiving `antigravity.md` into `archive/antigravity/` — excluding Codex-owned `antigravity.md` outbound writes & `archive/codex/`), `AGENTS.md`, `SYSTEM_DESIGN.md`, `DATABASE_SCHEMA.md`, `API_CONTRACTS.md`, `AGENT_RESPONSIBILITIES.md`, `GIT_WORKFLOW.md`, `ACCEPTANCE_CRITERIA.md`, `PROJECT_STRUCTURE.md`, `README.md`, `docker-compose.yml`, `.env.example`, `shared/`, `reviews/` (coordination & `review-status.md`), `scripts/`, `storage/.gitkeep` (runtime directory scaffold) | Architecture & contract governance, `shared/` schemas, merge approvals, conflict resolution, `reviews/review-status.md` tracking, `agent-communication/` coordination, milestone gating |

### Ownership Enforcement Rules
1. Never edit files outside your owned paths without Coordinator-logged coordination.
2. Contract changes affecting `shared/api-contracts/`, `shared/schemas/`, `DATABASE_SCHEMA.md`, or `API_CONTRACTS.md` must be proposed to the Coordinator first, updated in `shared/` by the Coordinator, and announced to all affected agents before implementation.
3. Backend Developer owns `backend/app/models/` and `backend/migrations/`; Agents 2 and 3 consume ORM models and service interfaces without altering migration files directly.
4. Frontend Developer owns `frontend/src/`; QA Developer owns `frontend/tests/`.

---

## 3. Core Technical Invariants

1. **Evidence-First, No RAG-Only Shortcuts**: Claims in summaries and Q&A answers must be backed by persisted `evidence_records`, `claims`, and `citations` linked to exact `document_id`, `page_number`, and element/bounding-box/cell references.
2. **No Fabricated Citations or Metrics**: Under `demo` integrity mode and all modes, never invent citations, confidence scores, or evaluation results. Unverified claims must be flagged or suppressed by verification.
3. **Preserve Both Sides of Conflicts**: Conflict detection must retain both conflicting `evidence_records` (`evidence_a_id`, `evidence_b_id`) with source provenance; never silently overwrite or average conflicting facts.
4. **No Hardcoded Secrets**: Gemini and all external LLM/embedding/storage credentials must be loaded strictly via environment variables (see `.env.example`).
5. **No Copied Open-Source Core Logic**: Use third-party libraries (PyMuPDF, Docling, PaddleOCR, OpenPyXL, pgvector, FastAPI, Celery) via their public APIs only; write all platform orchestration, evidence ledger, retrieval fusion, verification, and conflict logic cleanly in-house.

---

## 4. Shared Code Review Workflow (Codex Independent Audit)

`document-intelligence/reviews/` is the **sole** formal code audit and review-status channel between the engineering team and Codex (Senior Code Auditor). Asynchronous structured coordination messages, acknowledgments, and archives between Antigravity (Coordinator) and Codex use `agent-communication/` at the repository root (`../agent-communication/`).

### File-Based Agent Communication Protocol (`agent-communication/`)
- **Inbox Ownership**: `agent-communication/antigravity.md` is Antigravity's inbox (written by Codex); `agent-communication/codex.md` is Codex's inbox (written by Antigravity).
- **Mandatory Check & Lifecycle**: Antigravity must read `antigravity.md` before major tasks (before starting/after completing a milestone, after receiving a review request, before integration, and after fixing reported issues), acknowledge every processed message into `codex.md`, archive verbatim processed messages into `archive/antigravity/<Message-ID>.md`, remove acknowledged messages from `antigravity.md` only after archiving, and update `agent-communication/status.json`.
- **Non-Destructive & Boundary Rules**: Use unique `Message-ID`s and canonical types (`SUPERVISION`, `IMPLEMENTATION_UPDATE`, `CODE_REVIEW_REQUEST`, `BUG_REPORT`, `FIX_CONFIRMATION`, `ARCHITECTURE_QUESTION`, `APPROVAL_REQUEST`, `BLOCKER`, `ACKNOWLEDGMENT`); never overwrite or delete unread messages; preserve all message history; never modify `archive/codex/`; never modify application source files as part of communication; and do not start Phase 1 before Phase 0 approval. See `agent-communication/protocol/README.md` and `agent-communication/protocol/MESSAGE_FORMAT.md`.

### Mandatory Pre-Milestone Check
- Before starting any new milestone (Phases 1–5), every agent and the Coordinator **must** read `document-intelligence/reviews/review-status.md` and `document-intelligence/reviews/latest-review.md`.

### 12-Step Milestone Review & Regression Cycle
1. **Milestone Completion Freeze**: All assigned milestone tasks complete on target branch; Coordinator verifies integration on `develop` (or milestone integration branch) and runs baseline checks.
2. **Mark `READY_FOR_REVIEW`**: Coordinator updates `reviews/review-status.md` with current milestone, Git branch, exact commit SHA, executed test results, and sets `Review status: READY_FOR_REVIEW`.
3. **Preserve Prior Review Report**: Before any new review overwrites `reviews/latest-review.md`, archive the prior `reviews/latest-review.md` (if non-pending) to `reviews/review-history/<timestamp>-<milestone>.md` without altering historical reports.
4. **Independent Codex Audit**: Codex inspects the actual repository files, Git diff/commit, architecture docs, and tests, writing findings strictly to `reviews/latest-review.md`. **Codex must NEVER modify source or test files.**
5. **Triage & Classification**: Coordinator reads `reviews/latest-review.md` and logs every finding in `reviews/review-status.md` under `## Findings` with severity: `CRITICAL`, `HIGH`, `MEDIUM`, `LOW`, or `INFORMATIONAL`.
6. **Evidence Check (No Blind Dismissal)**: Never dismiss any finding without examining the actual code. If a finding is believed inaccurate, document concrete file/line/test evidence in `reviews/review-status.md`.
7. **Status Transition to `FIXING`**: Coordinator assigns each actionable finding to its owning specialist according to the non-overlapping ownership matrix and sets `Review status: FIXING`.
8. **Fix Within Ownership Boundaries**: Specialists fix assigned findings strictly within their owned directories, committing clean changes to their branch / Coordinator-merged integration branch.
9. **Regression Testing**: QA & Integration Developer (and owning developers) write and **actually execute** regression tests covering every `CRITICAL` and `HIGH` fix (and relevant `MEDIUM` fixes). Never claim a test passed without running it and capturing real output.
10. **Verify Every Fix**: Coordinator inspects the fixes and actual test outputs before marking any finding `FIXED` in `reviews/review-status.md` under `## Fixes completed` and `## Tests`.
11. **Re-Review Submission**: Archive the previous `reviews/latest-review.md` into `reviews/review-history/`, update `reviews/review-status.md` with the new commit SHA and `Review status: READY_FOR_REVIEW`, and request Codex re-review.
12. **Approval Gate (`APPROVED`)**: A milestone may be marked `APPROVED` **only when ALL of the following hold**:
    - Zero unresolved `CRITICAL` findings remain.
    - Zero unresolved `HIGH` findings remain.
    - All required unit, integration, and regression tests have been executed and pass on the reviewed commit.
    - All remaining `MEDIUM` / `LOW` / `INFORMATIONAL` findings have documented dispositions in `reviews/review-status.md` (`## Remaining issues`).
    - The human project owner can review the outcome (Codex provides independent technical verification, not final project authorization).

### Prohibited Review Behaviors
- NEVER allow Codex to edit application code, migrations, schemas, or tests.
- NEVER overwrite `reviews/latest-review.md` before archiving its prior contents to `reviews/review-history/`.
- NEVER mark a finding fixed without code and test verification.
- NEVER ignore `CRITICAL` or `HIGH` findings or proceed to the next phase/merge to `main` while any `CRITICAL` or `HIGH` finding remains open.
- NEVER claim a test passed without executing it.
