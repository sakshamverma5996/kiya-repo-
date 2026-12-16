# PROJECT_STRUCTURE.md — Canonical Repository Tree

Repository root: `c:\Users\saksham verma\Desktop\documant sumeriser\`

> **Phase 1 Status Note**: Phase 1 modules under `backend/app/{api,core,models,schemas,services/document,services/extraction,services/ocr,services/tables,workers}/`, `backend/migrations/`, and `backend/tests/` are implemented; `backend/app/services/{evidence,indexing,retrieval,summarization,conflicts,verification}/`, `frontend/src/`, `frontend/tests/`, and `evaluation/` remain `.gitkeep` scaffolds until Phases 2–4.

```
documant sumeriser/                          # Git repository root
├── .gitignore                               # Ignores .env, storage/*, venv, node_modules
├── AGENTS.md                                # Canonical root copy of team & Codex review rules
├── agent-communication/                     # File-based Antigravity <-> Codex coordination protocol
│   ├── antigravity.md                       # Antigravity's active inbox (written by Codex)
│   ├── codex.md                             # Codex's active inbox (written by Antigravity)
│   ├── status.json                          # Machine-readable communication & phase status
│   ├── archive/
│   │   ├── antigravity/                     # Processed messages archived by Antigravity (.gitkeep + archived msgs)
│   │   └── codex/                           # Processed messages archived by Codex (.gitkeep)
│   └── protocol/
│       ├── README.md                        # Ownership, 14 rules, lifecycle & reviews/ link
│       └── MESSAGE_FORMAT.md                # Canonical template, 9 message types & archive rules
└── document-intelligence/                   # Project root
    ├── AGENTS.md                            # Exact canonical mirror of root AGENTS.md
    ├── README.md                            # Project overview & doc index
    ├── SYSTEM_DESIGN.md                     # End-to-end architecture & risks
    ├── DATABASE_SCHEMA.md                   # 14 PostgreSQL + pgvector entities & Evidence contract
    ├── API_CONTRACTS.md                     # 11 /api/v1/* endpoints, errors, job states
    ├── AGENT_RESPONSIBILITIES.md            # Non-overlapping ownership & phase tasks
    ├── GIT_WORKFLOW.md                      # Branches, worktrees, 12-step Codex review cycle
    ├── ACCEPTANCE_CRITERIA.md               # Phase 0-5 gates, invariants, benchmarks
    ├── PROJECT_STRUCTURE.md                 # This canonical tree
    ├── docker-compose.yml                   # Postgres/pgvector, Redis, MinIO, Backend, Worker, Frontend
    ├── .env.example                         # Environment variable template (no real keys)
    │
    ├── reviews/                             # Sole Codex communication channel (Coordinator + Codex)
    │   ├── README.md
    │   ├── latest-review.md                 # Active Codex review report (currently Phase 0 REVIEW REJECTED; archived before overwrite)
    │   ├── review-status.md                 # Triage table, fixes, tests, remaining issues
    │   └── review-history/                  # Archived past reviews (never overwritten)
    │       └── .gitkeep
    │
    ├── shared/                              # Coordinator-owned shared contracts
    │   ├── README.md
    │   ├── schemas/                         # Canonical entity & envelope JSON Schemas
    │   │   ├── evidence_record.schema.json  # 14-field Evidence Record contract
    │   │   ├── extraction_result.schema.json# Frozen ExtractionResultDTO v1.0.0 contract
    │   │   ├── entities.schema.json         # 14 core entities & canonical enums
    │   │   ├── error_response.schema.json   # Standard API error envelope
    │   │   └── job_status.schema.json       # Job status & stage state machine
    │   └── api-contracts/                   # Request/Response JSON Schemas for /api/v1/* endpoints
    │       ├── health.schema.json
    │       ├── workspaces.schema.json
    │       ├── documents.schema.json
    │       ├── jobs.schema.json
    │       ├── summaries.schema.json
    │       ├── questions.schema.json
    │       ├── citations.schema.json
    │       ├── conflicts.schema.json
    │       └── evaluations.schema.json
    │
    ├── backend/
    │   ├── app/
    │   │   ├── api/                         # [Agent 1] FastAPI route handlers (/api/v1/*)
    │   │   ├── core/                        # [Agent 1] Settings, DB engine, logging, error middleware
    │   │   ├── models/                      # [Agent 1] SQLAlchemy 2.0 ORM models (14 entities)
    │   │   ├── schemas/                     # [Agent 1] Pydantic v2 request/response DTOs
    │   │   ├── services/
    │   │   │   ├── document/                # [Agent 2] Format routing & storage adapter
    │   │   │   ├── extraction/              # [Agent 2] PyMuPDF (Phase 1), DOCX/TXT extractors (+ Docling Phase 2)
    │   │   │   ├── ocr/                     # [Agent 2] PaddleOCR adapter (Phase 2; explicit FAILED coverage if absent in Phase 1)
    │   │   │   ├── tables/                  # [Agent 2] OpenPyXL XLSX & CSV table extractors
    │   │   │   ├── evidence/                # [Agent 3] 14-field Evidence Ledger extractor
    │   │   │   ├── indexing/                # [Agent 3] Chunker, FTS tsvector & pgvector indexer
    │   │   │   ├── retrieval/               # [Agent 3] Hybrid FTS+pgvector, RRF & cross-encoder rerank
    │   │   │   ├── summarization/           # [Agent 3] 3-level hierarchical summarizer + coverage
    │   │   │   ├── conflicts/               # [Agent 3] Deterministic + LLM conflict detector
    │   │   │   └── verification/            # [Agent 3] Page-level claim & citation verifier
    │   │   └── workers/                     # [Agent 2] Phase 1 ingestion_runner + Celery celery_app scaffold (Phase 2 scale)
    │   ├── migrations/                      # [Agent 1] Alembic environment & migrations
    │   └── tests/                           # [Agent 5] Backend unit, contract & integration tests
    │
    ├── frontend/                            # [Agent 4] React + TypeScript app (excluding tests/)
    │   ├── src/                             # [Agent 4] 5 UI views, typed API client, PDF viewer
    │   └── tests/                           # [Agent 5] Frontend component & E2E tests
    │
    ├── evaluation/                          # [Agent 5] Baseline RAG, benchmark scripts & reports
    ├── storage/                             # Runtime local storage (git-ignored except .gitkeep)
    └── scripts/                             # [Coordinator] Dev setup, DB init, verification scripts
```
