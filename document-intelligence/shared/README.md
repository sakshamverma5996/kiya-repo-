# Shared Contracts (`document-intelligence/shared/`)

Owned exclusively by the **Coordinator**. Both Backend (Pydantic v2 models) and Frontend (TypeScript types) must conform to these JSON Schema (Draft 2020-12) definitions.

- `schemas/evidence_record.schema.json` — Mandatory 14-field Evidence Record contract.
- `schemas/extraction_result.schema.json` — Coordinator-frozen versioned Extraction Result DTO (`schema_version: "1.0.0"`) linking Agent 2 extractors, Agent 1 persistence, and Agent 3 intelligence.
- `schemas/entities.schema.json` — Canonical entity list (14 core tables) and shared domain enums.
- `schemas/error_response.schema.json` — Standard API error envelope.
- `schemas/job_status.schema.json` — Canonical `processing_jobs` statuses and stages.
- `api-contracts/health.schema.json` — Liveness (`GET /api/v1/health`) and dependency readiness (`GET /api/v1/ready`) schemas.
- `api-contracts/*.schema.json` — Request/response JSON Schemas for all 11 `/api/v1/*` endpoints.
