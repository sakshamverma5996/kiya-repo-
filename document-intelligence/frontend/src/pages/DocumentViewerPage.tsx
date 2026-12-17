import { Fragment, useCallback, useEffect, useId, useMemo, useState } from "react";
import type { FormEvent, ReactNode } from "react";
import {
  BrainCircuit,
  ChevronLeft,
  ChevronRight,
  ExternalLink,
  Search,
  ZoomIn,
  ZoomOut,
} from "lucide-react";
import { apiClient, buildAssetUrl } from "../api/client";
import { StatusBadge } from "../components/StatusBadge";
import type {
  DocumentDetailResponse,
  DocumentLibraryItem,
  DocumentPageDetailResponse,
  DocumentSearchMatchDTO,
  PageElementDTO,
  ViewerNavigationTarget,
  WorkspaceResponse,
} from "../types/api";
import { formatErrorMessage } from "../utils/format";

interface DocumentViewerPageProps {
  activeWorkspace: WorkspaceResponse | null;
  navigationTarget: ViewerNavigationTarget | null;
  onOpenIntelligence: (documentId: string) => void;
}

function renderHighlightedText(text: string, query: string): ReactNode {
  const needle = query.trim();
  if (!needle || needle.length < 2) return text;
  const escaped = needle.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const regex = new RegExp(`(${escaped})`, "gi");
  const parts = text.split(regex);
  if (parts.length <= 1) return text;

  return parts.map((part, idx) =>
    idx % 2 === 1 ? (
      <mark key={idx} className="highlight-mark">
        {part}
      </mark>
    ) : (
      <Fragment key={idx}>{part}</Fragment>
    )
  );
}

function extractElementText(el: PageElementDTO): string {
  return el.text_content ?? el.content ?? "";
}

export function DocumentViewerPage({
  activeWorkspace,
  navigationTarget,
  onOpenIntelligence,
}: DocumentViewerPageProps) {
  const docSelectId = useId();
  const searchId = useId();

  const [docs, setDocs] = useState<DocumentLibraryItem[]>([]);
  const [selectedDocId, setSelectedDocId] = useState<string>(
    navigationTarget?.documentId ?? ""
  );
  const [docDetail, setDocDetail] = useState<DocumentDetailResponse | null>(null);
  const [currentPage, setCurrentPage] = useState<number>(
    navigationTarget?.pageNumber ?? 1
  );
  const [pageDetail, setPageDetail] = useState<DocumentPageDetailResponse | null>(null);
  const [highlightText, setHighlightText] = useState<string>(
    navigationTarget?.highlightText ?? ""
  );

  const [centerTab, setCenterTab] = useState<"rendered" | "original">("rendered");
  const [rightTab, setRightTab] = useState<"text" | "tables">("text");
  const [zoomPercent, setZoomPercent] = useState(100);
  const [imageFailed, setImageFailed] = useState(false);

  const [searchQuery, setSearchQuery] = useState("");
  const [searchMatches, setSearchMatches] = useState<DocumentSearchMatchDTO[] | null>(null);
  const [searching, setSearching] = useState(false);

  const [loadingDoc, setLoadingDoc] = useState(false);
  const [loadingPage, setLoadingPage] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // Sync incoming citation / navigation target
  useEffect(() => {
    if (!navigationTarget?.documentId) return;
    setSelectedDocId(navigationTarget.documentId);
    setCurrentPage(navigationTarget.pageNumber ?? 1);
    setHighlightText(navigationTarget.highlightText ?? "");
    setCenterTab("rendered");
  }, [navigationTarget]);

  // Load workspace documents for quick switching
  useEffect(() => {
    if (!activeWorkspace?.id) {
      setDocs([]);
      return;
    }
    apiClient
      .listDocuments({ workspace_id: activeWorkspace.id, limit: 100, offset: 0 })
      .then((res) => {
        setDocs(res.items);
        setSelectedDocId((prev) => {
          if (prev) return prev;
          return res.items[0]?.id ?? "";
        });
      })
      .catch(() => {
        // Handled when loading detail
      });
  }, [activeWorkspace?.id]);

  // Load document metadata & page list
  const loadDocument = useCallback(async (docId: string) => {
    if (!docId) {
      setDocDetail(null);
      setPageDetail(null);
      return;
    }
    setLoadingDoc(true);
    setError(null);
    setSearchMatches(null);
    try {
      const detail = await apiClient.getDocumentDetail(docId, {
        include_pages: true,
        page_offset: 0,
        page_limit: 200,
      });
      setDocDetail(detail);
      setCurrentPage((prev) => {
        if (detail.pages.length === 0) return 1;
        const maxPage = detail.pages[detail.pages.length - 1]?.page_number ?? 1;
        return prev >= 1 && prev <= maxPage ? prev : detail.pages[0]?.page_number ?? 1;
      });
    } catch (err) {
      setError(formatErrorMessage(err));
      setDocDetail(null);
    } finally {
      setLoadingDoc(false);
    }
  }, []);

  useEffect(() => {
    void loadDocument(selectedDocId);
  }, [selectedDocId, loadDocument]);

  // Load current page text & elements
  useEffect(() => {
    if (!selectedDocId || !docDetail || docDetail.pages.length === 0) {
      setPageDetail(null);
      return;
    }
    let cancelled = false;
    setLoadingPage(true);
    setImageFailed(false);

    apiClient
      .getDocumentPage(selectedDocId, currentPage)
      .then((res) => {
        if (!cancelled) setPageDetail(res);
      })
      .catch((err) => {
        if (!cancelled) {
          setError(formatErrorMessage(err));
          setPageDetail(null);
        }
      })
      .finally(() => {
        if (!cancelled) setLoadingPage(false);
      });

    return () => {
      cancelled = true;
    };
  }, [selectedDocId, docDetail, currentPage]);

  async function handleInDocSearch(e: FormEvent) {
    e.preventDefault();
    const q = searchQuery.trim();
    if (!selectedDocId || !q) return;
    setSearching(true);
    setError(null);
    try {
      const res = await apiClient.searchDocument(selectedDocId, q);
      setSearchMatches(res.matches);
      setHighlightText(q);
      if (res.matches.length > 0 && res.matches[0]) {
        setCurrentPage(res.matches[0].page_number);
      }
    } catch (err) {
      setError(formatErrorMessage(err));
    } finally {
      setSearching(false);
    }
  }

  const pageSummary = useMemo(
    () => docDetail?.pages.find((p) => p.page_number === currentPage) ?? null,
    [docDetail, currentPage]
  );

  const renderedImageSrc = useMemo(() => {
    if (!selectedDocId) return "";
    if (pageDetail?.rendered_image_url) {
      return buildAssetUrl(pageDetail.rendered_image_url);
    }
    if (pageSummary?.rendered_image_url) {
      return buildAssetUrl(pageSummary.rendered_image_url);
    }
    return "";
  }, [selectedDocId, pageDetail, pageSummary]);

  const originalContentUrl = selectedDocId
    ? apiClient.getDocumentContentUrl(selectedDocId)
    : "";

  const tableOrCellElements = useMemo(() => {
    if (!pageDetail?.elements) return [];
    return pageDetail.elements.filter(
      (el) =>
        el.element_type === "table" ||
        el.element_type === "table_cell" ||
        el.element_type === "spreadsheet_row" ||
        Boolean(el.spreadsheet_ref) ||
        Boolean(el.table_data)
    );
  }, [pageDetail]);

  const maxPageNum =
    docDetail && docDetail.pages.length > 0
      ? docDetail.pages[docDetail.pages.length - 1]?.page_number ?? docDetail.page_count
      : 1;

  return (
    <div className="stack-md">
      <div className="page-header">
        <div>
          <h1>Document Viewer</h1>
          <p className="page-subtitle">
            Inspect original rendered pages, extracted text, spreadsheet cells, and citation highlights.
          </p>
        </div>

        <div className="header-actions">
          <div style={{ display: "flex", alignItems: "center", gap: "0.45rem" }}>
            <label htmlFor={docSelectId} style={{ fontSize: "0.85rem", fontWeight: 600 }}>
              Document:
            </label>
            <select
              id={docSelectId}
              className="select"
              value={selectedDocId}
              onChange={(e) => {
                setSelectedDocId(e.target.value);
                setCurrentPage(1);
                setHighlightText("");
              }}
              disabled={docs.length === 0}
              style={{ minWidth: "240px" }}
            >
              {docs.length === 0 ? (
                <option value="">No documents available</option>
              ) : (
                docs.map((d) => (
                  <option key={d.id} value={d.id}>
                    {d.filename}
                  </option>
                ))
              )}
            </select>
          </div>

          {selectedDocId ? (
            <>
              <button
                type="button"
                className="btn"
                onClick={() => {
                  if (window.desktopBridge?.openExternalUrl) {
                    void window.desktopBridge.openExternalUrl(originalContentUrl);
                  } else {
                    window.open(originalContentUrl, "_blank", "noopener,noreferrer");
                  }
                }}
              >
                <ExternalLink size={14} aria-hidden="true" />
                <span>Open Original</span>
              </button>
              <button
                type="button"
                className="btn btn-primary"
                onClick={() => onOpenIntelligence(selectedDocId)}
              >
                <BrainCircuit size={14} aria-hidden="true" />
                <span>Ask / Summarize</span>
              </button>
            </>
          ) : null}
        </div>
      </div>

      {/* In-Document Search Bar */}
      {selectedDocId ? (
        <section className="card" style={{ padding: "0.75rem 1rem" }}>
          <search>
            <form
              onSubmit={handleInDocSearch}
              style={{
                display: "flex",
                flexWrap: "wrap",
                alignItems: "center",
                gap: "0.65rem",
              }}
            >
              <label htmlFor={searchId} style={{ fontSize: "0.85rem", fontWeight: 600 }}>
                In-document search:
              </label>
              <input
                id={searchId}
                type="search"
                className="input"
                style={{ flex: "1 1 240px" }}
                value={searchQuery}
                onChange={(e) => setSearchQuery(e.target.value)}
                placeholder="Search terms inside this document..."
              />
              <button type="submit" className="btn btn-primary" disabled={searching}>
                <Search size={14} aria-hidden="true" />
                <span>{searching ? "Searching..." : "Find"}</span>
              </button>
              {highlightText ? (
                <button
                  type="button"
                  className="btn btn-sm"
                  onClick={() => {
                    setHighlightText("");
                    setSearchMatches(null);
                    setSearchQuery("");
                  }}
                >
                  Clear Highlight
                </button>
              ) : null}
              {docDetail ? <StatusBadge value={docDetail.ingestion_status} /> : null}
            </form>
          </search>

          {searchMatches !== null ? (
            <div style={{ marginTop: "0.65rem", fontSize: "0.83rem" }}>
              {searchMatches.length === 0 ? (
                <span className="field-hint">No matches found for “{searchQuery}”.</span>
              ) : (
                <div style={{ display: "flex", flexWrap: "wrap", gap: "0.4rem" }}>
                  <span style={{ fontWeight: 600 }}>
                    {searchMatches.length} match{searchMatches.length === 1 ? "" : "es"}:
                  </span>
                  {searchMatches.slice(0, 12).map((m, idx) => (
                    <button
                      key={`${m.page_number}-${idx}`}
                      type="button"
                      className="citation-chip"
                      onClick={() => setCurrentPage(m.page_number)}
                    >
                      <span>
                        p. {m.page_number}
                        {m.sheet_name ? ` (${m.sheet_name})` : ""}: {m.snippet.slice(0, 48)}
                        {m.snippet.length > 48 ? "…" : ""}
                      </span>
                    </button>
                  ))}
                </div>
              )}
            </div>
          ) : null}
        </section>
      ) : null}

      {error ? (
        <div role="alert" className="alert alert-danger">
          {error}
        </div>
      ) : null}

      {!selectedDocId ? (
        <div className="empty-state">
          Upload and select a document to view pages, extracted text, and tables.
        </div>
      ) : loadingDoc ? (
        <div className="card">Loading document structure...</div>
      ) : !docDetail ? null : (
        <div className="viewer-layout">
          {/* Left Pane: Page / Sheet Navigator */}
          <aside className="viewer-pane" aria-label="Page navigator">
            <div className="viewer-pane-header">
              <span>Pages / Sheets ({docDetail.pages.length})</span>
            </div>
            <div className="viewer-pane-body">
              {docDetail.pages.length === 0 ? (
                <div className="field-hint">
                  No extracted pages yet (status: {docDetail.ingestion_status}).
                </div>
              ) : (
                docDetail.pages.map((p) => (
                  <button
                    key={p.page_id}
                    type="button"
                    className={`page-nav-item${p.page_number === currentPage ? " active" : ""}`}
                    onClick={() => setCurrentPage(p.page_number)}
                  >
                    <div style={{ fontWeight: 600 }}>
                      Page {p.page_number}
                      {p.sheet_name ? ` · ${p.sheet_name}` : ""}
                    </div>
                    <div className="field-hint">
                      {p.extraction_method} · {p.element_count} elements
                      {p.ocr_confidence !== null
                        ? ` · OCR ${(p.ocr_confidence * 100).toFixed(0)}%`
                        : ""}
                    </div>
                  </button>
                ))
              )}
            </div>
          </aside>

          {/* Center Pane: Original Document Preview */}
          <section className="viewer-pane" aria-label="Document preview">
            <div className="viewer-pane-header">
              <div style={{ display: "flex", gap: "0.35rem" }} role="tablist" aria-label="Preview mode">
                <button
                  type="button"
                  role="tab"
                  aria-selected={centerTab === "rendered"}
                  className="tab-btn"
                  style={{ padding: "0.25rem 0.6rem", minBlockSize: "28px" }}
                  onClick={() => setCenterTab("rendered")}
                >
                  Page Preview
                </button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={centerTab === "original"}
                  className="tab-btn"
                  style={{ padding: "0.25rem 0.6rem", minBlockSize: "28px" }}
                  onClick={() => setCenterTab("original")}
                >
                  Original File
                </button>
              </div>

              <div style={{ display: "flex", alignItems: "center", gap: "0.35rem" }}>
                <button
                  type="button"
                  className="btn btn-sm"
                  aria-label="Previous page"
                  disabled={currentPage <= 1}
                  onClick={() => setCurrentPage((p) => Math.max(1, p - 1))}
                >
                  <ChevronLeft size={14} aria-hidden="true" />
                </button>
                <span className="field-hint">
                  {currentPage} / {maxPageNum}
                </span>
                <button
                  type="button"
                  className="btn btn-sm"
                  aria-label="Next page"
                  disabled={currentPage >= maxPageNum}
                  onClick={() => setCurrentPage((p) => Math.min(maxPageNum, p + 1))}
                >
                  <ChevronRight size={14} aria-hidden="true" />
                </button>
                {centerTab === "rendered" ? (
                  <>
                    <button
                      type="button"
                      className="btn btn-sm"
                      aria-label="Zoom out"
                      onClick={() => setZoomPercent((z) => Math.max(50, z - 20))}
                    >
                      <ZoomOut size={13} aria-hidden="true" />
                    </button>
                    <button
                      type="button"
                      className="btn btn-sm"
                      aria-label="Zoom in"
                      onClick={() => setZoomPercent((z) => Math.min(200, z + 20))}
                    >
                      <ZoomIn size={13} aria-hidden="true" />
                    </button>
                  </>
                ) : null}
              </div>
            </div>

            <div className="viewer-pane-body">
              {centerTab === "rendered" ? (
                renderedImageSrc && !imageFailed ? (
                  <div className="viewer-image-stage">
                    <img
                      src={renderedImageSrc}
                      alt={`${docDetail.filename} page ${currentPage}`}
                      style={{ width: `${zoomPercent}%`, maxWidth: "none" }}
                      onError={() => setImageFailed(true)}
                    />
                  </div>
                ) : (
                  <div className="empty-state">
                    <p style={{ margin: "0 0 0.6rem" }}>
                      No rendered page PNG is available for page {currentPage} (for example,
                      spreadsheets or plain text files).
                    </p>
                    <button
                      type="button"
                      className="btn"
                      onClick={() => setCenterTab("original")}
                    >
                      Switch to Original File
                    </button>
                  </div>
                )
              ) : docDetail.file_extension === "pdf" ||
                docDetail.file_extension === "txt" ||
                docDetail.file_extension === "csv" ||
                docDetail.file_extension === "png" ||
                docDetail.file_extension === "jpg" ||
                docDetail.file_extension === "jpeg" ? (
                <iframe
                  title={`Original file preview for ${docDetail.filename}`}
                  src={originalContentUrl}
                  style={{ width: "100%", height: "100%", border: "none", minHeight: "480px" }}
                />
              ) : (
                <div className="empty-state">
                  <p style={{ margin: "0 0 0.65rem" }}>
                    Inline browser preview is not supported for{" "}
                    <strong>.{docDetail.file_extension}</strong> files. Inspect the extracted
                    tables on the right or open/download the original file.
                  </p>
                  <a
                    className="btn btn-primary"
                    href={originalContentUrl}
                    target="_blank"
                    rel="noreferrer"
                  >
                    <ExternalLink size={14} aria-hidden="true" />
                    <span>Download / Open {docDetail.filename}</span>
                  </a>
                </div>
              )}
            </div>
          </section>

          {/* Right Pane: Extracted Text + Tables / Cell Inspector */}
          <section className="viewer-pane" aria-label="Extracted content inspector">
            <div className="viewer-pane-header">
              <div style={{ display: "flex", gap: "0.35rem" }} role="tablist" aria-label="Inspector tabs">
                <button
                  type="button"
                  role="tab"
                  aria-selected={rightTab === "text"}
                  className="tab-btn"
                  style={{ padding: "0.25rem 0.6rem", minBlockSize: "28px" }}
                  onClick={() => setRightTab("text")}
                >
                  Extracted Text
                </button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={rightTab === "tables"}
                  className="tab-btn"
                  style={{ padding: "0.25rem 0.6rem", minBlockSize: "28px" }}
                  onClick={() => setRightTab("tables")}
                >
                  Tables &amp; Cells ({tableOrCellElements.length})
                </button>
              </div>
              {pageDetail?.sheet_name ? (
                <span className="badge badge-info">{pageDetail.sheet_name}</span>
              ) : null}
            </div>

            <div className="viewer-pane-body">
              {loadingPage ? (
                <div>Loading page {currentPage}...</div>
              ) : !pageDetail ? (
                <div className="empty-state">No extracted text stored for this page yet.</div>
              ) : rightTab === "text" ? (
                <div className="stack-sm">
                  {highlightText ? (
                    <div className="alert alert-info" style={{ padding: "0.5rem 0.75rem" }}>
                      <span>
                        Highlighting citation/search text:{" "}
                        <strong>“{highlightText.slice(0, 90)}”</strong>
                      </span>
                    </div>
                  ) : null}
                  <div
                    style={{
                      whiteSpace: "pre-wrap",
                      fontSize: "0.87rem",
                      lineHeight: 1.65,
                      color: "#1e293b",
                    }}
                  >
                    {pageDetail.raw_text
                      ? renderHighlightedText(pageDetail.raw_text, highlightText)
                      : "No raw text extracted on this page."}
                  </div>
                </div>
              ) : tableOrCellElements.length === 0 ? (
                <div className="empty-state">
                  No structured tables or spreadsheet cells detected on page {currentPage}.
                </div>
              ) : (
                <div className="stack-sm">
                  <div
                    tabIndex={0}
                    role="region"
                    aria-label="Extracted tables and spreadsheet cells"
                    className="table-wrapper"
                  >
                    <table className="data-table">
                      <thead>
                        <tr>
                          <th scope="col">Type / Ref</th>
                          <th scope="col">Content / Value</th>
                          <th scope="col">Details</th>
                        </tr>
                      </thead>
                      <tbody>
                        {tableOrCellElements.map((el, idx) => {
                          const ref = el.spreadsheet_ref;
                          const cellLabel =
                            ref?.cell_ref ||
                            ref?.cell_range ||
                            (ref?.row_index && ref?.column_index
                              ? `R${ref.row_index}C${ref.column_index}`
                              : el.element_type);
                          return (
                            <tr key={el.id || el.element_id || idx}>
                              <td>
                                <div style={{ fontWeight: 600 }}>{cellLabel}</div>
                                {ref?.sheet_name ? (
                                  <div className="field-hint">{ref.sheet_name}</div>
                                ) : null}
                              </td>
                              <td style={{ whiteSpace: "pre-wrap" }}>
                                {renderHighlightedText(extractElementText(el), highlightText)}
                              </td>
                              <td className="field-hint">
                                {ref?.column_header ? `Header: ${ref.column_header}` : ""}
                                {ref?.formula ? ` · Formula: ${ref.formula}` : ""}
                                {el.bbox
                                  ? `BBox [${Math.round(el.bbox.x0)}, ${Math.round(el.bbox.y0)}]`
                                  : ""}
                              </td>
                            </tr>
                          );
                        })}
                      </tbody>
                    </table>
                  </div>
                </div>
              )}
            </div>
          </section>
        </div>
      )}
    </div>
  );
}
