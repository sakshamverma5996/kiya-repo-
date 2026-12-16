# ACCEPTANCE_CRITERIA.md — Phase Gates, Functional Invariants & Benchmark Targets

---

## 1. Phase Gate Structure (Phases 0–5)

### Phase 0: Workspace Bootstrap, Git, Architecture & Review Setup (CURRENT — SUBMITTED FOR REVIEW)
- [x] Shared working directory inspected (`ItemCount: 0` pre-bootstrap); no existing user files deleted, overwritten, or restructured.
- [x] Git repository initialized at shared working directory (`c:\Users\saksham verma\Desktop\documant sumeriser`) with `main`, `develop`, and all 5 specialist `feature/*` branches aligned.
- [x] `AGENTS.md` (mirrored identically at root and `document-intelligence/AGENTS.md`) and all 7 mandatory architecture documents exist under `document-intelligence/` with complete specifications.
- [x] `document-intelligence/shared/` contains 12 validated JSON Schemas for the 14-field Evidence Record, 14 core entities, error envelope, job states, and all 11 `/api/v1/*` endpoints.
- [x] `document-intelligence/reviews/` (`README.md`, `latest-review.md`, `review-status.md`, `review-history/.gitkeep`) and `agent-communication/` (`antigravity.md`, `codex.md`, `status.json`, `archive/`, `protocol/`) initialized and verified.
- [x] Zero Phase 1 feature code implemented; environment capabilities (subagents, `git worktree`, feature branches) empirically checked and unverified host isolation modes explicitly documented.
- [ ] Codex Phase 0 independent audit completed and Human Project Owner Phase 0 approval granted before starting Phase 1.

### Phase 1: Core Backend, Schema Migrations & Ingestion Foundation
- [ ] PostgreSQL 16 + `pgvector` Alembic migrations deploy all 14 core entities cleanly (`alembic upgrade head`).
- [ ] FastAPI boots with `/api/v1/workspaces`, `/api/v1/documents/upload`, `/api/v1/jobs/{id}`, `/api/v1/documents/{id}`, `/api/v1/workspaces/{id}/coverage`.
- [ ] PyMuPDF, Docling, PaddleOCR, and OpenPyXL adapters pass unit + sample fixture tests retaining bounding boxes and spreadsheet sheet/row/column metadata.
- [ ] Contract tests confirm Pydantic schemas match `shared/api-contracts/*.schema.json`.
- [ ] Codex Phase 1 milestone review reaches `APPROVED`.

### Phase 2: Async Ingestion at Scale, Evidence Ledger & Hybrid Indexing
- [ ] Celery workers ingest mixed PDF (digital + scanned), DOCX, XLSX, CSV, TXT, and image batches updating `processing_jobs` and `coverage_records` per page.
- [ ] 14-field `evidence_records` extracted and persisted with exact `document_id`, `page_number`, `element_id`, and `exact_source_text`.
- [ ] PostgreSQL `tsvector` FTS + `pgvector` HNSW embeddings indexed for every chunk and evidence record.
- [ ] Frontend Views 1 & 2 (Document Workspace + Processing Dashboard) functional against live backend APIs.
- [ ] Codex Phase 2 milestone review reaches `APPROVED`.

### Phase 3: Evidence-First Intelligence, Summaries, Q&A, Conflicts & Full UI
- [ ] Hybrid retrieval executes FTS + pgvector -> RRF -> cross-encoder reranking.
- [ ] 3-level hierarchical summarization produces `document_summaries`, `collection_summaries`, and verified `coverage_manifest`.
- [ ] Deterministic + LLM conflict detection flags contradictions while preserving both `evidence_a` and `evidence_b`.
- [ ] Page-level claim verification attaches `claims` + 1..N `citations` (and sets `insufficient_evidence=true` when evidence is absent — zero fabricated citations).
- [ ] Frontend Views 3, 4, and 5 (Summary Explorer, Evidence Q&A + Exact-Page PDF Viewer with bbox/cell jump, Conflict & Evaluation Explorer) functional end-to-end.
- [ ] Codex Phase 3 milestone review reaches `APPROVED`.

### Phase 4: Baseline Comparison, Benchmarks & Hardening
- [ ] Baseline chunk-and-summarize RAG implemented strictly inside `evaluation/` and compared on identical test corpora against the Evidence-First pipeline.
- [ ] Real executed evaluation artifacts persisted and served via `GET /api/v1/evaluations/{id}` (never fabricated).
- [ ] Performance benchmarks measured and logged with real timestamps and hardware/model metadata.
- [ ] Codex Phase 4 milestone review reaches `APPROVED`.

### Phase 5: Final Integration, Full Regression & Release Readiness
- [ ] Full backend (`pytest`), frontend (`vitest`/`playwright`), and evaluation suite executed cleanly on the final `develop` commit.
- [ ] Zero unresolved `CRITICAL` or `HIGH` findings in `reviews/review-status.md`.
- [ ] Human owner inspection package prepared for `develop -> main` merge approval.

---

## 2. Hard Functional & Integrity Invariants

1. **Zero Fabricated Citations**: Every citation ID returned by `/api/v1/questions/ask` or `/api/v1/summaries/{id}` must exist in PostgreSQL `citations`, link to an existing `document_id` and `page_number` within `[1, document.page_count]`, and contain `quoted_text` verifiable in the source page/element.
2. **Zero Silent Page Drops**: `coverage_records` count per indexed document must equal `document.page_count`, with every page explicitly marked `INDEXED`, `OCR_APPLIED`, `SKIPPED`, or `FAILED`.
3. **Both-Source Conflict Preservation**: Conflict records must reference two distinct `evidence_records` (`evidence_a_id != evidence_b_id`) and expose both in `GET /api/v1/conflicts/{workspace_id}`.
4. **No Hardcoded Secrets**: Static scan must find zero hardcoded Gemini, MinIO, or DB production secrets in tracked files.
5. **No Copied Core Logic**: Core ingestion orchestration, RRF fusion, evidence extraction, verification, and conflict detection must be original code.

---

## 3. Performance & Evaluation Benchmark Targets

| Metric | Target | Measurement Method |
|---|---|---|
| **Q&A Latency (p95)** | `<= 10 seconds` | `POST /api/v1/questions/ask` end-to-end across >= 20 representative queries on multi-document workspace |
| **Collection Summarization** | `<= 5 minutes` | `POST /api/v1/summaries/generate` to `COMPLETED` on reference multi-document corpus |
| **1,000-Page Ingestion (Stretch)** | `<= 10 minutes` | Heterogeneous 1,000+ page benchmark pack through Celery worker pipeline to `INDEXED` |
| **Citation Page Accuracy** | `>= 95%` | Automated + sampled verification that `citation.page_number` contains the cited fact |
| **Claim Grounding vs. Baseline RAG** | Higher supported-claim ratio & conflict recall than baseline | Executed side-by-side comparison in `evaluation/` served via `GET /api/v1/evaluations/{id}` |

*Integrity Rule*: If any benchmark target is missed or not yet executed on full 1,000-page scale due to local hardware/API limits, the evaluation output must report exact measured numbers honestly — never extrapolate or manufacture results.
