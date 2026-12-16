# Independent Phase 0 Architecture Review

**Status:** REVIEW REJECTED — revisions required  
**Milestone:** Phase 0 — architecture, contracts, ownership, and workflow  
**Audited branch / commit:** `develop` / `c60b4f99b5f07bdbf4181cf4c68ba056ce721063` (full SHA verified with `git rev-parse HEAD`)  
**Submitted SHA:** `31f3e081e3c7ca027f0426b4d7acd67017febaba` in `reviews/review-status.md`  
**Working tree:** clean at audit time  
**Test status:** No application tests were run; the repository contains only Phase 0 scaffold files. This review is a specification/repository audit, not a runtime validation.

## Summary

The Phase 0 package exists and the seven architecture documents, 12 JSON schema files, communication protocol, and all seven local branches are present. The five specialist ownership roots are mostly disjoint, and `git worktree list` reports the repository worktree. However, Phase 0 is **not ready for approval**. The review request identifies a stale commit SHA, the Phase 1 scope conflicts between architecture and acceptance criteria, and the schema does not enforce relational consistency for source provenance. These issues make the next phase's scope and key evidence links insufficiently reliable.

## Findings

### F0-1 — HIGH — Phase 1 acceptance scope contradicts agent task allocation

- **Files:** `document-intelligence/ACCEPTANCE_CRITERIA.md` (Phase 1 checklist); `document-intelligence/AGENT_RESPONSIBILITIES.md:28-34`; `document-intelligence/API_CONTRACTS.md:61-84`.
- **Issue:** Acceptance criteria require PyMuPDF, Docling, PaddleOCR, and OpenPyXL adapters with bounding-box and spreadsheet provenance in Phase 1. Agent responsibilities also allocate scanned PDF/image OCR and XLSX/CSV/TXT parsing to Agent 2 in Phase 1. The API contract says uploads enqueue asynchronous Celery ingestion, while Agent 2's Phase 1 allocation does not clearly include the worker pipeline (the architecture assigns worker pipeline to Phase 2). Meanwhile the proposed Phase 1 plan narrows delivery to a PDF vertical slice and defers some formats. These describe materially different deliverables and cannot all be used as the Phase 1 gate.
- **Verification:** Read the cited sections; their stated scope and sequencing differ.
- **Correction:** Coordinator should choose and document one Phase 1 scope consistently across acceptance criteria, API semantics, responsibilities, project structure, and Phase 1 plan. Explicitly state supported formats, whether OCR and Celery execute in Phase 1, and what response/job states mean for formats deferred to later phases. Do not mark this gate complete until the corresponding fixtures and tests are specified.

### F0-2 — HIGH — Foreign keys allow provenance records to point across different workspaces/documents/pages

- **Files:** `document-intelligence/DATABASE_SCHEMA.md:79-115,135-156,219-234,237-253,276-291`; `document-intelligence/shared/schemas/evidence_record.schema.json`.
- **Issue:** Child rows independently reference `workspace_id`, `document_id`, `page_id`, `element_id`, or `evidence_id` using single-column foreign keys. The schema does not require these references to belong to the same workspace/document/page. For example, a citation may claim workspace A and document A while its `page_id` or `evidence_id` belongs to document B; an evidence record can name an `element_id` from another document. Such rows can satisfy every listed FK while breaking the platform's central exact-source guarantee. JSON Schema checks field shape, not these cross-record relationships.
- **Verification:** Reviewed relationship summary and detailed FK declarations; no composite foreign keys or equivalent integrity rules are specified for these ownership relationships.
- **Correction:** Define composite unique keys and composite foreign keys (or equivalent enforced transactional constraints) that bind workspace/document/page/element/evidence references to the same source chain. Add explicit checks that page numbers and any denormalized workspace/document IDs agree with their referenced rows. Add migration-level negative tests that attempt mismatched cross-workspace and cross-document links and assert rejection.

### F0-3 — MEDIUM — Claim source association is polymorphic but referential integrity is unspecified

- **Files:** `document-intelligence/DATABASE_SCHEMA.md:203-217`; `document-intelligence/SYSTEM_DESIGN.md:109-115`.
- **Issue:** `claims.source_type` and `claims.source_id` may refer to a collection summary, document summary, or Q&A query, but `source_id` has no FK and the Q&A query entity/table is not among the 14 entities. Deletion, orphan handling, and proof that a claim belongs to the stated workspace are therefore undefined. This weakens the durable audit trail for verified claims and citations.
- **Verification:** Schema lists a bare UUID `source_id` and only indexes `(workspace_id, source_type, source_id)`; no target relationships or Q&A query persistence model are specified.
- **Correction:** Choose an integrity-preserving representation before migrations: a shared persisted output/query parent with a real FK, separate nullable FKs with a constraint enforcing exactly one valid parent, or a documented immutable output record. Specify deletion behavior and workspace consistency. Update the entity count/contracts if a new entity is required.

### F0-4 — MEDIUM — Review submission SHA does not match the audited HEAD

- **Files:** `document-intelligence/reviews/review-status.md` (`Reviewed commit`); `agent-communication/codex.md` (`MSG-20261216-0004`); Git branch state.
- **Issue:** The formal submission and status point to `31f3e08...`, while current `develop`, `main`, and all five feature branches are at `c60b4f9...`. The current commit includes later protocol/review status changes. A review cannot be attributed unambiguously to the submitted commit until status records the exact commit actually audited.
- **Verification:** `git rev-parse HEAD`, `git branch -avv`, and the formal review request/status file were inspected. All seven branches point to `c60b4f9...`; status/request identify `31f3e08...`.
- **Correction:** Coordinator should freeze the reviewed tree and update `review-status.md` and the review request to the exact full SHA. If any files change after review, resubmit the new SHA for re-review.

## Other audit checks

- **Seven documents:** `SYSTEM_DESIGN.md`, `DATABASE_SCHEMA.md`, `API_CONTRACTS.md`, `AGENT_RESPONSIBILITIES.md`, `GIT_WORKFLOW.md`, `ACCEPTANCE_CRITERIA.md`, and `PROJECT_STRUCTURE.md` exist.
- **Schemas:** 12 JSON schema files exist (4 entity/shared schemas and 8 grouped API schemas). Antigravity reports parsing validation; this audit inspected the schemas but did not rerun a schema validator. The grouped API files do not by filename alone establish eleven independently machine-validated endpoint contracts; contract parity must be tested during implementation.
- **API coverage:** `API_CONTRACTS.md` describes eleven routes and request/response/error/job states. Concerns about scope and source integrity are in F0-1/F0-2. Phase 0 has no executable OpenAPI definition or implementation tests; none are claimed here.
- **Ownership:** Specialist application/test paths are distinct. Shared config and manifests that Agent 5 may need to influence are correctly assigned to their owning agents with a Coordinator escalation path. The ownership matrix is readable and consistent with the README/project structure at a high level.
- **Git/worktrees:** Repository root is correct; `develop`, `main`, and five `feature/*` branches exist and currently point to the same commit. `git worktree list` shows the primary checkout only; separate specialist worktrees are not present. Host subagent isolation modes are marked unverified in the workflow, appropriately.
- **Phase 1 scaffolding:** No application implementation was found; implementation and tests remain unstarted.

## Decision

**Do not approve Phase 0 and do not start Phase 1 yet.** Resolve F0-1 and F0-2, disposition F0-3, and resubmit with the exact frozen commit SHA. No application tests were run as part of this architecture review.

