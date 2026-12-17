# DESKTOP_SETUP.md — Windows Desktop Setup, Build & Packaging Guide

## 1. End-User Installation (No Python, Docker, PostgreSQL, or Redis Required)

The packaged Windows desktop distribution bundles the Electron UI, React application, and frozen Python backend sidecar (`resources/backend/docintel-backend.exe`).

1. Locate the Windows packaged builds under `document-intelligence/frontend/release/`:
   - Windows Installer (NSIS, Desktop & Start Menu shortcuts): `Document Intelligence-0.1.0-setup-x64.exe`
   - Standalone Portable Executable: `Document Intelligence-0.1.0-portable-x64.exe`
   - Unpacked runnable folder: `win-unpacked\Document Intelligence.exe`
2. Launch `Document Intelligence-0.1.0-portable-x64.exe`, install via `Document Intelligence-0.1.0-setup-x64.exe`, or open `win-unpacked\Document Intelligence.exe`.
3. On startup, the desktop shell automatically:
   - Selects a free loopback port on `127.0.0.1`
   - Generates a fresh per-launch `DESKTOP_IPC_TOKEN`
   - Initializes `%LOCALAPPDATA%\DocumentIntelligence\doc_intel.db` (SQLite WAL mode + FTS5) and `%LOCALAPPDATA%\DocumentIntelligence\storage\`
   - Starts `docintel-backend.exe` and shuts it down cleanly when you close the window.
4. Open **Settings** inside the app and save your xAI Grok API key (`console.x.ai`), then click **Test Connection**.

---

## 2. Developer Mode (Running from Source on Windows)

### Prerequisites Verified
- **Python**: 3.11+ (verified with Python 3.14.6 in `backend/.venv`)
- **Node.js & npm**: Node 20+ / npm 10+ (verified with Node v24.19.0 / npm 11.17.0)
- No Docker, PostgreSQL, Redis, or Rust toolchain is required for Desktop Mode.

### Setup Commands
```powershell
# 1. Backend virtualenv & dependencies
cd document-intelligence\backend
python -m venv .venv
.\.venv\Scripts\pip.exe install -r requirements.txt

# 2. Frontend & Electron dependencies
cd ..\frontend
npm install

# 3. Launch Desktop App in development mode (spawns uvicorn via backend/.venv automatically)
npm run build
npm run electron:dev
```

*(For live Vite HMR UI development during UI coding, start `npm run dev` in one terminal, then launch Electron with `$env:VITE_DEV_SERVER_URL='http://127.0.0.1:5173'; npm run electron:dev`.)*

---

## 3. Packaging the Windows Desktop Binary from Source

Run the automated build script from `document-intelligence/`:
```powershell
.\scripts\build_windows_desktop.ps1
```

Manual steps equivalent to `build_windows_desktop.ps1`:
1. Build the frozen Python backend sidecar (`backend/dist/docintel-backend/docintel-backend.exe`):
   ```powershell
   cd document-intelligence\backend
   .\.venv\Scripts\python.exe -m PyInstaller --noconfirm --clean --onedir --name docintel-backend --add-data "alembic.ini;." --add-data "migrations;migrations" --collect-submodules app --collect-submodules ai_providers --collect-submodules uvicorn --collect-submodules keyring.backends --collect-submodules aiosqlite --collect-submodules greenlet --hidden-import sqlalchemy.dialects.sqlite --hidden-import sqlalchemy.sql.default_comparator --hidden-import httpx run_desktop_backend.py
   ```
2. Build React assets and package Windows executable (`frontend/release/`):
   ```powershell
   cd ..\frontend
   npm run electron:build
   ```

---

## 4. Automated Test Commands

- **Backend SQLite, Grok Mocked Integration, Citation Validation & Security Suite**:
  ```powershell
  cd document-intelligence\backend
  .\.venv\Scripts\pytest.exe -v --ignore=tests/test_postgres_redis_integration.py
  ```
- **Live PostgreSQL 16 + Redis 7 + Celery Regression Suite** *(optional legacy/infra check when Docker `docintel-postgres` and `docintel-redis` are running)*:
  ```powershell
  .\.venv\Scripts\pytest.exe -v tests/test_postgres_redis_integration.py
  ```
- **Live xAI Grok API Smoke Check** *(runs only when `XAI_API_KEY` is explicitly exported)*:
  ```powershell
  $env:XAI_API_KEY="xai-..."
  .\.venv\Scripts\pytest.exe -v tests/test_grok_provider_and_citation_validator.py -k live
  ```
- **Frontend & Electron Contract / Build Checks**:
  ```powershell
  cd ..\frontend
  npm run typecheck
  npm run build
  node --test tests/api_client_contract.test.mjs
  ```

---

## 5. Data Locations & Backups

- Default Windows AppData directory: `%LOCALAPPDATA%\DocumentIntelligence\`
  - SQLite database: `%LOCALAPPDATA%\DocumentIntelligence\doc_intel.db` (`WAL` mode)
  - Stored original documents & page PNG previews: `%LOCALAPPDATA%\DocumentIntelligence\storage\`
  - Sidecar logs: `%LOCALAPPDATA%\DocumentIntelligence\logs\`
- To back up your collections, close the app and copy `%LOCALAPPDATA%\DocumentIntelligence\`.
- Note on packaging artifacts: Keep `backend/build/`, `backend/dist/`, and `frontend/release/` ignored by Git (`.gitignore`) due to large binary size (~100–250+ MB packaged output).
