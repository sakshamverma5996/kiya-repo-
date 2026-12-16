# DATABASE_DESIGN.md — Local SQLite + Portable Dual-Dialect Schema

**Primary Desktop Engine**: SQLite (`WAL` mode, `foreign_keys=ON`, `busy_timeout=5000`) stored under `%LOCALAPPDATA%\DocumentIntelligence\db\doc_intel.db` (overrideable via `DATABASE_URL` / `DESKTOP_DATA_DIR`).  
**PostgreSQL Parity**: Preserved via `PortableUUID`, `PortableJSONB`, `PortableUUIDArray`, `PortableVector`, and `PortableTSVector` in `backend/app/core/database.py` so Alembic migrations (`0001_initial_schema`, `0002_desktop_grok_tables`) run cleanly on both SQLite and PostgreSQL.

---

## 1. Preserved Core Tables (`0001_initial_schema`)

All 14 original entities remain intact:
1. `workspaces` — Document collections / workspaces
2. `documents` — Uploaded document metadata, SHA-256 checksum, local storage URI, `page_count`, `ingestion_status`
3. `pages` — Page / sheet text, `page_number`, `sheet_name`, dimensions, `rendered_image_uri`, `ocr_confidence`
4. `document_elements` — Fine-grained paragraphs, headings, tables, OCR blocks, spreadsheet cells (`bbox`, `spreadsheet_ref`)
5. `chunks`
6. `evidence_records`
7. `embeddings`
8. `document_summaries`
9. `collection_summaries`
10. `claims`
11. `citations`
12. `conflicts`
13. `processing_jobs` — Persistent ingestion job state, stage progress, counters, error details
14. `coverage_records` — Explicit per-page accounting (`INDEXED`, `OCR_APPLIED`, `SKIPPED`, `FAILED`)

---

## 2. Desktop & Grok Tables (`0002_desktop_grok_tables`)

### 2.1 `ai_remote_files`
Tracks original files uploaded to `https://api.x.ai/v1/files` so remote retention and deletion are explicit and recoverable across app restarts.
- `id` (`UUID` / `CHAR(36)` PK)
- `workspace_id` (`UUID` FK `workspaces.id` ON DELETE CASCADE)
- `document_id` (`UUID` FK `documents.id` ON DELETE CASCADE)
- `provider` (`VARCHAR(32)`, default `'grok'`)
- `remote_file_id` (`VARCHAR(255)`, NOT NULL, indexed)
- `upload_strategy` (`VARCHAR(32)`: `'FILES_API'`, `'EXTRACTED_TEXT'`, `'VISION'`)
- `status` (`VARCHAR(32)`: `'ACTIVE'`, `'DELETED'`, `'EXPIRED'`, `'DELETE_FAILED'`)
- `byte_size` (`BIGINT`, NOT NULL DEFAULT 0)
- `expires_at` (`TIMESTAMPTZ`, NULL)
- `created_at` (`TIMESTAMPTZ`)
- `deleted_at` (`TIMESTAMPTZ`, NULL)

### 2.2 `ai_usage_logs`
Tracks Grok API requests, token consumption, cache hits, latency, and estimated USD spend locally.
- `id` (`UUID` PK)
- `workspace_id` (`UUID` FK `workspaces.id` ON DELETE SET NULL, NULL)
- `document_id` (`UUID` FK `documents.id` ON DELETE SET NULL, NULL)
- `provider` (`VARCHAR(32)`, default `'grok'`)
- `model` (`VARCHAR(128)`, NOT NULL)
- `operation` (`VARCHAR(64)`: `'TEST_CONNECTION'`, `'SUMMARY'`, `'QA'`, `'MULTI_DOC_QA'`, `'COMPARE'`, `'CONTRADICTIONS'`, `'OCR_VISION'`)
- `input_tokens` (`INTEGER`, default 0)
- `cached_tokens` (`INTEGER`, default 0)
- `output_tokens` (`INTEGER`, default 0)
- `reasoning_tokens` (`INTEGER`, default 0)
- `total_tokens` (`INTEGER`, default 0)
- `estimated_cost_usd` (`FLOAT`, default 0.0)
- `latency_ms` (`FLOAT`, default 0.0)
- `status` (`VARCHAR(32)`: `'SUCCESS'`, `'ERROR'`)
- `error_code` (`VARCHAR(64)`, NULL)
- `created_at` (`TIMESTAMPTZ`)

### 2.3 `conversations` & `conversation_messages`
Persists single-document and multi-document Q&A threads across desktop restarts.
- `conversations`: `id` (PK), `workspace_id` (FK `workspaces.id` CASCADE), `scope_type` (`'DOCUMENT'` | `'MULTI_DOCUMENT'`), `document_ids` (`PortableUUIDArray`), `title` (`VARCHAR(255)`), `created_at`, `updated_at`
- `conversation_messages`: `id` (PK), `conversation_id` (FK `conversations.id` CASCADE), `role` (`'user'` | `'assistant'`), `content` (`TEXT`), `insufficient_evidence` (`BOOLEAN`, default false), `citations` (`PortableJSONB`), `usage` (`PortableJSONB`), `created_at`

### 2.4 `app_settings`
Non-secret local user preferences persisted in SQLite (`XAI_API_KEY` is NEVER stored here — Windows Credential Manager only):
- `key` (`VARCHAR(128)` PK)
- `value` (`PortableJSONB`)
- `updated_at` (`TIMESTAMPTZ`)

### 2.5 Local Document Search Index (`pages_fts` on SQLite / `ILIKE` fallback)
On SQLite connections, `Migration 0002` (or database initialization check) maintains `pages_fts` (SQLite FTS5 virtual table indexing `document_id`, `page_number`, `raw_text`) cleanly synced when documents/pages are inserted or deleted, with clean SQL `LIKE`/`ILIKE` fallback if FTS5 is unavailable.

---

## 3. Deletion, Persistence & Backup Strategy
- **Local Document Deletion**: Deletes `Document` row (cascading to `pages`, `document_elements`, `coverage_records`, `document_summaries`, `claims`, `citations`, `ai_remote_files`) AND deletes `storage/workspaces/{ws}/{doc}/...` bytes on disk after optionally deleting remote xAI `file_id`s.
- **Database Backup**: User can back up `%LOCALAPPDATA%\DocumentIntelligence\db\doc_intel.db` (via SQLite online backup API `sqlite3.Connection.backup`) + `storage/` directory without stopping external services.
