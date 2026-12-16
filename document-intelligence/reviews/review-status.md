# Review Status

- **Current milestone**: Phase 1.1 — Live Infrastructure Verification (Docker, PostgreSQL 16 + `pgvector`, Redis & Celery)
- **Current Git branch**: `develop`
- **Stabilization baseline commit**: `909258f7b059b4e00cdcc8d11a7cd886789f4bbe` (followed by Phase 1.1 live-verification test & status commit)
- **Review status**: `READY_FOR_REVIEW` (Antigravity sole coordinator; Phase 1.1 live infrastructure checks executed and awaiting project-owner approval before Phase 2)

> Historical audit reports (`review-history/20261216-114200-phase0.md`, `review-history/20261216-121500-phase0-rejected.md`, `latest-review.md`) are preserved intact. External CodeX communication is discontinued.

## Findings

| Finding ID | Severity | Description | Assigned Role | Status |
|---|---|---|---|---|
| `F0-1` | `HIGH` | Phase 1 scope mismatch across architecture and contracts | Coordinator | `FIXED` (docs, contracts, DTO, API & extraction aligned) |
| `F0-2` | `HIGH` | Composite provenance FKs across workspace/document/page/element/evidence | Backend / QA | `VERIFIED` (verified on both SQLite and live PostgreSQL 16.16 `doc_intel_verify`) |
| `F0-3` | `MEDIUM` | Claim source parent integrity and workspace ownership | Backend / QA | `VERIFIED` (verified on both SQLite and live PostgreSQL 16.16 `doc_intel_verify`, including `ON DELETE CASCADE` & `ON DELETE SET NULL`) |
| `F0-4` | `MEDIUM` | Stale submitted SHA | Coordinator | `FIXED` (exact final `develop` SHA frozen and reported) |
| `F1-1` | `HIGH` | PostgreSQL 16 + pgvector migration not executed on live target | Coordinator / QA | `VERIFIED` (`pgvector/pgvector:pg16` 16.16 healthy; `alembic upgrade head -> downgrade base -> upgrade head` + 14 tables + `vector` 1.0.0 HNSW + live PG/Redis/Celery tests passed on isolated `doc_intel_verify`) |
| `F1-2` | `MEDIUM` | Unauthenticated workspace/document/job routes | Coordinator / Backend | `MITIGATED` (`trusted_local` boundary enforced via `APP_HOST=127.0.0.1`, `DEPLOYMENT_BOUNDARY=trusted_local`, `127.0.0.1` Compose port bindings; auth required before non-local deployment) |
| `F1-3` | `LOW` | Upload buffering & batch memory spike | Backend / QA | `FIXED` (per-file + remaining-batch capped reads, `MAX_UPLOAD_BATCH_MB=200`, storage rollback cleanup, Celery dispatch failure recovery, and regression tests) |

## Fixes completed

- Started Docker Desktop (`29.7.2`) and brought up healthy `postgres` (`pgvector/pgvector:pg16`, `16.16`) and `redis` (`redis:7-alpine`) containers on `127.0.0.1`.
- Executed live Alembic `upgrade head -> downgrade base -> upgrade head` on isolated database `doc_intel_verify` (all 14 tables, `vector 1.0.0`, `pgcrypto 1.3`, 49 indexes, 83 constraints verified).
- Added and executed `backend/tests/test_postgres_redis_integration.py` covering live PostgreSQL 16 + `pgvector` cosine similarity, `F0-2`/`F0-3` negative constraints & cascades, FastAPI E2E PDF upload/dedup/rollback/coverage, Redis `PING`, and live Celery (`--pool=solo`) worker task registration, execution, and failure handling.

## Tests

- Fast SQLite/unit/parity suite (`.\.venv\Scripts\pytest.exe -v` without `PG_VERIFY_*` env vars): **50 passed, 4 skipped** (live PG/Redis/Celery suite cleanly gated by `PG_VERIFY_*`).
- Live PostgreSQL 16 + `pgvector` + Redis + Celery suite (`.\.venv\Scripts\pytest.exe -v tests/test_postgres_redis_integration.py` against `doc_intel_verify`): **4 passed, 0 failed**.
- `git diff --check`: clean.

## Remaining issues

- `F1-2` (Deployment boundary): Add user authentication and workspace membership checks before deploying outside `trusted_local` / private network.
- `PaddleOCR` / `Docling`: Not installed in local Windows `.venv` (Phase 2 container/runtime scope; missing OCR runtime explicitly emits `FAILED` `coverage_records`).
- `MinIO`: Container profile (`--profile minio`) not started in Phase 1.1; `MinioS3StorageBackend` remains unit-verified only.
