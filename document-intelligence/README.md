# Document Intelligence Platform (`document-intelligence`)

Evidence-first multi-document ingestion, hybrid retrieval, hierarchical summarization, conflict detection, and page-level claim verification platform (PS3 Hackathon Proof of Concept).

## Current Status: Phase 1 Stabilization (Antigravity Technical Lead)

Phase 1 delivers the FastAPI core, 14-entity SQLAlchemy ORM + Alembic migration (`0001_initial_schema.py`), health/readiness probes, the 5 core Phase 1 endpoints (+ controlled page-image/content routes), storage & vertical PDF/tabular/DOCX/TXT extraction pipeline, and 50 automated tests. **Deployment boundary (`F1-2`)**: configured strictly for `trusted_local` (`127.0.0.1` bind) until authentication/workspace authorization is added. **PostgreSQL 16 + `pgvector` live runtime (`F1-1`)**: pending Docker Desktop / PostgreSQL startup (offline PG DDL and SQLite round-trip verified).

## Key Documents

- `../AGENTS.md` & `AGENTS.md` — Binding ownership, development, and Codex review rules (mirrored identically)
- `../agent-communication/` — Asynchronous Antigravity <-> Codex structured inbox coordination (`antigravity.md`, `codex.md`, `status.json`, `archive/`, `protocol/`)
- `SYSTEM_DESIGN.md` — End-to-end architecture (ingestion, evidence ledger, hybrid retrieval, 3-level summarization, conflict detection, claim verification, 5 UI views)
- `DATABASE_SCHEMA.md` — PostgreSQL + pgvector schema covering all 14 core entities and the 14-field Evidence Record contract
- `API_CONTRACTS.md` — REST API contracts for all 11 `/api/v1/*` endpoints, error format, job states, and validation rules
- `AGENT_RESPONSIBILITIES.md` — Non-overlapping file ownership matrix and phase-by-phase specialist tasks
- `GIT_WORKFLOW.md` — Branching strategy, merge/conflict rules, worktree/environment notes, and 12-step Codex review workflow
- `ACCEPTANCE_CRITERIA.md` — Phase 0–5 acceptance gates, functional invariants, and performance/evaluation benchmarks
- `PROJECT_STRUCTURE.md` — Canonical repository tree and directory purpose map
- `shared/` — Canonical JSON Schemas for API contracts and shared domain entities
- `reviews/` — Independent Codex review channel (`latest-review.md`, `review-status.md`, `review-history/`)
