# Document Intelligence Platform (`document-intelligence`)

Local-first **Windows Desktop Application** combining an Electron + React + TypeScript UI, a PyInstaller-packaged Python FastAPI sidecar, local SQLite (`WAL` + `FTS5`) persistence, deterministic multi-format document extraction, and **xAI Grok API** intelligence with local provenance citation verification.

## Current Status

- **Desktop + Grok Integration & Windows Packaging**: Complete on `main` (see [PROJECT_STATUS.md](PROJECT_STATUS.md) and [final-project-completion-report.md](reviews/final-project-completion-report.md))
- **Automated Verification**:
  - Backend Desktop, Grok Mocked, Security, Extraction, Migrations & Phase 2A Suite: `74 passed, 1 skipped` (`test_live_xai_grok_connection_smoke` skipped when `XAI_API_KEY` is unset)
  - Frontend Build & Contract Parity Suite: `4 passed, 0 failed` (`tsc --noEmit && vite build` + `api_client_contract.test.mjs`)
  - Packaged Sidecar Smoke Test (`docintel-backend.exe`): Passed against clean SQLite database (`PACKAGED_ELECTRON_BACKEND_OK`)

## Key Documents

- [DESKTOP_SETUP.md](DESKTOP_SETUP.md) — Developer setup, test commands, and Windows installer build steps
- [USER_GUIDE.md](USER_GUIDE.md) — End-user guide for all 6 desktop screens & Grok API setup
- [ARCHITECTURE.md](ARCHITECTURE.md) — Desktop shell, sidecar IPC security, `LocalJobManager`, Grok provider, and `CitationValidator`
- [DATABASE_DESIGN.md](DATABASE_DESIGN.md) — SQLite WAL + FTS5 local database + remote file & token usage schema
- [API_CONTRACTS.md](API_CONTRACTS.md) — `/api/v1` endpoint contracts
- [PROJECT_STATUS.md](PROJECT_STATUS.md) — Milestone & feature verification matrix
- [shared/](shared/) — Canonical JSON Schemas
- [reviews/final-project-completion-report.md](reviews/final-project-completion-report.md) — Final verification report
