import { useCallback, useEffect, useId, useState } from "react";
import type { FormEvent } from "react";
import {
  BrainCircuit,
  CloudOff,
  FileSearch,
  RefreshCw,
  Search,
  Trash2,
} from "lucide-react";
import { apiClient } from "../api/client";
import { ConfirmDeleteDialog } from "../components/ConfirmDeleteDialog";
import { StatusBadge } from "../components/StatusBadge";
import type {
  AllowedExtension,
  DocumentCoverageItemDTO,
  DocumentLibraryItem,
  IngestionStatus,
  WorkspaceResponse,
} from "../types/api";
import { formatBytes, formatDateTime, formatErrorMessage } from "../utils/format";

interface LibraryPageProps {
  activeWorkspace: WorkspaceResponse | null;
  onOpenViewer: (documentId: string) => void;
  onOpenIntelligence: (documentId: string) => void;
}

const STATUS_OPTIONS: Array<"" | IngestionStatus> = [
  "",
  "PENDING",
  "PROCESSING",
  "INDEXED",
  "PARTIAL_SUCCESS",
  "FAILED",
];

const EXT_OPTIONS: Array<"" | AllowedExtension> = [
  "",
  "pdf",
  "docx",
  "xlsx",
  "csv",
  "txt",
  "png",
  "jpg",
  "jpeg",
  "tiff",
];

export function LibraryPage({
  activeWorkspace,
  onOpenViewer,
  onOpenIntelligence,
}: LibraryPageProps) {
  const searchInputId = useId();
  const statusSelectId = useId();
  const extSelectId = useId();
  const tableCaptionId = useId();

  const [searchDraft, setSearchDraft] = useState("");
  const [appliedSearch, setAppliedSearch] = useState("");
  const [statusFilter, setStatusFilter] = useState<string>("");
  const [extFilter, setExtFilter] = useState<string>("");

  const [items, setItems] = useState<DocumentLibraryItem[]>([]);
  const [total, setTotal] = useState(0);
  const [coverageByDoc, setCoverageByDoc] = useState<Record<string, DocumentCoverageItemDTO>>({});

  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const [deleteTarget, setDeleteTarget] = useState<DocumentLibraryItem | null>(null);
  const [deleting, setDeleting] = useState(false);
  const [cleaningDocId, setCleaningDocId] = useState<string | null>(null);

  const workspaceId = activeWorkspace?.id;

  const loadLibrary = useCallback(async () => {
    if (!workspaceId) {
      setItems([]);
      setTotal(0);
      return;
    }
    setLoading(true);
    setError(null);
    try {
      const [docsRes, covRes] = await Promise.all([
        apiClient.listDocuments({
          workspace_id: workspaceId,
          search: appliedSearch || undefined,
          status: statusFilter || undefined,
          file_extension: extFilter || undefined,
          limit: 100,
          offset: 0,
        }),
        apiClient.getWorkspaceCoverage(workspaceId).catch(() => null),
      ]);
      setItems(docsRes.items);
      setTotal(docsRes.total);
      if (covRes) {
        const map: Record<string, DocumentCoverageItemDTO> = {};
        for (const d of covRes.documents) {
          map[d.document_id] = d;
        }
        setCoverageByDoc(map);
      }
    } catch (err) {
      setError(formatErrorMessage(err));
    } finally {
      setLoading(false);
    }
  }, [workspaceId, appliedSearch, statusFilter, extFilter]);

  useEffect(() => {
    void loadLibrary();
  }, [loadLibrary]);

  function handleSearchSubmit(e: FormEvent) {
    e.preventDefault();
    setAppliedSearch(searchDraft.trim());
  }

  async function handleConfirmDelete(deleteRemoteFiles: boolean) {
    if (!deleteTarget) return;
    setDeleting(true);
    setError(null);
    setNotice(null);
    try {
      const res = await apiClient.deleteDocument(deleteTarget.id, deleteRemoteFiles);
      const remoteCount = res.remote_files_deleted.length;
      const failedCount = res.remote_files_failed.length;
      setNotice(
        `Deleted "${deleteTarget.filename}" locally.` +
          (deleteRemoteFiles
            ? ` Remote xAI files deleted: ${remoteCount}${
                failedCount > 0 ? ` (${failedCount} failed)` : ""
              }.`
            : "")
      );
      setDeleteTarget(null);
      await loadLibrary();
    } catch (err) {
      setError(formatErrorMessage(err));
    } finally {
      setDeleting(false);
    }
  }

  async function handleCleanupRemote(doc: DocumentLibraryItem) {
    setCleaningDocId(doc.id);
    setError(null);
    setNotice(null);
    try {
      const res = await apiClient.cleanupRemoteFiles(doc.id);
      setNotice(
        `Remote xAI cleanup for "${doc.filename}": ${res.remote_files_deleted.length} deleted` +
          (res.remote_files_failed.length > 0
            ? `, ${res.remote_files_failed.length} failed.`
            : ".")
      );
    } catch (err) {
      setError(formatErrorMessage(err));
    } finally {
      setCleaningDocId(null);
    }
  }

  return (
    <div className="stack-md">
      <div className="page-header">
        <div>
          <h1>Document Library</h1>
          <p className="page-subtitle">
            Search, filter, inspect page errors or duplicates, and manage local or remote xAI files.
          </p>
        </div>
        <div className="header-actions">
          <button
            type="button"
            className="btn"
            onClick={() => void loadLibrary()}
            disabled={!workspaceId || loading}
          >
            <RefreshCw size={15} aria-hidden="true" />
            <span>Refresh</span>
          </button>
        </div>
      </div>

      {!activeWorkspace ? (
        <div className="empty-state">Select or create a workspace on the Dashboard first.</div>
      ) : (
        <>
          <section className="card">
            <search>
              <form
                onSubmit={handleSearchSubmit}
                style={{
                  display: "flex",
                  flexWrap: "wrap",
                  alignItems: "flex-end",
                  gap: "0.75rem",
                }}
              >
                <div className="field" style={{ flex: "1 1 260px" }}>
                  <label htmlFor={searchInputId}>Search filename or extracted text</label>
                  <input
                    id={searchInputId}
                    name="search"
                    type="search"
                    className="input"
                    value={searchDraft}
                    onChange={(e) => setSearchDraft(e.target.value)}
                    placeholder="e.g. balance sheet, contract, Q4..."
                  />
                </div>

                <div className="field" style={{ minWidth: "165px" }}>
                  <label htmlFor={statusSelectId}>Status</label>
                  <select
                    id={statusSelectId}
                    name="status"
                    className="select"
                    value={statusFilter}
                    onChange={(e) => setStatusFilter(e.target.value)}
                  >
                    {STATUS_OPTIONS.map((st) => (
                      <option key={st || "ALL"} value={st}>
                        {st ? st.replace(/_/g, " ") : "All Statuses"}
                      </option>
                    ))}
                  </select>
                </div>

                <div className="field" style={{ minWidth: "130px" }}>
                  <label htmlFor={extSelectId}>Format</label>
                  <select
                    id={extSelectId}
                    name="file_extension"
                    className="select"
                    value={extFilter}
                    onChange={(e) => setExtFilter(e.target.value)}
                  >
                    {EXT_OPTIONS.map((ext) => (
                      <option key={ext || "ALL"} value={ext}>
                        {ext ? ext.toUpperCase() : "All Formats"}
                      </option>
                    ))}
                  </select>
                </div>

                <button type="submit" className="btn btn-primary">
                  <Search size={15} aria-hidden="true" />
                  <span>Filter</span>
                </button>

                {appliedSearch || statusFilter || extFilter ? (
                  <button
                    type="button"
                    className="btn"
                    onClick={() => {
                      setSearchDraft("");
                      setAppliedSearch("");
                      setStatusFilter("");
                      setExtFilter("");
                    }}
                  >
                    Clear
                  </button>
                ) : null}
              </form>
            </search>
          </section>

          {error ? (
            <div role="alert" className="alert alert-danger">
              {error}
            </div>
          ) : null}

          {notice ? (
            <div role="status" className="alert alert-success">
              {notice}
            </div>
          ) : null}

          {loading ? (
            <div className="card">Loading documents...</div>
          ) : items.length === 0 ? (
            <div className="empty-state">
              No documents match the current filters in “{activeWorkspace.name}”.
            </div>
          ) : (
            <div
              tabIndex={0}
              role="region"
              aria-labelledby={tableCaptionId}
              className="table-wrapper"
            >
              <table className="data-table">
                <caption id={tableCaptionId}>
                  Showing {items.length} of {total} documents in {activeWorkspace.name}
                </caption>
                <thead>
                  <tr>
                    <th scope="col">Document</th>
                    <th scope="col">Format / Size</th>
                    <th scope="col">Pages / Coverage</th>
                    <th scope="col">Status &amp; Diagnostics</th>
                    <th scope="col">Added</th>
                    <th scope="col">Actions</th>
                  </tr>
                </thead>
                <tbody>
                  {items.map((doc) => {
                    const cov = coverageByDoc[doc.id];
                    const firstIssue = cov?.failed_or_skipped_items[0];
                    return (
                      <tr key={doc.id}>
                        <th scope="row" style={{ fontWeight: 600 }}>
                          <div>{doc.filename}</div>
                          {doc.is_duplicate ? (
                            <span className="badge badge-warning" style={{ marginTop: "0.25rem" }}>
                              Duplicate Checksum
                            </span>
                          ) : null}
                        </th>
                        <td>
                          <div>{doc.file_extension.toUpperCase()}</div>
                          <div className="field-hint">{formatBytes(doc.file_size_bytes)}</div>
                        </td>
                        <td>
                          <div>{doc.page_count} pages</div>
                          {cov ? (
                            <div className="field-hint">
                              {cov.coverage_percentage.toFixed(0)}% covered
                            </div>
                          ) : null}
                        </td>
                        <td>
                          <StatusBadge value={doc.ingestion_status} />
                          {doc.error_message ? (
                            <div
                              className="field-hint"
                              style={{ color: "#b91c1c", marginTop: "0.25rem" }}
                            >
                              {doc.error_message}
                            </div>
                          ) : firstIssue ? (
                            <div
                              className="field-hint"
                              style={{ color: "#b45309", marginTop: "0.25rem" }}
                            >
                              Page {firstIssue.page_number}: {firstIssue.error_reason || firstIssue.status}
                            </div>
                          ) : null}
                        </td>
                        <td className="field-hint">{formatDateTime(doc.created_at)}</td>
                        <td>
                          <div style={{ display: "flex", flexWrap: "wrap", gap: "0.35rem" }}>
                            <button
                              type="button"
                              className="btn btn-sm"
                              onClick={() => onOpenViewer(doc.id)}
                            >
                              <FileSearch size={13} aria-hidden="true" />
                              <span>Viewer</span>
                            </button>
                            <button
                              type="button"
                              className="btn btn-sm btn-primary"
                              onClick={() => onOpenIntelligence(doc.id)}
                            >
                              <BrainCircuit size={13} aria-hidden="true" />
                              <span>Intelligence</span>
                            </button>
                            <button
                              type="button"
                              className="btn btn-sm"
                              disabled={cleaningDocId === doc.id}
                              onClick={() => void handleCleanupRemote(doc)}
                            >
                              <CloudOff size={13} aria-hidden="true" />
                              <span>
                                {cleaningDocId === doc.id ? "Cleaning..." : "Purge xAI"}
                              </span>
                            </button>
                            <button
                              type="button"
                              className="btn btn-sm btn-danger"
                              onClick={() => setDeleteTarget(doc)}
                              aria-label={`Delete ${doc.filename}`}
                            >
                              <Trash2 size={13} aria-hidden="true" />
                            </button>
                          </div>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </>
      )}

      <ConfirmDeleteDialog
        document={deleteTarget}
        busy={deleting}
        onConfirm={handleConfirmDelete}
        onCancel={() => setDeleteTarget(null)}
      />
    </div>
  );
}
