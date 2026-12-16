# Review Status

- **Current milestone**: Phase 1 — Technical Recovery & Stabilization (Core Backend, Schema Migrations & Ingestion Foundation)
- **Current Git branch**: `develop`
- **Audited baseline commit**: `d685fb56424635d644d33ee69b0dc96d5d531edd` (followed by Phase 1 stabilization commit — updated once frozen)
- **Review status**: `FIXING` (Antigravity sole coordinator per Phase 1 Technical Recovery directive; awaiting live PostgreSQL 16 + `pgvector` execution and owner review)

> Historical audit reports (`review-history/20261216-114200-phase0.md`, `review-history/20261216-121500-phase0-rejected.md`, `latest-review.md`) are preserved intact. External CodeX communication has been discontinued; Antigravity coordinates all five specialist roles directly.

## Findings

| Finding ID | Severity | Description | Assigned Role | Status |
|---|---|---|---|---|
| `F0-1` | `HIGH` | Phase 1 scope mismatch across architecture and contracts | Coordinator | `FIXED` (docs, contracts, DTO, API & extraction aligned) |
| `F0-2` | `HIGH` | Composite provenance FKs across workspace/document/page/element/evidence | Backend / QA | `IMPLEMENTED` (verified in ORM, offline PG DDL, and SQLite negative tests; live PG runtime pending `F1-1`) |
| `F0-3` | `MEDIUM` | Claim source parent integrity and workspace ownership | Backend / QA | `IMPLEMENTED` (verified in ORM, offline PG DDL, and SQLite negative/cascade tests; live PG runtime pending `F1-1`) |
| `F0-4` | `MEDIUM` | Stale submitted SHA | Coordinator | `FIXED` (exact final `develop` SHA frozen and reported) |
| `F1-1` | `HIGH` | PostgreSQL 16 + pgvector migration not executed on live target | Coordinator / QA | `BLOCKED` (Docker Desktop engine not running; no PostgreSQL service listening on `127.0.0.1:5432`) |
| `F1-2` | `MEDIUM` | Unauthenticated workspace/document/job routes | Coordinator / Backend | `MITIGATED` (`trusted_local` boundary enforced via `APP_HOST=127.0.0.1`, `DEPLOYMENT_BOUNDARY=trusted_local`, `127.0.0.1` Compose port bindings, startup warning; auth required before non-local deployment) |
| `F1-3` | `LOW` | Upload buffering & batch memory spike | Backend / QA | `FIXED` (per-file + remaining-batch capped reads, `MAX_UPLOAD_BATCH_MB=200`, storage rollback cleanup, Celery dispatch failure recovery, and regression tests) |

## Fixes completed

- Reconciled Phase 1 scope (`F0-1`), implemented `F0-2` composite FKs & `F0-3` claim parent integrity (`0001_initial_schema.py`, `entities.py`), and verified via SQLite negative/cascade tests and offline PG DDL (`alembic upgrade head --sql`).
- Bounded upload reads (`min(per_file, remaining_batch) + 1`), added `MAX_UPLOAD_BATCH_MB` (`F1-3`), added `delete_storage_uri` cleanup on DB rollback, and marked jobs/docs `FAILED` if Celery dispatch fails.
- Updated `ingestion_runner.py` async runner to run `read_bytes`/`process_bytes` via `asyncio.to_thread`, added the belt-and-suspenders `coverage_records` guard, and avoided overwriting `file_extension` with `"unknown"`.
- Configured `trusted_local` deployment boundary (`APP_HOST=127.0.0.1`, `DEPLOYMENT_BOUNDARY=trusted_local`, `127.0.0.1` Compose port bindings) and documented auth requirement prior to external exposure (`F1-2`).

## Tests

- Executed on final stabilized Phase 1 working tree via `document-intelligence/backend/.venv/Scripts/pytest.exe -v` in `document-intelligence/backend`: **50 passed, 0 failed, 0 skipped, 5 dependency deprecation warnings in 24.95s**.
- `git diff --check`: exited with code 0 (clean).
- `alembic upgrade head --sql`: exited with code 0 (PostgreSQL 16 + `pgvector` DDL verified offline).
- Live PostgreSQL 16 + `pgvector`: **NOT RUN** (Docker Desktop Linux engine unavailable and `127.0.0.1:5432` closed).

## Remaining issues

- `F1-1`: Run `alembic upgrade head` and `pytest` against a live PostgreSQL 16 + `pgvector` instance once Docker Desktop or PostgreSQL is running.
- `F1-2`: Add authenticated principals and workspace membership authorization before any deployment outside `trusted_local` / private-network boundary.
