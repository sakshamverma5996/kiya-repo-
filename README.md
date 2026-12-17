# Document Intelligence — Windows Desktop Application + Grok API

Local-first Windows desktop application for uploading, extracting, searching, summarizing, comparing, and verifying evidence-backed answers across PDFs, scanned PDFs, DOCX, XLSX, CSV, and TXT collections using the **xAI Grok API** (`https://api.x.ai/v1`).

> No Docker, PostgreSQL, Redis, or manual Python environment setup is required for end users.

---

## Quick Start for Windows Users

1. **Download from GitHub Releases** (`v0.1.0`):
   - **Installer**: `Document Intelligence-0.1.0-setup-x64.exe` (creates Start Menu & Desktop shortcuts)
   - **Portable**: `Document Intelligence-0.1.0-portable-x64.exe` (single-file portable launch)
2. Open **Settings**, paste your xAI Grok API key ([console.x.ai](https://console.x.ai/)), click **Save Settings** (stored in Windows Credential Manager via `keyring`), and click **Test Connection**.
3. Upload files in **Dashboard**, inspect extracted pages & tables in **Document Viewer**, run single-doc or multi-doc summaries/Q&A/contradiction checks, and click any verified citation to jump straight to the exact source page.

---

## Build & Run from Source

```powershell
# 1. Backend virtualenv (Python 3.11+)
cd document-intelligence\backend
python -m venv .venv
.\.venv\Scripts\pip.exe install -r requirements.txt
.\.venv\Scripts\pip.exe install pyinstaller

# 2. Frontend + Electron dependencies (Node 20+)
cd ..\frontend
npm install
npm run build

# 3. Run Desktop App in development mode
npm run electron:dev

# 4. Or build Windows setup & portable executables (output: frontend/release/)
cd ..
.\scripts\build_windows_desktop.ps1
```

---

## Repository Map & Documentation

- [document-intelligence/README.md](document-intelligence/README.md) — Platform overview & documentation index
- [document-intelligence/DESKTOP_SETUP.md](document-intelligence/DESKTOP_SETUP.md) — Setup, test commands, PyInstaller + Electron packaging instructions
- [document-intelligence/USER_GUIDE.md](document-intelligence/USER_GUIDE.md) — End-user guide covering all 6 screens & privacy controls
- [document-intelligence/ARCHITECTURE.md](document-intelligence/ARCHITECTURE.md) — Desktop + local FastAPI sidecar + Grok API architecture
- [document-intelligence/DATABASE_DESIGN.md](document-intelligence/DATABASE_DESIGN.md) — SQLite WAL + FTS5 local schema & PostgreSQL parity
- [document-intelligence/API_CONTRACTS.md](document-intelligence/API_CONTRACTS.md) — REST `/api/v1` specification
- [document-intelligence/PROJECT_STATUS.md](document-intelligence/PROJECT_STATUS.md) — Feature verification matrix
- [document-intelligence/reviews/final-project-completion-report.md](document-intelligence/reviews/final-project-completion-report.md) — Full test & build verification report
