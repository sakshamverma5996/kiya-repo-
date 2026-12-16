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
| `file_extension` | `VARCHAR(16)` | `NOT NULL` | `pdf`, `docx`, `xlsx`, `csv`, `txt`, `png`, `jpg`, `tiff` |
| `file_size_bytes` | `BIGINT` | `NOT NULL` | |
| `sha256_checksum` | `CHAR(64)` | `NOT NULL` | Deduplication & integrity verification |
| `storage_uri` | `TEXT` | `NOT NULL` | Local path or `s3://` URI |
| `page_count` | `INTEGER` | `NOT NULL DEFAULT 0` | Total pages or logical sheets/segments |
| `ingestion_status` | `VARCHAR(32)` | `NOT NULL DEFAULT 'PENDING'` | `PENDING`, `PROCESSING`, `INDEXED`, `PARTIAL_SUCCESS`, `FAILED` |
| `metadata` | `JSONB` | `NOT NULL DEFAULT '{}'` | Author, title, sheet names, PDF metadata |
| `created_at` | `TIMESTAMPTZ` | `NOT NULL DEFAULT NOW()` | |
| `updated_at` | `TIMESTAMPTZ` | `NOT NULL DEFAULT NOW()` | |

Indexes: `(workspace_id, created_at DESC)`, `UNIQUE (workspace_id, sha256_checksum)`.

### 3.3 `pages`
| Column | Type | Constraints | Notes |
|---|---|---|---|
| `id` | `UUID` | `PK` | Page identifier |
| `workspace_id` | `UUID` | `FK -> workspaces.id ON DELETE CASCADE, NOT NULL` | Denormalized for fast workspace scoping |
| `document_id` | `UUID` | `FK -> documents.id ON DELETE CASCADE, NOT NULL` | |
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

Indexes: `UNIQUE (document_id, page_number)`, `(workspace_id, document_id)`.

### 3.4 `document_elements`
| Column | Type | Constraints | Notes |
|---|---|---|---|
| `id` | `UUID` | `PK` | Element identifier (referenced by `evidence_records.element_id`) |
| `workspace_id` | `UUID` | `FK -> workspaces.id ON DELETE CASCADE, NOT NULL` | |
| `document_id` | `UUID` | `FK -> documents.id ON DELETE CASCADE, NOT NULL` | |
| `page_id` | `UUID` | `FK -> pages.id ON DELETE CASCADE, NOT NULL` | |
| `page_number` | `INTEGER` | `NOT NULL` | Redundant fast lookup for exact page jumps |
| `element_index` | `INTEGER` | `NOT NULL` | Reading order index within page |
| `element_type` | `VARCHAR(32)` | `NOT NULL` | `heading`, `paragraph`, `table`, `table_cell`, `list_item`, `ocr_block`, `spreadsheet_row`, `caption` |
| `content_text` | `TEXT` | `NOT NULL` | Normalized element text |
| `bbox` | `JSONB` | `NULL` | `{"x0": float, "y0": float, "x1": float, "y1": float, "unit": "pt|px"}` |
| `spreadsheet_ref` | `JSONB` | `NULL` | `{"sheet_name": str, "row_index": int, "column_index": int, "cell_range": str, "column_header": str, "formula": str|null}` |
| `confidence` | `DOUBLE PRECISION` | `NOT NULL DEFAULT 1.0` | Parser/OCR confidence `[0.0, 1.0]` |
| `metadata` | `JSONB` | `NOT NULL DEFAULT '{}'` | Heading level, table dimensions, font hints |
| `created_at` | `TIMESTAMPTZ` | `NOT NULL DEFAULT NOW()` | |

Indexes: `(page_id, element_index)`, `(workspace_id, document_id, page_number)`, GIN on `spreadsheet_ref`.

### 3.5 `chunks`
| Column | Type | Constraints | Notes |
|---|---|---|---|
| `id` | `UUID` | `PK` | Chunk identifier |
| `workspace_id` | `UUID` | `FK -> workspaces.id ON DELETE CASCADE, NOT NULL` | |
| `document_id` | `UUID` | `FK -> documents.id ON DELETE CASCADE, NOT NULL` | |
| `page_id` | `UUID` | `FK -> pages.id ON DELETE CASCADE, NOT NULL` | Primary anchor page |
| `page_number` | `INTEGER` | `NOT NULL` | |
| `chunk_index` | `INTEGER` | `NOT NULL` | |
| `element_ids` | `UUID[]` | `NOT NULL DEFAULT '{}'` | Contributing `document_elements.id` list |
| `content` | `TEXT` | `NOT NULL` | Normalized chunk text |
| `token_count` | `INTEGER` | `NOT NULL` | |
| `fts_vector` | `TSVECTOR` | `GENERATED ALWAYS AS (to_tsvector('english', content)) STORED` | PostgreSQL FTS / BM25-style ranking |
| `metadata` | `JSONB` | `NOT NULL DEFAULT '{}'` | Section title, sheet_name, bbox union |
| `created_at` | `TIMESTAMPTZ` | `NOT NULL DEFAULT NOW()` | |

Indexes: `GIN (fts_vector)`, `(workspace_id, document_id, page_number)`.

### 3.6 `evidence_records` (14-Field Evidence Record Contract)
Every row strictly satisfies the 14-field Evidence Record contract (`shared/schemas/evidence_record.schema.json`):

| # | Column | Type | Constraints | Contract Role |
|---|---|---|---|---|
| 1 | `evidence_id` | `UUID` | `PK` | Unique evidence record ID |
| 2 | `workspace_id` | `UUID` | `FK -> workspaces.id ON DELETE CASCADE, NOT NULL` | Workspace scope |
| 3 | `document_id` | `UUID` | `FK -> documents.id ON DELETE CASCADE, NOT NULL` | Original source document ID |
| 4 | `page_number` | `INTEGER` | `NOT NULL CHECK (page_number >= 1)` | Original source page number |
| 5 | `element_id` | `UUID` | `FK -> document_elements.id ON DELETE CASCADE, NOT NULL` | Source structural element |
| 6 | `element_type` | `VARCHAR(32)` | `NOT NULL` | `heading`, `paragraph`, `table`, `table_cell`, `list_item`, `ocr_block`, `spreadsheet_row`, `caption` |
| 7 | `subject` | `TEXT` | `NOT NULL` | Entity/topic (e.g., `"Acme Corp Revenue"`) |
| 8 | `predicate` | `VARCHAR(255)` | `NOT NULL` | Normalized attribute/relation (e.g., `"annual_revenue"`) |
| 9 | `value` | `TEXT` | `NOT NULL` | Extracted value (numeric string or statement) |
| 10 | `unit` | `VARCHAR(64)` | `NULL` | Unit if applicable (`"USD_MILLIONS"`, `"%"`, `"days"`) |
| 11 | `reporting_period` | `VARCHAR(128)` | `NULL` | Temporal scope (`"FY2025"`, `"Q3 2024"`, `"2025-12-31"`) |
| 12 | `exact_source_text` | `TEXT` | `NOT NULL` | Verbatim excerpt from source element |
| 13 | `extraction_confidence` | `DOUBLE PRECISION` | `NOT NULL CHECK (extraction_confidence >= 0.0 AND extraction_confidence <= 1.0)` | Confidence score `[0.0, 1.0]` |
| 14 | `metadata` | `JSONB` | `NOT NULL DEFAULT '{}'` | Bbox `[x0,y0,x1,y1]`, spreadsheet `sheet_name`/`row_index`/`column_index`/`cell_range`, extractor version |

Additional audit columns: `page_id UUID FK -> pages.id`, `created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()`.
Indexes: `(workspace_id, subject, predicate)`, `(workspace_id, document_id, page_number)`, GIN on `metadata`, `GIN (to_tsvector('english', subject || ' ' || predicate || ' ' || value || ' ' || exact_source_text))`.

### 3.7 `embeddings`
| Column | Type | Constraints | Notes |
|---|---|---|---|
| `id` | `UUID` | `PK` | |
| `workspace_id` | `UUID` | `FK -> workspaces.id ON DELETE CASCADE, NOT NULL` | |
| `target_type` | `VARCHAR(32)` | `NOT NULL` | `CHUNK` or `EVIDENCE` |
| `chunk_id` | `UUID` | `FK -> chunks.id ON DELETE CASCADE, NULL` | Set when `target_type = 'CHUNK'` |
| `evidence_id` | `UUID` | `FK -> evidence_records.evidence_id ON DELETE CASCADE, NULL` | Set when `target_type = 'EVIDENCE'` |
| `model_name` | `VARCHAR(128)` | `NOT NULL` | Embedding model identifier |
| `embedding` | `VECTOR(768)` | `NOT NULL` | `pgvector` column (dimension configurable via migration/config) |
| `created_at` | `TIMESTAMPTZ` | `NOT NULL DEFAULT NOW()` | |

Constraint: `CHECK ((chunk_id IS NOT NULL AND evidence_id IS NULL) OR (chunk_id IS NULL AND evidence_id IS NOT NULL))`.
Index: `HNSW (embedding vector_cosine_ops)` with `m = 16, ef_construction = 64`; B-tree `(workspace_id, target_type)`.

### 3.8 `document_summaries`
| Column | Type | Constraints | Notes |
|---|---|---|---|
| `id` | `UUID` | `PK` | |
| `workspace_id` | `UUID` | `FK -> workspaces.id ON DELETE CASCADE, NOT NULL` | |
| `document_id` | `UUID` | `FK -> documents.id ON DELETE CASCADE, NOT NULL` | |
| `collection_summary_id` | `UUID` | `FK -> collection_summaries.id ON DELETE SET NULL, NULL` | Optional parent Level 3 summary |
| `summary_level` | `INTEGER` | `NOT NULL` | `1` (Page/Section Batch) or `2` (Document) |
| `page_range_start` | `INTEGER` | `NULL` | Used for Level 1 batches |
| `page_range_end` | `INTEGER` | `NULL` | Used for Level 1 batches |
| `summary_text` | `TEXT` | `NOT NULL` | |
| `structured_payload` | `JSONB` | `NOT NULL DEFAULT '{}'` | Sections, key metrics, risks, obligations |
| `coverage_stats` | `JSONB` | `NOT NULL DEFAULT '{}'` | `pages_total`, `pages_covered`, `coverage_ratio` |
| `verification_status` | `VARCHAR(32)` | `NOT NULL DEFAULT 'PENDING'` | `PENDING`, `VERIFIED`, `PARTIAL`, `FAILED` |
| `created_at` | `TIMESTAMPTZ` | `NOT NULL DEFAULT NOW()` | |

### 3.9 `collection_summaries`
| Column | Type | Constraints | Notes |
|---|---|---|---|
| `id` | `UUID` | `PK` | Returned by `POST /api/v1/summaries/generate` and `GET /api/v1/summaries/{id}` |
| `workspace_id` | `UUID` | `FK -> workspaces.id ON DELETE CASCADE, NOT NULL` | |
| `job_id` | `UUID` | `FK -> processing_jobs.id ON DELETE SET NULL, NULL` | |
| `title` | `VARCHAR(255)` | `NOT NULL` | |
| `summary_text` | `TEXT` | `NOT NULL` | Level 3 synthesis |
| `structured_payload` | `JSONB` | `NOT NULL DEFAULT '{}'` | Cross-doc themes, executive highlights |
| `coverage_manifest` | `JSONB` | `NOT NULL DEFAULT '{}'` | Full document & page coverage manifest |
| `verification_status` | `VARCHAR(32)` | `NOT NULL DEFAULT 'PENDING'` | `PENDING`, `VERIFIED`, `PARTIAL`, `FAILED` |
| `model_name` | `VARCHAR(128)` | `NOT NULL` | LLM used |
| `created_at` | `TIMESTAMPTZ` | `NOT NULL DEFAULT NOW()` | |

### 3.10 `claims`
| Column | Type | Constraints | Notes |
|---|---|---|---|
| `id` | `UUID` | `PK` | |
| `workspace_id` | `UUID` | `FK -> workspaces.id ON DELETE CASCADE, NOT NULL` | |
| `source_type` | `VARCHAR(32)` | `NOT NULL` | `COLLECTION_SUMMARY`, `DOCUMENT_SUMMARY`, `QA_ANSWER` |
| `source_id` | `UUID` | `NOT NULL` | Summary ID or Q&A query ID |
| `claim_index` | `INTEGER` | `NOT NULL` | Ordering within output |
| `claim_text` | `TEXT` | `NOT NULL` | Atomic verifiable statement |
| `verification_status` | `VARCHAR(32)` | `NOT NULL` | `VERIFIED`, `PARTIALLY_SUPPORTED`, `UNSUPPORTED`, `CONFLICTING` |
| `confidence` | `DOUBLE PRECISION` | `NOT NULL DEFAULT 0.0` | Verifier score `[0.0, 1.0]` |
| `verifier_notes` | `TEXT` | `NULL` | Reason if unsupported or conflicting |
| `created_at` | `TIMESTAMPTZ` | `NOT NULL DEFAULT NOW()` | |

Indexes: `(workspace_id, source_type, source_id)`.

### 3.11 `citations` (Multiple Citations per Claim Supported)
| Column | Type | Constraints | Notes |
|---|---|---|---|
| `id` | `UUID` | `PK` | Exposed via `GET /api/v1/citations/{id}` |
| `workspace_id` | `UUID` | `FK -> workspaces.id ON DELETE CASCADE, NOT NULL` | |
| `claim_id` | `UUID` | `FK -> claims.id ON DELETE CASCADE, NOT NULL` | Enables 1:N citations per claim |
| `evidence_id` | `UUID` | `FK -> evidence_records.evidence_id ON DELETE SET NULL, NULL` | Linked structured evidence |
| `document_id` | `UUID` | `FK -> documents.id ON DELETE CASCADE, NOT NULL` | Source document |
| `page_id` | `UUID` | `FK -> pages.id ON DELETE CASCADE, NOT NULL` | Source page row |
| `element_id` | `UUID` | `FK -> document_elements.id ON DELETE SET NULL, NULL` | Source element |
| `page_number` | `INTEGER` | `NOT NULL` | Exact 1-indexed page number |
| `quoted_text` | `TEXT` | `NOT NULL` | Verbatim source quote |
| `location_metadata` | `JSONB` | `NOT NULL DEFAULT '{}'` | Bounding box + spreadsheet sheet/row/col |
| `support_score` | `DOUBLE PRECISION` | `NOT NULL DEFAULT 1.0` | |
| `created_at` | `TIMESTAMPTZ` | `NOT NULL DEFAULT NOW()` | |

Indexes: `(claim_id)`, `(document_id, page_number)`.

### 3.12 `conflicts`
| Column | Type | Constraints | Notes |
|---|---|---|---|
| `id` | `UUID` | `PK` | |
| `workspace_id` | `UUID` | `FK -> workspaces.id ON DELETE CASCADE, NOT NULL` | Exposed via `GET /api/v1/conflicts/{workspace_id}` |
| `evidence_a_id` | `UUID` | `FK -> evidence_records.evidence_id ON DELETE CASCADE, NOT NULL` | First conflicting source (preserved) |
| `evidence_b_id` | `UUID` | `FK -> evidence_records.evidence_id ON DELETE CASCADE, NOT NULL` | Second conflicting source (preserved) |
| `conflict_type` | `VARCHAR(64)` | `NOT NULL` | `NUMERIC_MISMATCH`, `TEMPORAL_MISMATCH`, `POLICY_CONTRADICTION`, `ENTITY_DISCREPANCY` |
| `detection_method` | `VARCHAR(32)` | `NOT NULL` | `DETERMINISTIC`, `LLM_SEMANTIC`, `HYBRID` |
| `severity` | `VARCHAR(16)` | `NOT NULL` | `CRITICAL`, `HIGH`, `MEDIUM`, `LOW` |
| `description` | `TEXT` | `NOT NULL` | Human-readable explanation preserving both claims |
| `resolution_status` | `VARCHAR(32)` | `NOT NULL DEFAULT 'OPEN'` | `OPEN`, `ACKNOWLEDGED`, `RESOLVED_EXPLAINED` |
| `metadata` | `JSONB` | `NOT NULL DEFAULT '{}'` | Numeric delta, unit normalization notes |
| `created_at` | `TIMESTAMPTZ` | `NOT NULL DEFAULT NOW()` | |

Constraint: `CHECK (evidence_a_id <> evidence_b_id)`.
Indexes: `(workspace_id, severity, resolution_status)`.

### 3.13 `processing_jobs`
| Column | Type | Constraints | Notes |
|---|---|---|---|
| `id` | `UUID` | `PK` | Exposed via `GET /api/v1/jobs/{id}` |
| `workspace_id` | `UUID` | `FK -> workspaces.id ON DELETE CASCADE, NOT NULL` | |
| `document_id` | `UUID` | `FK -> documents.id ON DELETE CASCADE, NULL` | Null for workspace-wide summary/conflict jobs |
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

Indexes: `(workspace_id, created_at DESC)`, `(status)`.

### 3.14 `coverage_records`
| Column | Type | Constraints | Notes |
|---|---|---|---|
| `id` | `UUID` | `PK` | |
| `workspace_id` | `UUID` | `FK -> workspaces.id ON DELETE CASCADE, NOT NULL` | Exposed via `GET /api/v1/workspaces/{id}/coverage` |
| `document_id` | `UUID` | `FK -> documents.id ON DELETE CASCADE, NOT NULL` | |
| `page_id` | `UUID` | `FK -> pages.id ON DELETE CASCADE, NULL` | |
| `page_number` | `INTEGER` | `NOT NULL` | |
| `sheet_name` | `VARCHAR(255)` | `NULL` | Spreadsheet sheet if applicable |
| `status` | `VARCHAR(32)` | `NOT NULL` | `PENDING`, `INDEXED`, `OCR_APPLIED`, `SKIPPED`, `FAILED` |
| `elements_extracted` | `INTEGER` | `NOT NULL DEFAULT 0` | |
| `evidence_extracted` | `INTEGER` | `NOT NULL DEFAULT 0` | |
| `error_reason` | `TEXT` | `NULL` | Non-null when `SKIPPED` or `FAILED` |
| `updated_at` | `TIMESTAMPTZ` | `NOT NULL DEFAULT NOW()` | |

Indexes: `UNIQUE (document_id, page_number)`, `(workspace_id, status)`.

---

## 4. Migration Plan (Alembic)

1. **`0001_enable_extensions_and_core_tables.py`**: Creates `pgvector` and `pgcrypto` extensions, plus `workspaces`, `documents`, `pages`, `document_elements`, `chunks`, `evidence_records`, `embeddings`, `processing_jobs`, `coverage_records`.
2. **`0002_intelligence_outputs_and_verification.py`**: Creates `collection_summaries`, `document_summaries`, `claims`, `citations`, `conflicts`, plus all composite, GIN, and HNSW indexes.
3. **`0003_evaluation_runs_optional.py`** (Phase 4/5): If persisted evaluation runs are stored in PostgreSQL rather than JSON artifacts alone, adds `evaluation_runs` / `evaluation_metrics` cleanly without altering the 14 core entities.
