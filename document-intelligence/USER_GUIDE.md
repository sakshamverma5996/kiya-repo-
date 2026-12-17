# USER_GUIDE.md — Document Intelligence (Windows Desktop)

## Overview

**Document Intelligence** lets you organize private PDFs, Word documents, Excel workbooks, CSV spreadsheets, and text files on your Windows PC, automatically extract their pages and tables, inspect original sources, and analyze or cross-check them using your own **xAI Grok API key**.

All files and extracted indexes remain stored locally on your Windows computer in `%LOCALAPPDATA%\DocumentIntelligence`. Documents are only transmitted to xAI when you explicitly confirm an analysis request.

---

## Getting Started (Grok API Key Setup)

1. Open **Settings** from the left sidebar.
2. Obtain an API key from [xAI Console](https://console.x.ai/).
3. Paste the key into **Grok API Key** and click **Save Settings**.
   - Your key is stored securely in **Windows Credential Manager** (`DocumentIntelligence/xai_api_key`), never written to plaintext project files or displayed again (only the last 4 characters appear masked).
4. Click **Test Connection** to verify reachability and selected model availability (default: `grok-4.7`).
5. Review **Privacy & Transmission Controls**:
   - **Require explicit upload confirmation**: Displays a disclosure prompt before any document content or attachment is sent to xAI.
   - **Auto-delete remote xAI files**: Controls whether uploaded attachments are tracked and removable directly from Library / Settings.

---

## Using the 6 Workspace Screens

### 1. Dashboard
- Select an existing **Collection / Workspace** or click **+ New Workspace**.
- Drag and drop one or multiple files (`PDF`, `DOCX`, `XLSX`, `CSV`, `TXT`, `PNG`, `JPG`, `TIFF`) into the upload box.
- Optional checkboxes:
  - **Force OCR** on image-heavy/scanned PDF pages.
  - **Allow Duplicate** if re-uploading an identical file checksum.
- Track real-time extraction status under **Processing Activity** and click **Cancel** to safely stop a running or queued job without losing already-committed pages.

### 2. Document Library
- Search across filenames and extracted page text (`FTS5`), and filter by status (`INDEXED`, `PARTIAL_SUCCESS`, `FAILED`, `PENDING`) or file type.
- Open any document directly in **Viewer** or **Document Intelligence**.
- Click **Delete** to remove the document and all local pages/summaries from your PC, with an explicit toggle to also delete any remotely uploaded copies from xAI (`DELETE /v1/files/{id}`), or use **Purge xAI** to remove remote xAI copies while keeping the document locally.

### 3. Document Viewer
- Navigate pages (`1..N`) or spreadsheet sheets on the left panel.
- Switch the center view between high-DPI **Page Preview** and **Original File** content.
- Read normalized **Extracted Text**, structured **Tables**, and spreadsheet **Cell References** on the right panel.
- Use **Search in Document** to locate terms and jump directly to matching pages.

### 4. Document Intelligence (Single Document)
- Generate structured **Automatic Summaries** at `Brief`, `Standard`, or `Detailed` granularity covering Executive Summary, Sections, Key Findings, Dates, Figures, Entities, Action Items, and Conclusions (regenerate anytime).
- Ask conversational **Q&A** questions and follow-ups; conversations save locally so you can close and reopen the app later.
- Every citation badge shows verification status (`VERIFIED`, `PARTIALLY_SUPPORTED`, or `UNSUPPORTED`) checked locally against your stored pages. Click any verified citation to jump straight to that exact page in **Document Viewer**.

### 5. Multi-Document Workspace
- Select 2 or more processed documents via checkboxes.
- Generate **Combined Summaries**, run **Fact / Date / Numerical Comparisons**, review **Contradiction Detection** cards (showing both conflicting statements side-by-side with clickable citations), or ask **Cross-Document Questions**.

### 6. Settings
- Manage your masked Grok API key, model selection, total token/cached-token/cost telemetry, local AppData storage & SQLite DB paths, and xAI consent/cleanup defaults.
