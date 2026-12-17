import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const FRONTEND_DIR = path.resolve(__dirname, "..");
const REPO_ROOT = path.resolve(FRONTEND_DIR, "..");

function readUtf8(relPathFromRepo) {
  return fs.readFileSync(path.join(REPO_ROOT, relPathFromRepo), "utf8");
}

test("Electron dist/index.html built cleanly with relative ./ asset URLs", () => {
  const distIndexPath = path.join(FRONTEND_DIR, "dist", "index.html");
  assert.ok(fs.existsSync(distIndexPath), "frontend/dist/index.html must exist");

  const html = fs.readFileSync(distIndexPath, "utf8");
  assert.match(html, /<div id="root"><\/div>/, "dist/index.html should mount #root");

  const assetRefs = [...html.matchAll(/(?:src|href)="([^"]+)"/g)].map((m) => m[1]);
  assert.ok(assetRefs.length >= 2, "dist/index.html should reference JS and CSS bundles");

  for (const ref of assetRefs) {
    assert.ok(
      ref.startsWith("./"),
      `Asset URL ${JSON.stringify(ref)} must be relative (./...) for Electron file:// loading`
    );
    assert.ok(
      !ref.startsWith("/"),
      `Asset URL ${JSON.stringify(ref)} must not be root-absolute (/...)`
    );
    const resolvedAsset = path.join(FRONTEND_DIR, "dist", ref.slice(2));
    assert.ok(
      fs.existsSync(resolvedAsset),
      `Referenced built asset missing on disk: ${resolvedAsset}`
    );
  }
});

test("Electron main.cjs and preload.cjs syntax and security invariants", () => {
  const mainSource = readUtf8("frontend/electron/main.cjs");
  const preloadSource = readUtf8("frontend/electron/preload.cjs");

  // 1. Valid CommonJS syntax check via vm.Script
  assert.doesNotThrow(
    () => new vm.Script(mainSource, { filename: "main.cjs" }),
    "electron/main.cjs must have valid JavaScript syntax"
  );
  assert.doesNotThrow(
    () => new vm.Script(preloadSource, { filename: "preload.cjs" }),
    "electron/preload.cjs must have valid JavaScript syntax"
  );

  // 2. Renderer isolation & Electron hardening flags
  assert.match(mainSource, /contextIsolation:\s*true/);
  assert.match(mainSource, /nodeIntegration:\s*false/);
  assert.match(mainSource, /sandbox:\s*true/);
  assert.match(mainSource, /setWindowOpenHandler\s*\(/);
  assert.match(mainSource, /will-navigate/);

  // 3. Loopback-only binding & per-launch DESKTOP_IPC_TOKEN
  assert.match(mainSource, /server\.listen\(\s*0\s*,\s*["']127\.0\.0\.1["']/);
  assert.match(mainSource, /APP_HOST:\s*["']127\.0\.0\.1["']/);
  assert.match(mainSource, /["']--host["']\s*,\s*["']127\.0\.0\.1["']/);
  assert.match(mainSource, /http:\/\/127\.0\.0\.1:\$\{port\}\/api\/v1/);
  assert.match(mainSource, /crypto\.randomBytes\(32\)\.toString\(["']hex["']\)/);
  assert.match(mainSource, /DESKTOP_IPC_TOKEN:\s*ipcToken/);

  // 4. Preload bridge exposes safe desktopBridge without leaking ipcRenderer
  assert.match(preloadSource, /contextBridge\.exposeInMainWorld\(\s*["']desktopBridge["']/);
  assert.doesNotMatch(
    preloadSource,
    /exposeInMainWorld\([^)]*ipcRenderer\s*[:,}]/,
    "preload.cjs must never expose raw ipcRenderer to renderer"
  );
  assert.match(preloadSource, /ipcToken:\s*initialConfig\.ipcToken/);
});

test("Frontend apiClient covers all desktop API_CONTRACTS.md routes and IPC auth headers", () => {
  const contractsDoc = readUtf8("API_CONTRACTS.md");
  const clientSource = readUtf8("frontend/src/api/client.ts");

  // Sanity check that API_CONTRACTS.md contains Section 4 Desktop & Grok routes
  assert.match(contractsDoc, /POST \/api\/v1\/summaries\/generate/);
  assert.match(contractsDoc, /POST \/api\/v1\/questions\/ask/);
  assert.match(contractsDoc, /POST \/api\/v1\/workspaces\/\{workspace_id\}\/compare/);
  assert.match(contractsDoc, /DELETE \/api\/v1\/documents\/\{id\}/);
  assert.match(contractsDoc, /GET \/api\/v1\/settings/);

  const requiredClientCallPatterns = [
    { name: "GET /health", pattern: /requestJson<HealthResponse>\(["']\/health["']\)/ },
    { name: "GET /ready", pattern: /requestJson<ReadinessResponse>\(["']\/ready["']\)/ },
    { name: "GET /workspaces", pattern: /requestJson<WorkspaceListResponse>\(["']\/workspaces["']\)/ },
    { name: "POST /workspaces", pattern: /requestJson<WorkspaceResponse>\(["']\/workspaces["'][\s\S]*method:\s*["']POST["']/ },
    { name: "GET /workspaces/{id}/coverage", pattern: /\/workspaces\/\$\{workspaceId\}\/coverage/ },
    { name: "POST /documents/upload", pattern: /`\$\{apiBaseUrl\}\/documents\/upload`/ },
    { name: "GET /documents", pattern: /`\/documents\$\{buildQuery\(params\)\}`/ },
    { name: "GET /documents/{id}", pattern: /`\/documents\/\$\{documentId\}\$\{buildQuery\(params\)\}`/ },
    { name: "GET /documents/{id}/pages/{n}", pattern: /`\/documents\/\$\{documentId\}\/pages\/\$\{pageNumber\}`/ },
    { name: "GET /documents/{id}/search", pattern: /`\/documents\/\$\{documentId\}\/search\$\{buildQuery/ },
    { name: "DELETE /documents/{id}", pattern: /`\/documents\/\$\{documentId\}\$\{buildQuery\(\{\s*delete_remote_files:\s*deleteRemoteFiles\s*\}\)\}`[\s\S]*method:\s*["']DELETE["']/ },
    { name: "POST /documents/{id}/remote-files/cleanup", pattern: /`\/documents\/\$\{documentId\}\/remote-files\/cleanup`[\s\S]*method:\s*["']POST["']/ },
    { name: "GET /documents/{id}/content", pattern: /buildAssetUrl\(`\/api\/v1\/documents\/\$\{documentId\}\/content`\)/ },
    { name: "GET /documents/{id}/pages/{n}/image", pattern: /buildAssetUrl\(`\/api\/v1\/documents\/\$\{documentId\}\/pages\/\$\{pageNumber\}\/image`\)/ },
    { name: "GET /jobs", pattern: /`\/jobs\$\{buildQuery/ },
    { name: "GET /jobs/{id}", pattern: /`\/jobs\/\$\{jobId\}`/ },
    { name: "POST /jobs/{id}/cancel", pattern: /`\/jobs\/\$\{jobId\}\/cancel`[\s\S]*method:\s*["']POST["']/ },
    { name: "POST /summaries/generate", pattern: /requestJson<SummaryDetailResponse>\(["']\/summaries\/generate["'][\s\S]*method:\s*["']POST["']/ },
    { name: "GET /summaries", pattern: /`\/summaries\$\{buildQuery/ },
    { name: "GET /summaries/{id}", pattern: /`\/summaries\/\$\{summaryId\}`/ },
    { name: "POST /questions/ask", pattern: /requestJson<AskQuestionResponse>\(["']\/questions\/ask["'][\s\S]*method:\s*["']POST["']/ },
    { name: "GET /conversations", pattern: /`\/conversations\$\{buildQuery/ },
    { name: "GET /conversations/{id}", pattern: /`\/conversations\/\$\{conversationId\}`/ },
    { name: "POST /workspaces/{id}/compare", pattern: /`\/workspaces\/\$\{workspaceId\}\/compare`[\s\S]*method:\s*["']POST["']/ },
    { name: "GET /conflicts/{workspace_id}", pattern: /`\/conflicts\/\$\{workspaceId\}\$\{buildQuery/ },
    { name: "GET /settings", pattern: /requestJson<AppSettingsResponse>\(["']\/settings["']\)/ },
    { name: "PUT /settings", pattern: /requestJson<AppSettingsResponse>\(["']\/settings["'][\s\S]*method:\s*["']PUT["']/ },
    { name: "POST /settings/test-grok", pattern: /requestJson<TestGrokConnectionResponse>\(["']\/settings\/test-grok["'][\s\S]*method:\s*["']POST["']/ },
  ];

  for (const check of requiredClientCallPatterns) {
    assert.match(
      clientSource,
      check.pattern,
      `frontend/src/api/client.ts missing expected contract route: ${check.name}`
    );
  }

  // Verify IPC token propagation in both fetch JSON and XHR upload + asset query URLs
  assert.match(clientSource, /headers\.set\(["']X-Desktop-Token["'],\s*ipcToken\)/);
  assert.match(clientSource, /xhr\.setRequestHeader\(["']X-Desktop-Token["'],\s*ipcToken\)/);
  assert.match(clientSource, /token=\$\{encodeURIComponent\(ipcToken\)\}/);
});

test("Backend schema <-> Frontend TypeScript DTO field parity (catches payload mismatches)", () => {
  const settingsSchemaPy = readUtf8("backend/app/schemas/settings.py");
  const comparatorPy = readUtf8("backend/app/services/conflicts/grok_comparator.py");
  const summarizerPy = readUtf8("backend/app/services/summarization/grok_summarizer.py");
  const frontendTypes = readUtf8("frontend/src/types/api.ts");
  const settingsPage = readUtf8("frontend/src/pages/SettingsPage.tsx");

  // 1. UsageTotalsDTO in GET /api/v1/settings:
  // Backend UsageTotalsDTO uses total_input_tokens, total_output_tokens, total_estimated_cost_usd.
  assert.match(settingsSchemaPy, /total_input_tokens:\s*int/);
  assert.match(settingsSchemaPy, /total_output_tokens:\s*int/);
  assert.match(settingsSchemaPy, /total_estimated_cost_usd:\s*float/);

  assert.match(
    frontendTypes,
    /interface UsageTotalsDTO\s*\{[\s\S]*?total_input_tokens:/,
    "CONTRACT BUG: frontend UsageTotalsDTO expects prompt_tokens/completion_tokens/estimated_cost_usd, " +
      "while backend GET /api/v1/settings returns total_input_tokens/total_output_tokens/total_estimated_cost_usd"
  );
  assert.doesNotMatch(
    settingsPage,
    /usage_summary\.prompt_tokens\.toLocaleString/,
    "CONTRACT BUG: SettingsPage.tsx calls usage_summary.prompt_tokens.toLocaleString() which is undefined from backend"
  );

  // 2. CompareDocumentsResponse in POST /api/v1/workspaces/{id}/compare:
  assert.match(comparatorPy, /"common_themes":\s*\{[\s\S]*?"required":\s*\["theme",\s*"summary",\s*"citations"\]/);
  assert.match(comparatorPy, /"numerical_comparisons":\s*\{[\s\S]*?"required":\s*\["metric",\s*"variance_note",\s*"entries"\]/);
  assert.match(
    frontendTypes,
    /interface NumericalComparisonDTO\s*\{[\s\S]*?entries:/,
    "CONTRACT BUG: frontend NumericalComparisonDTO expects 'values', while backend returns 'entries'"
  );

  // 3. SummaryDetailResponse in POST /api/v1/summaries/generate:
  assert.match(summarizerPy, /"section_summaries":\s*\{[\s\S]*?"required":\s*\["title",\s*"summary"/);
  assert.match(
    frontendTypes,
    /interface SummarySectionDTO\s*\{[\s\S]*?summary:/,
    "CONTRACT BUG: frontend SummarySectionDTO expects 'content', while backend returns 'summary'"
  );
});
