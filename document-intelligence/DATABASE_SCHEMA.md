# DATABASE_SCHEMA.md — PostgreSQL + pgvector Data Model

**Database Engine**: PostgreSQL 16 with `pgvector` extension (`CREATE EXTENSION IF NOT EXISTS vector;`)
**Migration Tool**: Alembic (`backend/migrations/`, owned exclusively by Agent 1 — Backend Developer)
**Primary Key Strategy**: UUID v4 (`uuid` type, application- or DB-generated via `gen_random_uuid()`)
**Timestamps**: `TIMESTAMPTZ NOT NULL DEFAULT NOW()`

---

## 1. The 14 Core Entities Overview

| # | Table Name | Purpose |
|---|---|---|
| 1 | `workspaces` | Logical isolation boundary for a document collection, configuration, and evaluations |
| 2 | `documents` | Uploaded source files (PDF, DOCX, XLSX, CSV, TXT, images) with storage URI & checksum |
| 3 | `pages` | Page-level (or logical sheet/section-level) normalized text, dimensions, OCR status, and rendered image URI |
| 4 | `document_elements` | Fine-grained structural elements (paragraphs, headings, tables, OCR blocks, spreadsheet cells) with spatial/cell metadata |
| 5 | `chunks` | Retrieval-sized text windows anchored to `document_id`, `page_number`, and element IDs, plus `tsvector` for FTS |
| 6 | `evidence_records` | **14-field Evidence Record contract** storing structured factual triples & exact verbatim provenance |
| 7 | `embeddings` | Dense `pgvector` embeddings linked to `chunks` and/or `evidence_records` |
| 8 | `document_summaries` | Level 1/2 structured per-document summaries with coverage metadata |
| 9 | `collection_summaries` | Level 3 cross-document workspace summaries with coverage manifest snapshot |
| 10 | `claims` | Atomic verifiable statements generated in summaries or Q&A responses |
| 11 | `citations` | Grounded links from a `claim` to exact `document_id`, `page_number`, `element_id`, `evidence_id`, and bounding-box/cell ref (1:N per claim) |
| 12 | `conflicts` | Contradictions detected between two `evidence_records` (`evidence_a_id` vs `evidence_b_id`), preserving both sources |
| 13 | `processing_jobs` | Asynchronous Celery job lifecycle, stage progress, page telemetry, and error logs |
| 14 | `coverage_records` | Per-page / per-sheet processing accounting ensuring 100% visibility of processed vs. skipped/failed units |

---

## 2. Entity Relationship Summary

```
workspaces (1) ──< (N) documents (1) ──< (N) pages (1) ──< (N) document_elements
    │                   │                    │                    │
    │                   ├──< (N) coverage_records                 ├──< (N) evidence_records
    │                   ├──< (N) document_summaries               │
    │                   └──< (N) chunks ──< (N) embeddings        │
    ├──< (N) processing_jobs                                      │
    ├──< (N) collection_summaries                                 │
    ├──< (N) claims ──< (N) citations >───────────────────────────┘ (refs evidence, page, element, doc)
    └──< (N) conflicts >── (refs evidence_a_id & evidence_b_id in evidence_records)
```

---

## 3. Detailed Table Specifications

### 3.1 `workspaces`
| Column | Type | Constraints | Notes |
|---|---|---|---|
| `id` | `UUID` | `PK` | Workspace identifier |
| `name` | `VARCHAR(255)` | `NOT NULL` | Display name |
| `description` | `TEXT` | `NULL` | Optional workspace purpose |
| `status` | `VARCHAR(32)` | `NOT NULL DEFAULT 'ACTIVE'` | `ACTIVE`, `ARCHIVED` |
| `config` | `JSONB` | `NOT NULL DEFAULT '{}'` | Chunking, OCR, LLM model overrides |
| `created_at` | `TIMESTAMPTZ` | `NOT NULL DEFAULT NOW()` | |
| `updated_at` | `TIMESTAMPTZ` | `NOT NULL DEFAULT NOW()` | |

### 3.2 `documents`
| Column | Type | Constraints | Notes |
|---|---|---|---|
| `id` | `UUID` | `PK` | Document identifier |
| `workspace_id` | `UUID` | `FK -> workspaces.id ON DELETE CASCADE, NOT NULL` | |
| `filename` | `VARCHAR(512)` | `NOT NULL` | Original uploaded filename |
| `mime_type` | `VARCHAR(128)` | `NOT NULL` | Verified MIME type |
| `file_extension` | `VARCHAR(16)` | `NOT NULL` | `pdf`, `docx`, `xlsx`, `csv`, `txt`, `png`, `jpg`, `tiff` (`jpeg` normalized to `jpg` by content router) |
| `file_size_bytes` | `BIGINT` | `NOT NULL` | |
| `sha256_checksum` | `CHAR(64)` | `NOT NULL` | Deduplication & integrity verification |
| `storage_uri` | `TEXT` | `NOT NULL` | Local path or `s3://` URI |
| `page_count` | `INTEGER` | `NOT NULL DEFAULT 0` | Total pages or logical sheets/segments |
| `ingestion_status` | `VARCHAR(32)` | `NOT NULL DEFAULT 'PENDING'` | `PENDING`, `PROCESSING`, `INDEXED`, `PARTIAL_SUCCESS`, `FAILED` |
| `is_duplicate` | `BOOLEAN` | `NOT NULL DEFAULT false` | True when explicitly uploaded with `allow_duplicate=true` matching an existing checksum |
| `metadata` | `JSONB` | `NOT NULL DEFAULT '{}'` | Author, title, sheet names, PDF metadata |
| `created_at` | `TIMESTAMPTZ` | `NOT NULL DEFAULT NOW()` | |
| `updated_at` | `TIMESTAMPTZ` | `NOT NULL DEFAULT NOW()` | |

Indexes: `(workspace_id, created_at DESC)`, `UNIQUE (workspace_id, sha256_checksum) WHERE is_duplicate = false` (`uq_documents_workspace_sha256_primary`), `(workspace_id, sha256_checksum)` (`ix_documents_workspace_sha256`), `UNIQUE (workspace_id, id)` (`uq_documents_workspace_id_id` for composite provenance FKs). When `allow_duplicate=true` on upload and an identical checksum exists, the new row is stored with `is_duplicate=true`, a distinct `id`, and its own `processing_jobs` entry without colliding on the primary checksum index.

### 3.3 `pages`
| Column | Type | Constraints | Notes |
|---|---|---|---|
| `id` | `UUID` | `PK` | Page identifier |
| `workspace_id` | `UUID` | `NOT NULL` | Part of composite FK `-> documents(workspace_id, id)` |
| `document_id` | `UUID` | `NOT NULL` | Part of composite FK `-> documents(workspace_id, id)` |
| `page_number` | `INTEGER` | `NOT NULL` | 1-indexed physical page or logical segment |
| `sheet_name` | `VARCHAR(255)` | `NULL` | Non-null for XLSX multi-sheet provenance |
| `extraction_method` | `VARCHAR(32)` | `NOT NULL` | `PYMUPDF`, `DOCLING`, `PADDLEOCR`, `OPENPYXL`, `CSV_TEXT`, `HYBRID` |
| `raw_text` | `TEXT` | `NOT NULL DEFAULT ''` | Normalized full page text |
| `width` | `DOUBLE PRECISION` | `NULL` | PDF/image width in points or pixels |
| `height` | `DOUBLE PRECISION` | `NULL` | PDF/image height in points or pixels |
| `rendered_image_uri` | `TEXT` | `NULL` | Rendered PNG URI for exact-page viewer & OCR |
| `ocr_confidence` | `DOUBLE PRECISION` | `NULL` | Mean OCR confidence `[0.0, 1.0]` if OCR applied |
| `metadata` | `JSONB` | `NOT NULL DEFAULT '{}'` | Rotation, DPI, row range for CSV/XLSX |
| `created_at` | `TIMESTAMPTZ` | `NOT NULL DEFAULT NOW()` | |

Constraints & Indexes: `FK (workspace_id, document_id) -> documents(workspace_id, id) ON DELETE CASCADE`, `UNIQUE (document_id, page_number)`, `UNIQUE (workspace_id, document_id, id, page_number)` (`uq_pages_provenance`), `(workspace_id, document_id)`.

### 3.4 `document_elements`
| Column | Type | Constraints | Notes |
|---|---|---|---|
| `id` | `UUID` | `PK` | Element identifier (referenced by `evidence_records.element_id`) |
| `workspace_id` | `UUID` | `NOT NULL` | Part of composite FK `-> pages` |
| `document_id` | `UUID` | `NOT NULL` | Part of composite FK `-> pages` |
| `page_id` | `UUID` | `NOT NULL` | Part of composite FK `-> pages` |
| `page_number` | `INTEGER` | `NOT NULL` | Part of composite FK `-> pages` for exact page provenance |
| `element_index` | `INTEGER` | `NOT NULL` | Reading order index within page |
| `element_type` | `VARCHAR(32)` | `NOT NULL` | `heading`, `paragraph`, `table`, `table_cell`, `list_item`, `ocr_block`, `spreadsheet_row`, `caption` |
| `content_text` | `TEXT` | `NOT NULL` | Normalized element text |
| `bbox` | `JSONB` | `NULL` | `{"x0": float, "y0": float, "x1": float, "y1": float, "unit": "pt|px"}` |
| `spreadsheet_ref` | `JSONB` | `NULL` | `{"sheet_name": str, "row_index": int, "column_index": int, "cell_range": str, "column_header": str, "formula": str|null}` |
| `confidence` | `DOUBLE PRECISION` | `NOT NULL DEFAULT 1.0` | Parser/OCR confidence `[0.0, 1.0]` |
| `metadata` | `JSONB` | `NOT NULL DEFAULT '{}'` | Heading level, table dimensions, font hints |
| `created_at` | `TIMESTAMPTZ` | `NOT NULL DEFAULT NOW()` | |

Constraints & Indexes: `FK (workspace_id, document_id, page_id, page_number) -> pages(workspace_id, document_id, id, page_number) ON DELETE CASCADE`, `UNIQUE (workspace_id, document_id, page_id, page_number, id)` (`uq_elements_provenance`), `(page_id, element_index)`, `(workspace_id, document_id, page_number)`, GIN on `spreadsheet_ref`.

### 3.5 `chunks`
| Column | Type | Constraints | Notes |
|---|---|---|---|
| `id` | `UUID` | `PK` | Chunk identifier |
| `workspace_id` | `UUID` | `NOT NULL` | Part of composite FK `-> pages` |
| `document_id` | `UUID` | `NOT NULL` | Part of composite FK `-> pages` |
| `page_id` | `UUID` | `NOT NULL` | Primary anchor page |
| `page_number` | `INTEGER` | `NOT NULL` | Part of composite FK `-> pages` |
| `chunk_index` | `INTEGER` | `NOT NULL` | |
| `element_ids` | `UUID[]` | `NOT NULL DEFAULT '{}'` | Contributing `document_elements.id` list |
| `content` | `TEXT` | `NOT NULL` | Normalized chunk text |
| `token_count` | `INTEGER` | `NOT NULL` | |
| `fts_vector` | `TSVECTOR` | `GENERATED ALWAYS AS (to_tsvector('english', content)) STORED` | PostgreSQL FTS / BM25-style ranking |
| `metadata` | `JSONB` | `NOT NULL DEFAULT '{}'` | Section title, sheet_name, bbox union |
| `created_at` | `TIMESTAMPTZ` | `NOT NULL DEFAULT NOW()` | |

Constraints & Indexes: `FK (workspace_id, document_id, page_id, page_number) -> pages(workspace_id, document_id, id, page_number) ON DELETE CASCADE`, `UNIQUE (workspace_id, id)` (`uq_chunks_ws_id`), `GIN (fts_vector)`, `(workspace_id, document_id, page_number)`.

### 3.6 `evidence_records` (14-Field Evidence Record Contract)
Every row strictly satisfies the 14-field Evidence Record contract (`shared/schemas/evidence_record.schema.json`):

| # | Column | Type | Constraints | Contract Role |
|---|---|---|---|---|
| 1 | `evidence_id` | `UUID` | `PK` | Unique evidence record ID |
| 2 | `workspace_id` | `UUID` | `NOT NULL` | Workspace scope (composite FK `-> document_elements`) |
| 3 | `document_id` | `UUID` | `NOT NULL` | Original source document ID (composite FK `-> document_elements`) |
| 4 | `page_number` | `INTEGER` | `NOT NULL CHECK (page_number >= 1)` | Original source page number (composite FK `-> document_elements`) |
| 5 | `element_id` | `UUID` | `NOT NULL` | Source structural element (composite FK `-> document_elements`) |
| 6 | `element_type` | `VARCHAR(32)` | `NOT NULL` | `heading`, `paragraph`, `table`, `table_cell`, `list_item`, `ocr_block`, `spreadsheet_row`, `caption` |
| 7 | `subject` | `TEXT` | `NOT NULL` | Entity/topic (e.g., `"Acme Corp Revenue"`) |
| 8 | `predicate` | `VARCHAR(255)` | `NOT NULL` | Normalized attribute/relation (e.g., `"annual_revenue"`) |
| 9 | `value` | `TEXT` | `NOT NULL` | Extracted value (numeric string or statement) |
| 10 | `unit` | `VARCHAR(64)` | `NULL` | Unit if applicable (`"USD_MILLIONS"`, `"%"`, `"days"`) |
| 11 | `reporting_period` | `VARCHAR(128)` | `NULL` | Temporal scope (`"FY2025"`, `"Q3 2024"`, `"2025-12-31"`) |
| 12 | `exact_source_text` | `TEXT` | `NOT NULL` | Verbatim excerpt from source element |
| 13 | `extraction_confidence` | `DOUBLE PRECISION` | `NOT NULL CHECK (extraction_confidence >= 0.0 AND extraction_confidence <= 1.0)` | Confidence score `[0.0, 1.0]` |
| 14 | `metadata` | `JSONB` | `NOT NULL DEFAULT '{}'` | Bbox object `{"x0","y0","x1","y1","unit"}`, spreadsheet `sheet_name`/`row_index`/`column_index`/`cell_range`, extractor version |

Additional audit column: `page_id UUID NOT NULL` (part of composite provenance FK), `created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()`.
Constraints & Indexes: `FK (workspace_id, document_id, page_id, page_number, element_id) -> document_elements(workspace_id, document_id, page_id, page_number, id) ON DELETE CASCADE`, `UNIQUE (workspace_id, evidence_id)` (`uq_evidence_ws_id`), `UNIQUE (workspace_id, document_id, page_id, page_number, evidence_id)` (`uq_evidence_provenance`), `(workspace_id, subject, predicate)`, `(workspace_id, document_id, page_number)`, GIN on `metadata`, `GIN (to_tsvector('english', subject || ' ' || predicate || ' ' || value || ' ' || exact_source_text))`.

### 3.7 `embeddings`
| Column | Type | Constraints | Notes |
|---|---|---|---|
| `id` | `UUID` | `PK` | |
| `workspace_id` | `UUID` | `FK -> workspaces.id ON DELETE CASCADE, NOT NULL` | |
| `target_type` | `VARCHAR(32)` | `NOT NULL` | `CHUNK` or `EVIDENCE` |
| `chunk_id` | `UUID` | `NULL` | Composite FK `(workspace_id, chunk_id) -> chunks(workspace_id, id)` when `target_type = 'CHUNK'` |
| `evidence_id` | `UUID` | `NULL` | Composite FK `(workspace_id, evidence_id) -> evidence_records(workspace_id, evidence_id)` when `target_type = 'EVIDENCE'` |
| `model_name` | `VARCHAR(128)` | `NOT NULL` | Embedding model identifier |
| `embedding` | `VECTOR(768)` | `NOT NULL` | `pgvector` column (dimension configurable via migration/config) |
| `created_at` | `TIMESTAMPTZ` | `NOT NULL DEFAULT NOW()` | |

Constraints & Indexes: `FK (workspace_id, chunk_id) -> chunks(workspace_id, id) ON DELETE CASCADE`, `FK (workspace_id, evidence_id) -> evidence_records(workspace_id, evidence_id) ON DELETE CASCADE`, `CHECK ((chunk_id IS NOT NULL AND evidence_id IS NULL) OR (chunk_id IS NULL AND evidence_id IS NOT NULL))`, `HNSW (embedding vector_cosine_ops)` with `m = 16, ef_construction = 64`; B-tree `(workspace_id, target_type)`.

### 3.8 `document_summaries`
| Column | Type | Constraints | Notes |
|---|---|---|---|
| `id` | `UUID` | `PK` | |
| `workspace_id` | `UUID` | `NOT NULL` | Composite FK `-> documents(workspace_id, id)` |
| `document_id` | `UUID` | `NOT NULL` | Composite FK `-> documents(workspace_id, id)` |
| `collection_summary_id` | `UUID` | `NULL` | Optional parent Level 3 summary (`FK (workspace_id, collection_summary_id) -> collection_summaries(workspace_id, id)`) |
| `summary_level` | `INTEGER` | `NOT NULL` | `1` (Page/Section Batch) or `2` (Document) |
| `page_range_start` | `INTEGER` | `NULL` | Used for Level 1 batches |
| `page_range_end` | `INTEGER` | `NULL` | Used for Level 1 batches |
| `summary_text` | `TEXT` | `NOT NULL` | |
| `structured_payload` | `JSONB` | `NOT NULL DEFAULT '{}'` | Sections, key metrics, risks, obligations |
| `coverage_stats` | `JSONB` | `NOT NULL DEFAULT '{}'` | `pages_total`, `pages_covered`, `coverage_ratio` |
| `verification_status` | `VARCHAR(32)` | `NOT NULL DEFAULT 'PENDING'` | `PENDING`, `VERIFIED`, `PARTIAL`, `FAILED` |
| `created_at` | `TIMESTAMPTZ` | `NOT NULL DEFAULT NOW()` | |

Constraints: `FK (workspace_id, document_id) -> documents(workspace_id, id) ON DELETE CASCADE`, `FK (workspace_id, collection_summary_id) -> collection_summaries(workspace_id, id) ON DELETE SET NULL`, `UNIQUE (workspace_id, id)` (`uq_doc_summaries_ws_id`).

### 3.9 `collection_summaries`
| Column | Type | Constraints | Notes |
|---|---|---|---|
| `id` | `UUID` | `PK` | Returned by `POST /api/v1/summaries/generate` and `GET /api/v1/summaries/{id}` |
| `workspace_id` | `UUID` | `FK -> workspaces.id ON DELETE CASCADE, NOT NULL` | |
| `job_id` | `UUID` | `NULL` | Composite FK `(workspace_id, job_id) -> processing_jobs(workspace_id, id) ON DELETE SET NULL` |
| `title` | `VARCHAR(255)` | `NOT NULL` | |
| `summary_text` | `TEXT` | `NOT NULL` | Level 3 synthesis |
| `structured_payload` | `JSONB` | `NOT NULL DEFAULT '{}'` | Cross-doc themes, executive highlights |
| `coverage_manifest` | `JSONB` | `NOT NULL DEFAULT '{}'` | Full document & page coverage manifest |
| `verification_status` | `VARCHAR(32)` | `NOT NULL DEFAULT 'PENDING'` | `PENDING`, `VERIFIED`, `PARTIAL`, `FAILED` |
| `model_name` | `VARCHAR(128)` | `NOT NULL` | LLM used |
| `created_at` | `TIMESTAMPTZ` | `NOT NULL DEFAULT NOW()` | |

Constraints: `FK (workspace_id, job_id) -> processing_jobs(workspace_id, id) ON DELETE SET NULL (job_id)`, `UNIQUE (workspace_id, id)` (`uq_collection_summaries_ws_id`).

### 3.10 `claims`
| Column | Type | Constraints | Notes |
|---|---|---|---|
| `id` | `UUID` | `PK` | |
| `workspace_id` | `UUID` | `FK -> workspaces.id ON DELETE CASCADE, NOT NULL` | Workspace ownership & cascade deletion |
| `source_type` | `VARCHAR(32)` | `NOT NULL` | `COLLECTION_SUMMARY`, `DOCUMENT_SUMMARY`, `QA_ANSWER` |
| `source_id` | `UUID` | `NOT NULL` | Equals `collection_summary_id`, `document_summary_id`, or immutable Q&A `query_id` |
| `collection_summary_id` | `UUID` | `NULL` | Composite FK `(workspace_id, collection_summary_id) -> collection_summaries(workspace_id, id) ON DELETE CASCADE` |
| `document_summary_id` | `UUID` | `NULL` | Composite FK `(workspace_id, document_summary_id) -> document_summaries(workspace_id, id) ON DELETE CASCADE` |
| `claim_index` | `INTEGER` | `NOT NULL` | Ordering within output |
| `claim_text` | `TEXT` | `NOT NULL` | Atomic verifiable statement |
| `verification_status` | `VARCHAR(32)` | `NOT NULL` | `VERIFIED`, `PARTIALLY_SUPPORTED`, `UNSUPPORTED`, `CONFLICTING` |
| `confidence` | `DOUBLE PRECISION` | `NOT NULL DEFAULT 0.0` | Verifier score `[0.0, 1.0]` |
| `verifier_notes` | `TEXT` | `NULL` | Reason if unsupported or conflicting |
| `created_at` | `TIMESTAMPTZ` | `NOT NULL DEFAULT NOW()` | |

Constraints & Indexes: `UNIQUE (workspace_id, id)` (`uq_claims_ws_id`), `CHECK ((source_type = 'COLLECTION_SUMMARY' AND collection_summary_id IS NOT NULL AND collection_summary_id = source_id AND document_summary_id IS NULL) OR (source_type = 'DOCUMENT_SUMMARY' AND document_summary_id IS NOT NULL AND document_summary_id = source_id AND collection_summary_id IS NULL) OR (source_type = 'QA_ANSWER' AND collection_summary_id IS NULL AND document_summary_id IS NULL))` (resolves polymorphic parent integrity while keeping 14 core entities; Q&A answer claims are cascade-deleted with `workspaces`), `(workspace_id, source_type, source_id)`.

### 3.11 `citations` (Multiple Citations per Claim Supported)
| Column | Type | Constraints | Notes |
|---|---|---|---|
| `id` | `UUID` | `PK` | Exposed via `GET /api/v1/citations/{id}` |
| `workspace_id` | `UUID` | `NOT NULL` | Enforced across claim, page, element, and evidence FKs |
| `claim_id` | `UUID` | `NOT NULL` | Composite FK `-> claims(workspace_id, id) ON DELETE CASCADE` |
| `evidence_id` | `UUID` | `NULL` | Composite FK `(workspace_id, document_id, page_id, page_number, evidence_id) -> evidence_records(...)` (`MATCH SIMPLE`) |
| `document_id` | `UUID` | `NOT NULL` | Composite FK `-> pages` |
| `page_id` | `UUID` | `NOT NULL` | Composite FK `-> pages` |
| `element_id` | `UUID` | `NULL` | Composite FK `(workspace_id, document_id, page_id, page_number, element_id) -> document_elements(...)` (`MATCH SIMPLE`) |
| `page_number` | `INTEGER` | `NOT NULL` | Exact 1-indexed page number (bound to `pages`) |
| `quoted_text` | `TEXT` | `NOT NULL` | Verbatim source quote |
| `location_metadata` | `JSONB` | `NOT NULL DEFAULT '{}'` | Bounding box + spreadsheet sheet/row/col |
| `support_score` | `DOUBLE PRECISION` | `NOT NULL DEFAULT 1.0` | |
| `created_at` | `TIMESTAMPTZ` | `NOT NULL DEFAULT NOW()` | |

Constraints & Indexes: `FK (workspace_id, claim_id) -> claims(workspace_id, id) ON DELETE CASCADE`, `FK (workspace_id, document_id, page_id, page_number) -> pages(workspace_id, document_id, id, page_number) ON DELETE CASCADE`, `FK (workspace_id, document_id, page_id, page_number, element_id) -> document_elements(workspace_id, document_id, page_id, page_number, id) ON DELETE SET NULL`, `FK (workspace_id, document_id, page_id, page_number, evidence_id) -> evidence_records(workspace_id, document_id, page_id, page_number, evidence_id) ON DELETE SET NULL`, `(claim_id)`, `(document_id, page_number)`.

### 3.12 `conflicts`
| Column | Type | Constraints | Notes |
|---|---|---|---|
| `id` | `UUID` | `PK` | |
| `workspace_id` | `UUID` | `FK -> workspaces.id ON DELETE CASCADE, NOT NULL` | Exposed via `GET /api/v1/conflicts/{workspace_id}` |
| `evidence_a_id` | `UUID` | `NOT NULL` | Composite FK `(workspace_id, evidence_a_id) -> evidence_records(workspace_id, evidence_id)` |
| `evidence_b_id` | `UUID` | `NOT NULL` | Composite FK `(workspace_id, evidence_b_id) -> evidence_records(workspace_id, evidence_id)` |
| `conflict_type` | `VARCHAR(64)` | `NOT NULL` | `NUMERIC_MISMATCH`, `TEMPORAL_MISMATCH`, `POLICY_CONTRADICTION`, `ENTITY_DISCREPANCY` |
| `detection_method` | `VARCHAR(32)` | `NOT NULL` | `DETERMINISTIC`, `LLM_SEMANTIC`, `HYBRID` |
| `severity` | `VARCHAR(16)` | `NOT NULL` | `CRITICAL`, `HIGH`, `MEDIUM`, `LOW` |
| `description` | `TEXT` | `NOT NULL` | Human-readable explanation preserving both claims |
| `resolution_status` | `VARCHAR(32)` | `NOT NULL DEFAULT 'OPEN'` | `OPEN`, `ACKNOWLEDGED`, `RESOLVED_EXPLAINED` |
| `metadata` | `JSONB` | `NOT NULL DEFAULT '{}'` | Numeric delta, unit normalization notes |
| `created_at` | `TIMESTAMPTZ` | `NOT NULL DEFAULT NOW()` | |

Constraints & Indexes: `FK (workspace_id, evidence_a_id) -> evidence_records(workspace_id, evidence_id) ON DELETE CASCADE`, `FK (workspace_id, evidence_b_id) -> evidence_records(workspace_id, evidence_id) ON DELETE CASCADE`, `CHECK (evidence_a_id <> evidence_b_id)`, `(workspace_id, severity, resolution_status)`.

### 3.13 `processing_jobs`
| Column | Type | Constraints | Notes |
|---|---|---|---|
| `id` | `UUID` | `PK` | Exposed via `GET /api/v1/jobs/{id}` |
| `workspace_id` | `UUID` | `FK -> workspaces.id ON DELETE CASCADE, NOT NULL` | |
| `document_id` | `UUID` | `NULL` | Composite FK `(workspace_id, document_id) -> documents(workspace_id, id) ON DELETE CASCADE` (`MATCH SIMPLE`) |
| `job_type` | `VARCHAR(32)` | `NOT NULL` | `INGESTION`, `SUMMARIZATION`, `CONFLICT_SCAN`, `EVALUATION` |
| `status` | `VARCHAR(32)` | `NOT NULL DEFAULT 'QUEUED'` | `QUEUED`, `RUNNING`, `PARTIAL_SUCCESS`, `COMPLETED`, `FAILED`, `CANCELLED` |
| `current_stage` | `VARCHAR(64)` | `NOT NULL DEFAULT 'QUEUED'` | `UPLOADED`, `PARSING`, `OCR`, `EVIDENCE_EXTRACTION`, `INDEXING`, `SUMMARIZING`, `VERIFYING`, `DONE` |
| `progress_percent` | `DOUBLE PRECISION` | `NOT NULL DEFAULT 0.0` | `0.0` to `100.0` |
| `total_units` | `INTEGER` | `NOT NULL DEFAULT 0` | e.g., total pages |
| `processed_units` | `INTEGER` | `NOT NULL DEFAULT 0` | e.g., processed pages |
| `failed_units` | `INTEGER` | `NOT NULL DEFAULT 0` | |
| `celery_task_id` | `VARCHAR(128)` | `NULL` | Celery task correlation ID |
| `error_details` | `JSONB` | `NULL` | Structured error code, message, failing pages |
| `started_at` | `TIMESTAMPTZ` | `NULL` | |
| `completed_at` | `TIMESTAMPTZ` | `NULL` | |
| `created_at` | `TIMESTAMPTZ` | `NOT NULL DEFAULT NOW()` | |

Constraints & Indexes: `FK (workspace_id, document_id) -> documents(workspace_id, id) ON DELETE CASCADE`, `UNIQUE (workspace_id, id)` (`uq_processing_jobs_ws_id`), `(workspace_id, created_at DESC)`, `(status)`.

### 3.14 `coverage_records`
| Column | Type | Constraints | Notes |
|---|---|---|---|
| `id` | `UUID` | `PK` | |
| `workspace_id` | `UUID` | `NOT NULL` | Composite FK `-> documents(workspace_id, id)` |
| `document_id` | `UUID` | `NOT NULL` | Composite FK `-> documents(workspace_id, id)` |
| `page_id` | `UUID` | `NULL` | Composite FK `(workspace_id, document_id, page_id, page_number) -> pages(...)` (`MATCH SIMPLE`) |
| `page_number` | `INTEGER` | `NOT NULL` | |
| `sheet_name` | `VARCHAR(255)` | `NULL` | Spreadsheet sheet if applicable |
| `status` | `VARCHAR(32)` | `NOT NULL` | `PENDING`, `INDEXED`, `OCR_APPLIED`, `SKIPPED`, `FAILED` |
| `elements_extracted` | `INTEGER` | `NOT NULL DEFAULT 0` | |
| `evidence_extracted` | `INTEGER` | `NOT NULL DEFAULT 0` | |
| `error_reason` | `TEXT` | `NULL` | Non-null when `SKIPPED` or `FAILED` |
| `updated_at` | `TIMESTAMPTZ` | `NOT NULL DEFAULT NOW()` | |

Constraints & Indexes: `FK (workspace_id, document_id) -> documents(workspace_id, id) ON DELETE CASCADE`, `FK (workspace_id, document_id, page_id, page_number) -> pages(workspace_id, document_id, id, page_number) ON DELETE CASCADE`, `UNIQUE (document_id, page_number)`, `(workspace_id, status)`.

---

## 4. Migration Plan (Alembic)

1. **`0001_initial_schema.py`**: Creates `vector` and `pgcrypto` extensions on PostgreSQL, all 14 core entities (`workspaces`, `documents`, `pages`, `document_elements`, `chunks`, `evidence_records`, `embeddings`, `document_summaries`, `collection_summaries`, `claims`, `citations`, `conflicts`, `processing_jobs`, `coverage_records`), composite provenance foreign keys (`F0-2`), `claims` polymorphic parent check & cascade FKs (`F0-3`), `documents` primary checksum partial unique index (`uq_documents_workspace_sha256_primary`), GIN FTS/JSONB indexes, and `embeddings` HNSW cosine index.
2. **`0002_evaluation_runs_optional.py`** (Phase 4/5): If persisted evaluation runs are stored in PostgreSQL rather than JSON artifacts alone, adds `evaluation_runs` / `evaluation_metrics` cleanly without altering the 14 core entities.
