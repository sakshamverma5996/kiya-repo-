import { useCallback, useEffect, useId, useRef, useState } from "react";
import type { ChangeEvent, DragEvent } from "react";
import {
  BrainCircuit,
  FileText,
  FolderPlus,
  RefreshCw,
  StopCircle,
  UploadCloud,
  X,
} from "lucide-react";
import { apiClient } from "../api/client";
import { CreateWorkspaceDialog } from "../components/CreateWorkspaceDialog";
import { StatusBadge } from "../components/StatusBadge";
import type {
  AppSettingsResponse,
  DocumentLibraryItem,
  ProcessingJobStatusResponse,
  WorkspaceCoverageResponse,
  WorkspaceResponse,
} from "../types/api";
import {
  formatBytes,
  formatCostUsd,
  formatDateTime,
  formatErrorMessage,
} from "../utils/format";

interface DashboardPageProps {
  workspaces: WorkspaceResponse[];
  activeWorkspace: WorkspaceResponse | null;
  onSelectWorkspace: (workspaceId: string) => void;
  onWorkspacesChanged: (selectId?: string) => Promise<void>;
  onOpenViewer: (documentId: string) => void;
  onOpenIntelligence: (documentId: string) => void;
}

const ACCEPTED_EXTENSIONS = ".pdf,.docx,.xlsx,.csv,.txt,.png,.jpg,.jpeg,.tiff";

export function DashboardPage({
  workspaces,
  activeWorkspace,
  onSelectWorkspace,
  onWorkspacesChanged,
  onOpenViewer,
  onOpenIntelligence,
}: DashboardPageProps) {
  const wsSelectId = useId();
  const fileInputId = useId();
  const forceOcrId = useId();
  const allowDupId = useId();
  const fileInputRef = useRef<HTMLInputElement>(null);

  const [coverage, setCoverage] = useState<WorkspaceCoverageResponse | null>(null);
  const [recentDocs, setRecentDocs] = useState<DocumentLibraryItem[]>([]);
  const [jobs, setJobs] = useState<ProcessingJobStatusResponse[]>([]);
  const [settings, setSettings] = useState<AppSettingsResponse | null>(null);

  const [loadingData, setLoadingData] = useState(false);
  const [dataError, setDataError] = useState<string | null>(null);

  const [pendingFiles, setPendingFiles] = useState<File[]>([]);
  const [dragActive, setDragActive] = useState(false);
  const [forceOcr, setForceOcr] = useState(false);
  const [allowDuplicate, setAllowDuplicate] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [uploadProgress, setUploadProgress] = useState<number>(0);
  const [uploadError, setUploadError] = useState<string | null>(null);
  const [uploadNotice, setUploadNotice] = useState<string | null>(null);

  const [cancellingJobId, setCancellingJobId] = useState<string | null>(null);

  const [wsDialogOpen, setWsDialogOpen] = useState(false);
  const [creatingWs, setCreatingWs] = useState(false);
  const [wsError, setWsError] = useState<string | null>(null);

  const workspaceId = activeWorkspace?.id;

  const refreshDashboard = useCallback(async () => {
    if (!workspaceId) {
      setCoverage(null);
      setRecentDocs([]);
      setJobs([]);
      return;
    }

    setLoadingData(true);
    setDataError(null);
    try {
      const [covRes, docsRes, jobsRes, settingsRes] = await Promise.all([
        apiClient.getWorkspaceCoverage(workspaceId),
        apiClient.listDocuments({ workspace_id: workspaceId, limit: 8, offset: 0 }),
        apiClient.listJobs(workspaceId, 12),
        apiClient.getSettings().catch(() => null),
      ]);
      setCoverage(covRes);
      setRecentDocs(docsRes.items);
      setJobs(jobsRes.jobs);
      if (settingsRes) setSettings(settingsRes);
    } catch (err) {
      setDataError(formatErrorMessage(err));
    } finally {
      setLoadingData(false);
    }
  }, [workspaceId]);

  useEffect(() => {
    void refreshDashboard();
  }, [refreshDashboard]);

  // Poll live jobs while any job is active
  useEffect(() => {
    if (!workspaceId) return;
    const hasActive = jobs.some((j) => j.status === "QUEUED" || j.status === "RUNNING");
    if (!hasActive) return;

    const timer = window.setInterval(async () => {
      try {
        const [jobsRes, covRes, docsRes] = await Promise.all([
          apiClient.listJobs(workspaceId, 12),
          apiClient.getWorkspaceCoverage(workspaceId),
          apiClient.listDocuments({ workspace_id: workspaceId, limit: 8, offset: 0 }),
        ]);
        setJobs(jobsRes.jobs);
        setCoverage(covRes);
        setRecentDocs(docsRes.items);
      } catch {
        // Keep silent during background polling; explicit refresh surfaces errors
      }
    }, 2000);

    return () => window.clearInterval(timer);
  }, [workspaceId, jobs]);

  function addFiles(fileList: FileList | null) {
    if (!fileList || fileList.length === 0) return;
    const incoming = Array.from(fileList);
    setPendingFiles((prev) => {
      const seen = new Set(prev.map((f) => `${f.name}:${f.size}:${f.lastModified}`));
      const next = [...prev];
      for (const f of incoming) {
        const key = `${f.name}:${f.size}:${f.lastModified}`;
        if (!seen.has(key)) {
          seen.add(key);
          next.push(f);
        }
      }
      return next;
    });
    setUploadError(null);
    setUploadNotice(null);
  }

  function handleDrop(e: DragEvent<HTMLDivElement>) {
    e.preventDefault();
    setDragActive(false);
    addFiles(e.dataTransfer.files);
  }

  function handleFileInput(e: ChangeEvent<HTMLInputElement>) {
    addFiles(e.target.files);
    e.target.value = "";
  }

  async function handleUpload() {
    if (!workspaceId || pendingFiles.length === 0) return;
    setUploading(true);
    setUploadProgress(0);
    setUploadError(null);
    setUploadNotice(null);
    try {
      const res = await apiClient.uploadDocuments(
        workspaceId,
        pendingFiles,
        { forceOcr, allowDuplicate },
        (pct) => setUploadProgress(pct)
      );
      setPendingFiles([]);
      setUploadNotice(
        `Queued ${res.documents.length} document${
          res.documents.length === 1 ? "" : "s"
        } for local extraction and indexing.`
      );
      await refreshDashboard();
    } catch (err) {
      setUploadError(formatErrorMessage(err));
    } finally {
      setUploading(false);
    }
  }

  async function handleCancelJob(jobId: string) {
    setCancellingJobId(jobId);
    try {
      await apiClient.cancelJob(jobId);
      await refreshDashboard();
    } catch (err) {
      setDataError(formatErrorMessage(err));
    } finally {
      setCancellingJobId(null);
    }
  }

  async function handleCreateWorkspace(
    name: string,
    description: string,
    ocrMode: "auto" | "always" | "never"
  ) {
    setCreatingWs(true);
    setWsError(null);
    try {
      const created = await apiClient.createWorkspace({
        name,
        description: description || null,
        config: { ocr_mode: ocrMode },
      });
      setWsDialogOpen(false);
      await onWorkspacesChanged(created.id);
    } catch (err) {
      setWsError(formatErrorMessage(err));
    } finally {
      setCreatingWs(false);
    }
  }

  const activeJobsCount = jobs.filter(
    (j) => j.status === "QUEUED" || j.status === "RUNNING"
  ).length;

  return (
    <div className="stack-md">
      <div className="page-header">
        <div>
          <h1>Workspace Dashboard</h1>
          <p className="page-subtitle">
            Upload local documents, monitor extraction jobs, and inspect Grok API usage.
          </p>
        </div>

        <div className="header-actions">
          <div style={{ display: "flex", alignItems: "center", gap: "0.5rem" }}>
            <label htmlFor={wsSelectId} style={{ fontSize: "0.85rem", fontWeight: 600 }}>
              Workspace:
            </label>
            <select
              id={wsSelectId}
              className="select"
              value={workspaceId ?? ""}
              onChange={(e) => onSelectWorkspace(e.target.value)}
              disabled={workspaces.length === 0}
              style={{ minWidth: "220px" }}
            >
              {workspaces.length === 0 ? (
                <option value="">No workspaces yet</option>
              ) : (
                workspaces.map((ws) => (
                  <option key={ws.id} value={ws.id}>
                    {ws.name}
                  </option>
                ))
              )}
            </select>
          </div>

          <button
            type="button"
            className="btn btn-primary"
            onClick={() => {
              setWsError(null);
              setWsDialogOpen(true);
            }}
          >
            <FolderPlus size={16} aria-hidden="true" />
            <span>New Workspace</span>
          </button>

          <button
            type="button"
            className="btn"
            onClick={() => void refreshDashboard()}
            disabled={!workspaceId || loadingData}
          >
            <RefreshCw size={15} aria-hidden="true" />
            <span>Refresh</span>
          </button>
        </div>
      </div>

      {dataError ? (
        <div role="alert" className="alert alert-danger">
          {dataError}
        </div>
      ) : null}

      {!activeWorkspace ? (
        <div className="empty-state">
          <p style={{ margin: "0 0 0.75rem", fontWeight: 600 }}>
            Create your first workspace to begin ingesting documents.
          </p>
          <button
            type="button"
            className="btn btn-primary"
            onClick={() => setWsDialogOpen(true)}
          >
            Create Workspace
          </button>
        </div>
      ) : (
        <>
          {/* KPI Strip */}
          <div className="kpi-grid">
            <div className="kpi-card">
              <div className="kpi-label">Documents</div>
              <div className="kpi-value">{coverage?.total_documents ?? 0}</div>
              <div className="kpi-meta">{coverage?.total_pages ?? 0} total pages/sheets</div>
            </div>

            <div className="kpi-card">
              <div className="kpi-label">Page Coverage</div>
              <div className="kpi-value">
                {coverage ? `${coverage.coverage_percentage.toFixed(1)}%` : "0.0%"}
              </div>
              <div className="kpi-meta">
                {coverage
                  ? `${coverage.indexed_pages} indexed · ${coverage.ocr_applied_pages} OCR · ${coverage.failed_pages} failed`
                  : "No coverage data"}
              </div>
            </div>

            <div className="kpi-card">
              <div className="kpi-label">Processing Queue</div>
              <div className="kpi-value">{activeJobsCount}</div>
              <div className="kpi-meta">
                {activeJobsCount > 0 ? "Polling live progress every 2s" : "All jobs idle"}
              </div>
            </div>

            <div className="kpi-card">
              <div className="kpi-label">Grok API Usage</div>
              <div className="kpi-value">
                {settings ? formatCostUsd(settings.usage_summary.total_estimated_cost_usd ?? 0) : "$0.0000"}
              </div>
              <div className="kpi-meta">
                {settings
                  ? `${(settings.usage_summary.total_tokens ?? 0).toLocaleString()} tokens · ${settings.usage_summary.total_requests} requests`
                  : "Usage telemetry unavailable"}
              </div>
            </div>
          </div>

          {/* Drag & Drop Upload */}
          <section className="card">
            <div className="card-header">
              <h2 className="card-title">
                <UploadCloud size={18} aria-hidden="true" />
                <span>Upload Documents to “{activeWorkspace.name}”</span>
              </h2>
              <span className="badge badge-neutral">
                PDF, DOCX, XLSX, CSV, TXT, PNG, JPG, TIFF
              </span>
            </div>

            <div
              className={`dropzone${dragActive ? " active" : ""}`}
              onDragOver={(e) => {
                e.preventDefault();
                setDragActive(true);
              }}
              onDragLeave={() => setDragActive(false)}
              onDrop={handleDrop}
            >
              <p style={{ margin: "0 0 0.65rem", fontWeight: 500 }}>
                Drag and drop documents here, or select files from your PC
              </p>
              <input
                ref={fileInputRef}
                id={fileInputId}
                type="file"
                multiple
                accept={ACCEPTED_EXTENSIONS}
                className="visually-hidden"
                onChange={handleFileInput}
              />
              <button
                type="button"
                className="btn"
                onClick={() => fileInputRef.current?.click()}
                disabled={uploading}
              >
                Browse Files
              </button>
            </div>

            <div
              style={{
                display: "flex",
                flexWrap: "wrap",
                alignItems: "center",
                justifyContent: "space-between",
                gap: "0.85rem",
                marginTop: "0.85rem",
              }}
            >
              <div style={{ display: "flex", flexWrap: "wrap", gap: "1rem" }}>
                <label className="checkbox-row" htmlFor={forceOcrId}>
                  <input
                    id={forceOcrId}
                    type="checkbox"
                    checked={forceOcr}
                    onChange={(e) => setForceOcr(e.target.checked)}
                    disabled={uploading}
                  />
                  <span>Force OCR on all pages</span>
                </label>

                <label className="checkbox-row" htmlFor={allowDupId}>
                  <input
                    id={allowDupId}
                    type="checkbox"
                    checked={allowDuplicate}
                    onChange={(e) => setAllowDuplicate(e.target.checked)}
                    disabled={uploading}
                  />
                  <span>Allow duplicate checksums</span>
                </label>
              </div>

              <button
                type="button"
                className="btn btn-primary"
                disabled={pendingFiles.length === 0 || uploading}
                onClick={() => void handleUpload()}
              >
                {uploading
                  ? `Uploading (${uploadProgress}%)...`
                  : `Upload & Ingest (${pendingFiles.length})`}
              </button>
            </div>

            {uploading ? (
              <div style={{ marginTop: "0.75rem" }}>
                <div className="progress-bar-track">
                  <div className="progress-bar-fill" style={{ width: `${uploadProgress}%` }} />
                </div>
              </div>
            ) : null}

            {pendingFiles.length > 0 ? (
              <ul
                style={{
                  listStyle: "none",
                  padding: 0,
                  margin: "0.85rem 0 0",
                  display: "flex",
                  flexWrap: "wrap",
                  gap: "0.45rem",
                }}
              >
                {pendingFiles.map((file, idx) => (
                  <li
                    key={`${file.name}-${file.size}-${idx}`}
                    className="badge badge-neutral"
                    style={{ padding: "0.25rem 0.5rem" }}
                  >
                    <span>
                      {file.name} ({formatBytes(file.size)})
                    </span>
                    <button
                      type="button"
                      className="btn-ghost"
                      style={{
                        border: "none",
                        background: "transparent",
                        cursor: "pointer",
                        padding: "0 2px",
                        display: "inline-flex",
                      }}
                      aria-label={`Remove ${file.name} from queue`}
                      onClick={() =>
                        setPendingFiles((prev) => prev.filter((_, i) => i !== idx))
                      }
                      disabled={uploading}
                    >
                      <X size={13} aria-hidden="true" />
                    </button>
                  </li>
                ))}
              </ul>
            ) : null}

            {uploadError ? (
              <div role="alert" className="alert alert-danger" style={{ marginTop: "0.85rem" }}>
                {uploadError}
              </div>
            ) : null}
            {uploadNotice ? (
              <div role="status" className="alert alert-success" style={{ marginTop: "0.85rem" }}>
                {uploadNotice}
              </div>
            ) : null}
          </section>

          <div className="grid-2">
            {/* Recent Processing Jobs */}
            <section className="card">
              <div className="card-header">
                <h2 className="card-title">Recent Processing Jobs</h2>
                <span className="field-hint">{jobs.length} shown</span>
              </div>

              {jobs.length === 0 ? (
                <div className="empty-state">No ingestion or analysis jobs yet.</div>
              ) : (
                <div
                  tabIndex={0}
                  role="region"
                  aria-label="Recent processing jobs"
                  className="table-wrapper"
                >
                  <table className="data-table">
                    <thead>
                      <tr>
                        <th scope="col">Type / Stage</th>
                        <th scope="col">Status</th>
                        <th scope="col">Progress</th>
                        <th scope="col">Action</th>
                      </tr>
                    </thead>
                    <tbody>
                      {jobs.map((job) => {
                        const isActive = job.status === "QUEUED" || job.status === "RUNNING";
                        return (
                          <tr key={job.id}>
                            <td>
                              <div style={{ fontWeight: 600 }}>{job.job_type}</div>
                              <div className="field-hint">
                                Stage: {job.current_stage} · {formatDateTime(job.created_at)}
                              </div>
                            </td>
                            <td>
                              <StatusBadge value={job.status} />
                            </td>
                            <td style={{ minWidth: "120px" }}>
                              <div style={{ fontSize: "0.8rem", marginBottom: "0.25rem" }}>
                                {job.progress_percent.toFixed(0)}% ({job.processed_units}/
                                {job.total_units})
                              </div>
                              <div className="progress-bar-track">
                                <div
                                  className="progress-bar-fill"
                                  style={{ width: `${job.progress_percent}%` }}
                                />
                              </div>
                            </td>
                            <td>
                              {isActive ? (
                                <button
                                  type="button"
                                  className="btn btn-sm"
                                  disabled={cancellingJobId === job.id}
                                  onClick={() => void handleCancelJob(job.id)}
                                >
                                  <StopCircle size={13} aria-hidden="true" />
                                  <span>
                                    {cancellingJobId === job.id ? "Cancelling..." : "Cancel"}
                                  </span>
                                </button>
                              ) : (
                                <span className="field-hint">—</span>
                              )}
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              )}
            </section>

            {/* Recent Documents */}
            <section className="card">
              <div className="card-header">
                <h2 className="card-title">Recent Documents</h2>
                <span className="field-hint">{recentDocs.length} shown</span>
              </div>

              {recentDocs.length === 0 ? (
                <div className="empty-state">No documents uploaded to this workspace yet.</div>
              ) : (
                <div className="stack-sm">
                  {recentDocs.map((doc) => (
                    <div
                      key={doc.id}
                      style={{
                        display: "flex",
                        alignItems: "center",
                        justifyContent: "space-between",
                        gap: "0.75rem",
                        padding: "0.65rem 0.75rem",
                        border: "1px solid var(--border-subtle)",
                        borderRadius: "var(--radius-sm)",
                      }}
                    >
                      <div style={{ minWidth: 0 }}>
                        <div
                          style={{
                            fontWeight: 600,
                            fontSize: "0.9rem",
                            overflow: "hidden",
                            textOverflow: "ellipsis",
                            whiteSpace: "nowrap",
                          }}
                        >
                          {doc.filename}
                        </div>
                        <div className="field-hint">
                          {doc.file_extension.toUpperCase()} · {formatBytes(doc.file_size_bytes)} ·{" "}
                          {doc.page_count} pages
                        </div>
                      </div>
                      <div style={{ display: "flex", alignItems: "center", gap: "0.45rem" }}>
                        <StatusBadge value={doc.ingestion_status} />
                        <button
                          type="button"
                          className="btn btn-sm"
                          onClick={() => onOpenViewer(doc.id)}
                          aria-label={`Open ${doc.filename} in Document Viewer`}
                        >
                          <FileText size={13} aria-hidden="true" />
                          <span>View</span>
                        </button>
                        <button
                          type="button"
                          className="btn btn-sm btn-primary"
                          onClick={() => onOpenIntelligence(doc.id)}
                          aria-label={`Analyze ${doc.filename} in Document Intelligence`}
                        >
                          <BrainCircuit size={13} aria-hidden="true" />
                          <span>Analyze</span>
                        </button>
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </section>
          </div>
        </>
      )}

      <CreateWorkspaceDialog
        open={wsDialogOpen}
        busy={creatingWs}
        error={wsError}
        onSubmit={handleCreateWorkspace}
        onCancel={() => setWsDialogOpen(false)}
      />
    </div>
  );
}
