# SYSTEM_DESIGN.md — Document Intelligence Platform Architecture

**Version**: 1.1 (Phase 1 Vertical Slice + Phase 0 Baseline)
**Project**: `document-intelligence` (PS3 Hackathon Proof of Concept)
**Integrity Mode**: `demo` (strict factual provenance; no fabricated citations, metrics, or copied open-source core logic)

> **Phase 1 vs. Phase 2 Scope Note (`F0-1`)**: In Phase 1, upload uses `EXECUTION_MODE=inprocess` (FastAPI `BackgroundTasks` running `app/workers/ingestion_runner.py`), while `app/workers/celery_app.py` is scaffolded for Phase 2 multi-worker scale batching. Phase 1 implements digital PDF (`PyMuPDF`), `XLSX` (`OpenPyXL`), `CSV`, `DOCX` (`python-docx`), and `TXT` extractors emitting `ExtractionResultDTO v1.0.0`, while `Docling` layout enrichment and live `PaddleOCR` execution belong to Phase 2 (missing OCR runtime in Phase 1 explicitly logs `FAILED` `coverage_records` rather than fabricating OCR).

---

## 1. Executive Summary & Design Principles

The Document Intelligence Platform ingests heterogeneous, large-scale document collections (1,000+ pages across digital PDFs, scanned PDFs, DOCX, XLSX, CSV, TXT, and text-bearing images) into a unified, evidence-first knowledge layer. Unlike conventional chunk-and-summarize RAG pipelines that lose structural provenance and silently blend conflicting statements, this system enforces four core invariants:

1. **Structural & Spatial Provenance**: Every extracted paragraph, heading, table, OCR block, and spreadsheet cell retains its exact `document_id`, `page_number` (or logical sheet/section index), bounding box (`[x0, y0, x1, y1]`), or spreadsheet reference (`sheet_name`, `row_index`, `column_index`, `cell_range`).
2. **Evidence-First Ledger**: Structured facts (`evidence_records` with a strict 14-field contract) are extracted and persisted alongside indexed chunks, forming an auditable source of truth before summarization or Q&A synthesis.
3. **Hybrid Retrieval + Reranking**: Retrieval fuses PostgreSQL full-text search (`tsvector`/BM25-style ranking) and `pgvector` dense semantic search via Reciprocal Rank Fusion (RRF), followed by cross-encoder reranking.
4. **Claim-Level Verification & Conflict Preservation**: Every output claim is decomposed and verified against persisted evidence and page text, attaching 1..N citations (`citations`). Contradictions preserve both conflicting sources (`evidence_a_id`, `evidence_b_id`) rather than silently resolving or averaging them.

---

## 2. End-to-End Architecture

```
+-----------------------------------------------------------------------------------+
|                        React + TypeScript Frontend (5 Views)                      |
|  [1] Document Workspace  [2] Processing Dashboard  [3] Summary Explorer           |
|  [4] Evidence Q&A + Exact-Page PDF Viewer  [5] Conflict & Evaluation Explorer     |
+-----------------------------------------+-----------------------------------------+
                                          | REST / JSON (/api/v1/*)
                                          v
+-----------------------------------------------------------------------------------+
|                           FastAPI Backend (Agent 1)                               |
|  Workspaces | Documents | Jobs | Coverage | Summaries | Q&A | Citations | Conflicts|
+-------------------+-----------------------------------+---------------------------+
                    | Enqueue Celery Jobs               | Query & Verify
                    v                                   v
+---------------------------------------+   +---------------------------------------+
|  Ingestion & Processing Workers (Ag 2)|   |   Intelligence Pipeline (Agent 3)     |
|  - Format Router (MIME/magic bytes)   |   |  - Evidence Ledger Extractor (14-fld) |
|  - Digital PDF: PyMuPDF + Docling     |   |  - Hybrid Indexer (FTS + pgvector)    |
|  - Scanned PDF / Img: PaddleOCR       |   |  - RRF + Cross-Encoder Reranker       |
|  - DOCX: Docling / python-docx        |   |  - 3-Level Hierarchical Summarizer    |
|  - XLSX/CSV: OpenPyXL / CSV parser    |   |  - Deterministic + LLM Conflict Engine|
|  - Page & BBox / Cell Normalizer      |   |  - Page-Level Claim Verifier          |
+-------------------+-------------------+   +-------------------+-------------------+
                    |                                           |
                    +---------------------+---------------------+
                                          v
+-----------------------------------------------------------------------------------+
|                        Data & Storage Infrastructure                              |
|  PostgreSQL 16 + pgvector (14 core entities) | Redis (Celery broker/results)      |
|  Local Filesystem or MinIO S3 (raw documents + rendered page images)              |
|  Configurable LLM (Gemini primary via env) + Configurable Embeddings & Reranker   |
+-----------------------------------------------------------------------------------+
```

---

## 3. Heterogeneous Ingestion Pipeline (1,000+ Pages)

### 3.1 Supported Formats & Tooling
| Input Format | Primary Adapter(s) | Extracted Provenance |
|---|---|---|
| **Digital PDF** | PyMuPDF (`fitz`) (Phase 1) + Docling layout enrichment (Phase 2) | Page number (1-indexed), page width/height, bounding box `[x0, y0, x1, y1]`, layout block type (`heading`, `paragraph`, `table`, `table_cell`, `list`, `caption`) |
| **Scanned PDF** | PyMuPDF rasterizer + PaddleOCR (Phase 2; explicit `FAILED` coverage if OCR runtime absent in Phase 1) | Rendered page image stored in storage backend, OCR text blocks, polygon/rect bounding boxes, OCR confidence score |
| **Images (PNG/JPG/TIFF)** | PaddleOCR (Phase 2; explicit `FAILED` coverage if OCR runtime absent in Phase 1) | Single-page logical document (`page_number = 1`), image dimensions, text line bounding boxes, OCR confidence |
| **DOCX** | `python-docx` (Phase 1) + Docling enrichment (Phase 2) | Logical section/page markers, heading hierarchy, paragraph index, structured table rows/cells |
| **XLSX** | OpenPyXL (`read_only` / `data_only` aware) | `sheet_name`, `row_index`, `column_index`, `column_header`, `cell_range` (e.g., `Revenue!C14`), raw formula vs. evaluated value |
| **CSV / TXT** | Python `csv` / streaming UTF-8 reader | Delimiter detection, line/row range, logical page grouping (e.g., 50 rows or 3,000 chars per logical page) |

### 3.2 Scanned vs. Digital PDF Auto-Detection
For every PDF page:
1. PyMuPDF extracts native text and image coverage ratio.
2. If native character count `< 50` AND image coverage `>= 0.70` (or explicit `force_ocr=true`), the page is routed to PaddleOCR.
3. Hybrid pages (native text + embedded scanned figures/tables) retain native text blocks and run OCR selectively on embedded image regions when enabled.

### 3.3 Scaling Strategy for 1,000+ Pages
- **Chunked Page Batching**: Large PDFs are processed in configurable page batches (`INGESTION_BATCH_PAGES=25`) inside Celery workers so memory stays bounded and `processing_jobs` reports incremental page progress.
- **Page Rendering Cache**: Rendered page thumbnails/PNGs are persisted once during ingestion for fast exact-page viewer display and OCR verification.
- **Coverage Tracking**: Every ingested page/sheet creates a `coverage_records` entry recording status (`INDEXED`, `OCR_APPLIED`, `SKIPPED`, `FAILED`) and failure reason if any, ensuring silent page drops are impossible.

---

## 4. Evidence-First Intelligence Pipeline

### 4.1 The 14-Field Evidence Record Contract
Every factual assertion, metric, obligation, date, or entity relationship extracted from normalized `document_elements` is persisted in `evidence_records` with the mandatory 14 fields:
`evidence_id`, `workspace_id`, `document_id`, `page_number`, `element_id`, `element_type`, `subject`, `predicate`, `value`, `unit`, `reporting_period`, `exact_source_text`, `extraction_confidence`, `metadata`.

### 4.2 Hybrid Indexing & Retrieval
1. **Indexing (`backend/app/services/indexing/`)**:
   - `chunks` store normalized semantic/structural text windows (respecting table and heading boundaries) with `tsvector` GIN index for PostgreSQL FTS/BM25-style lexical retrieval.
   - `embeddings` store dense vectors (`pgvector` `vector(768)` default, configurable via `EMBEDDING_DIMENSIONS`) linked to `chunks` and/or `evidence_records`, indexed with HNSW (`vector_cosine_ops`).
2. **Hybrid Retrieval (`backend/app/services/retrieval/`)**:
   - Parallel query execution: Lexical FTS query + Dense pgvector ANN query (both scoped strictly by `workspace_id`, optional `document_ids`, `reporting_period`).
   - **Reciprocal Rank Fusion (RRF)**:
     $$\text{RRF}(d) = \sum_{r \in \{\text{fts}, \text{vec}\}} \frac{1}{k + \text{rank}_r(d)}, \quad k = 60$$
   - **Cross-Encoder Reranking**: Top-$N$ fused candidates (e.g., top 40) are scored by the configurable cross-encoder (`RERANKER_MODEL`, default `BAAI/bge-reranker-base`) down to top-$K$ (e.g., 10–15) and joined with their linked `evidence_records` and `pages`.

### 4.3 3-Level Hierarchical Summarization + Coverage Manifest
1. **Level 1 (Page / Batch Distillation)**: Summarizes contiguous page windows (`pages` + `evidence_records`) into structured interim notes anchored to `page_number` and `evidence_id`s.
2. **Level 2 (Document Summary)**: Synthesizes Level 1 notes per document into `document_summaries` containing executive overview, key metrics, risks, obligations, and structured `claims`.
3. **Level 3 (Collection Summary)**: Synthesizes across all `document_summaries` in a workspace into `collection_summaries`, generating cross-document themes, consensus facts, surfaced conflicts, and a **Coverage Manifest** (total pages, processed pages, skipped/failed pages, coverage percentage, per-document breakdown).

### 4.4 Deterministic + LLM Conflict Detection
1. **Deterministic Pass**: Normalizes `evidence_records` on `(subject, predicate, reporting_period, unit)` within a workspace. Numeric values differing beyond configurable tolerance (e.g., `> 1%` or exact mismatch for identifiers/dates) generate candidate conflicts.
2. **LLM Semantic Pass**: Gemini evaluates semantically related evidence pairs (e.g., policy clauses, qualitative guidance, risk classifications) to detect non-numeric contradictions.
3. **Dual-Source Preservation**: Every `conflicts` row persists `evidence_a_id` and `evidence_b_id`, conflict type (`NUMERIC_MISMATCH`, `TEMPORAL_MISMATCH`, `POLICY_CONTRADICTION`, `ENTITY_DISCREPANCY`), severity, explanation, and resolution status — **never** discarding either source.

### 4.5 Page-Level Claim Verification
1. Every generated answer or summary is parsed into atomic `claims`.
2. For each claim, the verifier checks supporting `evidence_records` and actual `pages.raw_text` / `document_elements` text.
3. Outcomes: `VERIFIED` (direct entailment + valid citation), `PARTIALLY_SUPPORTED`, `UNSUPPORTED` (flagged/withheld under strict verification), or `CONFLICTING` (linked to open `conflicts` record).
4. Each verified claim attaches 1..N `citations` pointing to exact `document_id`, `page_number`, `element_id`, bbox/spreadsheet coordinates, and verbatim `quoted_text`.

---

## 5. Frontend Architecture (5 React + TypeScript Views)

1. **Document Workspace**: Workspace selector/creator, multi-file upload with format validation, document list with page counts, MIME badges, and workspace coverage progress bar.
2. **Processing Dashboard**: Live polling (or SSE-ready polling) of `GET /api/v1/jobs/{id}`, stage breakdown (`UPLOADED -> EXTRACTING -> OCR -> EVIDENCE -> INDEXING -> COMPLETED`), failed page diagnostics, and retry triggers.
3. **Summary Explorer**: Tabbed 3-level hierarchy (Collection Summary, Document Summaries, Coverage Manifest), claim verification status pills (`VERIFIED`, `CONFLICTING`, `UNSUPPORTED`), and expandable citation drawer.
4. **Evidence-Based Q&A + Exact-Page PDF Viewer**: Split-pane analytical Q&A chat paired with an interactive exact-page PDF/document viewer (`pdf.js` / rendered page canvas + bounding-box SVG overlays, and structured table grid for XLSX/CSV) that jumps directly to the cited page and highlights the exact evidence region.
5. **Conflict & Evaluation Explorer**: Side-by-side comparison cards for detected conflicts (Source A vs. Source B with exact page links) and Evaluation benchmark panel comparing Baseline Chunk-and-Summarize RAG vs. Evidence-First Pipeline across faithfulness, citation precision, coverage, and p95 latency.

---

## 6. Technology Stack & Environment Configuration

- **API Framework**: Python 3.11+, FastAPI, Pydantic v2, Uvicorn
- **Database**: PostgreSQL 16 + `pgvector` extension, SQLAlchemy 2.0 (async), Alembic migrations
- **Async Queue**: Celery + Redis 7
- **Document Parsing**: PyMuPDF (`fitz`), Docling, PaddleOCR, OpenPyXL
- **LLM & Embeddings**: Configurable provider abstraction; **Gemini** primary LLM (`GEMINI_API_KEY` via environment variables only — zero hardcoded keys), configurable embedding model (`EMBEDDING_MODEL`), configurable local/API cross-encoder reranker
- **Object/File Storage**: Local filesystem (`./storage`) with S3/MinIO-compatible abstraction
- **Frontend**: React 18+, TypeScript, Vite, Tailwind CSS (or clean CSS modules), PDF viewer component
- **Deployment**: Docker Compose (`postgres`, `redis`, `minio` optional profile, `backend`, `worker`, `frontend`)

---

## 7. Technical Dependencies, Risks, and Blockers

| ID | Category | Risk / Dependency / Blocker | Impact | Mitigation |
|---|---|---|---|---|
| **R-01** | Dependency | `pgvector` extension + PostgreSQL 16 required for hybrid retrieval | High | Pin `pgvector/pgvector:pg16` in `docker-compose.yml`; verify `CREATE EXTENSION IF NOT EXISTS vector;` in initial Alembic migration |
| **R-02** | Dependency | PaddleOCR & Docling native dependencies (C++/OpenGL/libgomp on Windows/Linux) | High | Containerize backend/worker in Docker (`Dockerfile`) with tested OS packages; provide graceful CPU fallback and clear local setup scripts |
| **R-03** | Performance | 1,000+ page ingestion + OCR hitting 10-minute stretch goal on CPU-only machines | Medium | Batch pages (`INGESTION_BATCH_PAGES=25`), run OCR only on low-text/high-image pages, parallelize across Celery worker concurrency |
| **R-04** | Cost / Quota | Gemini API rate limits during bulk evidence extraction on 1,000+ pages | High | Implement token-bucket rate limiting, exponential backoff retries, page-batch evidence extraction prompts, and deterministic pre-filtering |
| **R-05** | Accuracy | Spreadsheet formula cells returning `None` in OpenPyXL `data_only=True` if workbook was never cached by Excel | Medium | Read both `data_only=True` and `data_only=False`; if cached value is missing, preserve formula string and flag in element `metadata` |
| **R-06** | Integrity | LLM hallucinating page numbers or unsupported claims | Critical | Enforce strict post-generation claim verification against persisted `evidence_records` and `pages.raw_text`; reject or flag unverifiable claims |
| **R-07** | Environment | Multi-agent Teamwork execution shares local filesystem unless isolated via worktrees/ownership | Medium | Strict non-overlapping file ownership matrix + `git worktree` (verified supported in Git 2.53.0) + Antigravity Coordinator-gated merges |
| **R-08** | Security (`F1-2`) | Phase 1 routes identify workspaces/documents/jobs by UUID without user authentication or workspace RBAC | Medium | Enforce `DEPLOYMENT_BOUNDARY=trusted_local` (`APP_HOST=127.0.0.1` and `127.0.0.1` Docker Compose port bindings) until workspace authentication & authorization are implemented before any non-local exposure |
