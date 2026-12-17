import { useCallback, useEffect, useId, useState } from "react";
import type { FormEvent, KeyboardEvent } from "react";
import {
  AlertTriangle,
  GitCompareArrows,
  Send,
  ShieldAlert,
  Sparkles,
} from "lucide-react";
import { apiClient } from "../api/client";
import { CitationChip } from "../components/CitationChip";
import { ConsentDialog } from "../components/ConsentDialog";
import { StatusBadge } from "../components/StatusBadge";
import type {
  CompareDocumentsResponse,
  ConflictRecordDTO,
  ContradictionItemDTO,
  ConversationMessageDTO,
  DocumentLibraryItem,
  SummaryDetailResponse,
  VerifiedCitationDTO,
  ViewerNavigationTarget,
  WorkspaceResponse,
} from "../types/api";
import { formatCostUsd, formatErrorMessage } from "../utils/format";

interface MultiDocWorkspacePageProps {
  activeWorkspace: WorkspaceResponse | null;
  requireConsent: boolean;
  sessionConsentGranted: boolean;
  onGrantSessionConsent: () => void;
  onOpenViewer: (target: ViewerNavigationTarget) => void;
}

type MultiPendingAction =
  | { kind: "compare" }
  | { kind: "summary" }
  | { kind: "qa"; question: string };

export function MultiDocWorkspacePage({
  activeWorkspace,
  requireConsent,
  sessionConsentGranted,
  onGrantSessionConsent,
  onOpenViewer,
}: MultiDocWorkspacePageProps) {
  const focusTopicId = useId();
  const qaInputId = useId();

  const [docs, setDocs] = useState<DocumentLibraryItem[]>([]);
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [focusTopic, setFocusTopic] = useState("");
  const [activeTab, setActiveTab] = useState<
    "contradictions" | "comparisons" | "summary" | "qa"
  >("contradictions");

  const [compareResult, setCompareResult] = useState<CompareDocumentsResponse | null>(null);
  const [savedConflicts, setSavedConflicts] = useState<ConflictRecordDTO[]>([]);
  const [combinedSummary, setCombinedSummary] = useState<SummaryDetailResponse | null>(null);

  const [qaConvId, setQaConvId] = useState<string | null>(null);
  const [qaMessages, setQaMessages] = useState<ConversationMessageDTO[]>([]);
  const [qaDraft, setQaDraft] = useState("");

  const [busyAction, setBusyAction] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [pendingAction, setPendingAction] = useState<MultiPendingAction | null>(null);

  const workspaceId = activeWorkspace?.id;

  const loadWorkspaceData = useCallback(async () => {
    if (!workspaceId) {
      setDocs([]);
      setSelectedIds([]);
      setSavedConflicts([]);
      return;
    }
    try {
      const [docsRes, conflictsRes] = await Promise.all([
        apiClient.listDocuments({ workspace_id: workspaceId, limit: 100, offset: 0 }),
        apiClient.listConflicts(workspaceId, { limit: 50, offset: 0 }).catch(() => null),
      ]);
      setDocs(docsRes.items);
      setSelectedIds((prev) => {
        const validPrev = prev.filter((id) => docsRes.items.some((d) => d.id === id));
        if (validPrev.length > 0) return validPrev;
        return docsRes.items.slice(0, 4).map((d) => d.id);
      });
      if (conflictsRes) {
        setSavedConflicts(conflictsRes.conflicts);
      }
    } catch (err) {
      setError(formatErrorMessage(err));
    }
  }, [workspaceId]);

  useEffect(() => {
    void loadWorkspaceData();
  }, [loadWorkspaceData]);

  function toggleDoc(docId: string) {
    setSelectedIds((prev) =>
      prev.includes(docId) ? prev.filter((id) => id !== docId) : [...prev, docId]
    );
  }

  function docNameById(docId: string | undefined): string {
    if (!docId) return "Document";
    return docs.find((d) => d.id === docId)?.filename ?? docId;
  }

  async function executeCompare() {
    if (!workspaceId || selectedIds.length < 2) return;
    setBusyAction("compare");
    setError(null);
    try {
      const res = await apiClient.compareWorkspaceDocuments(workspaceId, {
        document_ids: selectedIds,
        focus_topic: focusTopic.trim() || null,
        transmission_consent: true,
      });
      setCompareResult(res);
      setActiveTab(res.contradictions.length > 0 ? "contradictions" : "comparisons");
      const refreshed = await apiClient.listConflicts(workspaceId, { limit: 50 }).catch(() => null);
      if (refreshed) setSavedConflicts(refreshed.conflicts);
    } catch (err) {
      setError(formatErrorMessage(err));
    } finally {
      setBusyAction(null);
    }
  }

  async function executeCombinedSummary() {
    if (!workspaceId || selectedIds.length === 0) return;
    setBusyAction("summary");
    setError(null);
    try {
      const res = await apiClient.generateSummary({
        workspace_id: workspaceId,
        document_ids: selectedIds,
        detail_level: "standard",
        transmission_consent: true,
      });
      setCombinedSummary(res);
      setActiveTab("summary");
    } catch (err) {
      setError(formatErrorMessage(err));
    } finally {
      setBusyAction(null);
    }
  }

  async function executeCrossDocQa(questionText: string) {
    if (!workspaceId || selectedIds.length === 0) return;
    const trimmed = questionText.trim();
    if (!trimmed) return;

    setBusyAction("qa");
    setError(null);
    const userMsg: ConversationMessageDTO = {
      id: `user-${Date.now()}`,
      role: "user",
      content: trimmed,
      created_at: new Date().toISOString(),
    };
    setQaMessages((prev) => [...prev, userMsg]);
    setQaDraft("");

    try {
      const res = await apiClient.askQuestion({
        workspace_id: workspaceId,
        document_ids: selectedIds,
        question: trimmed,
        conversation_id: qaConvId ?? undefined,
        transmission_consent: true,
      });
      if (res.conversation_id) setQaConvId(res.conversation_id);
      const citations =
        res.citations ?? (res.claims ? res.claims.flatMap((c) => c.citations) : []);
      const assistantMsg: ConversationMessageDTO = {
        id: res.message_id || res.query_id || `assistant-${Date.now()}`,
        role: "assistant",
        content: res.answer_text,
        insufficient_evidence: res.insufficient_evidence,
        citations,
        usage: res.usage ?? null,
        latency_ms: res.latency_ms,
        created_at: new Date().toISOString(),
      };
      setQaMessages((prev) => [...prev, assistantMsg]);
    } catch (err) {
      setError(formatErrorMessage(err));
      setQaMessages((prev) => prev.filter((m) => m.id !== userMsg.id));
      setQaDraft(trimmed);
    } finally {
      setBusyAction(null);
    }
  }

  function runWithConsent(action: MultiPendingAction) {
    if (!requireConsent || sessionConsentGranted) {
      if (action.kind === "compare") void executeCompare();
      else if (action.kind === "summary") void executeCombinedSummary();
      else void executeCrossDocQa(action.question);
      return;
    }
    setPendingAction(action);
  }

  function handleQaSubmit(e: FormEvent) {
    e.preventDefault();
    if (!qaDraft.trim() || busyAction || selectedIds.length === 0) return;
    runWithConsent({ kind: "qa", question: qaDraft.trim() });
  }

  function handleQaKeyDown(e: KeyboardEvent<HTMLTextAreaElement>) {
    if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
      e.preventDefault();
      if (qaDraft.trim() && !busyAction && selectedIds.length > 0) {
        runWithConsent({ kind: "qa", question: qaDraft.trim() });
      }
    }
  }

  function renderSideBox(
    label: string,
    side:
      | ContradictionItemDTO["source_a"]
      | ConflictRecordDTO["evidence_a"]
      | undefined
  ) {
    if (!side) return null;

    if ("exact_source_text" in side) {
      const cit: VerifiedCitationDTO = {
        document_id: side.document_id,
        filename: docNameById(side.document_id),
        page_number: side.page_number,
        quoted_text: side.exact_source_text,
        verification_status: "VERIFIED",
      };
      return (
        <div className="source-box">
          <div className="source-box-label">{label}</div>
          <div style={{ fontWeight: 600, fontSize: "0.86rem", marginBottom: "0.25rem" }}>
            {side.subject} · {side.predicate}: {side.value}
            {side.unit ? ` ${side.unit}` : ""}
          </div>
          <div style={{ fontSize: "0.85rem", color: "#334155" }}>
            “{side.exact_source_text}”
          </div>
          <div className="citation-list">
            <CitationChip citation={cit} onOpenViewer={onOpenViewer} />
          </div>
        </div>
      );
    }

    const sideClaim = side.claim_summary || side.claim_or_value;
    const cit: VerifiedCitationDTO | null =
      side.citation ||
      (side.document_id
        ? {
            document_id: side.document_id,
            filename: side.filename || docNameById(side.document_id),
            page_number: side.page_number ?? 1,
            sheet_name: side.sheet_name,
            cell_ref: side.cell_ref,
            quoted_text: side.quoted_text || sideClaim || "",
            verification_status: side.verification_status,
          }
        : null);

    return (
      <div className="source-box">
        <div className="source-box-label">{label}</div>
        {sideClaim ? (
          <div style={{ fontWeight: 600, fontSize: "0.86rem", marginBottom: "0.25rem" }}>
            {sideClaim}
          </div>
        ) : null}
        {side.quoted_text ? (
          <div style={{ fontSize: "0.85rem", color: "#334155" }}>“{side.quoted_text}”</div>
        ) : null}
        {cit ? (
          <div className="citation-list">
            <CitationChip citation={cit} onOpenViewer={onOpenViewer} />
          </div>
        ) : null}
      </div>
    );
  }

  const selectedDocNames = docs
    .filter((d) => selectedIds.includes(d.id))
    .map((d) => d.filename);

  return (
    <div className="stack-md">
      <div className="page-header">
        <div>
          <h1>Multi-Document Workspace</h1>
          <p className="page-subtitle">
            Compare facts, dates, and numbers across documents, inspect side-by-side contradictions,
            and ask cross-document questions.
          </p>
        </div>
      </div>

      {error ? (
        <div role="alert" className="alert alert-danger">
          {error}
        </div>
      ) : null}

      {!activeWorkspace ? (
        <div className="empty-state">Select or create a workspace on the Dashboard first.</div>
      ) : docs.length === 0 ? (
        <div className="empty-state">
          Upload at least two documents to “{activeWorkspace.name}” to run cross-document
          comparison and contradiction detection.
        </div>
      ) : (
        <div className="qa-layout" style={{ gridTemplateColumns: "300px minmax(0, 1fr)" }}>
          {/* Left Selection & Actions Panel */}
          <aside className="card stack-md" aria-label="Document selection">
            <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between" }}>
              <span style={{ fontWeight: 600, fontSize: "0.92rem" }}>
                Select Documents ({selectedIds.length}/{docs.length})
              </span>
              <div style={{ display: "flex", gap: "0.35rem" }}>
                <button
                  type="button"
                  className="btn btn-sm"
                  onClick={() => setSelectedIds(docs.map((d) => d.id))}
                >
                  All
                </button>
                <button
                  type="button"
                  className="btn btn-sm"
                  onClick={() => setSelectedIds([])}
                >
                  None
                </button>
              </div>
            </div>

            <div className="stack-sm" style={{ maxHeight: "290px", overflowY: "auto" }}>
              {docs.map((doc) => (
                <label
                  key={doc.id}
                  className="checkbox-row"
                  style={{
                    padding: "0.45rem 0.55rem",
                    border: "1px solid var(--border-subtle)",
                    borderRadius: "var(--radius-sm)",
                    alignItems: "flex-start",
                  }}
                >
                  <input
                    type="checkbox"
                    checked={selectedIds.includes(doc.id)}
                    onChange={() => toggleDoc(doc.id)}
                  />
                  <div style={{ minWidth: 0 }}>
                    <div style={{ fontWeight: 500, fontSize: "0.85rem", wordBreak: "break-word" }}>
                      {doc.filename}
                    </div>
                    <div style={{ marginTop: "0.2rem" }}>
                      <StatusBadge value={doc.ingestion_status} />
                    </div>
                  </div>
                </label>
              ))}
            </div>

            <div className="field">
              <label htmlFor={focusTopicId}>Comparison Focus Topic (optional)</label>
              <input
                id={focusTopicId}
                type="text"
                className="input"
                value={focusTopic}
                onChange={(e) => setFocusTopic(e.target.value)}
                placeholder="e.g. revenue figures, termination dates"
              />
            </div>

            <div className="stack-sm">
              <button
                type="button"
                className="btn btn-primary"
                disabled={selectedIds.length < 2 || busyAction !== null}
                onClick={() => runWithConsent({ kind: "compare" })}
              >
                <GitCompareArrows size={15} aria-hidden="true" />
                <span>
                  {busyAction === "compare"
                    ? "Comparing with Grok..."
                    : "Compare & Detect Contradictions"}
                </span>
              </button>

              <button
                type="button"
                className="btn"
                disabled={selectedIds.length === 0 || busyAction !== null}
                onClick={() => runWithConsent({ kind: "summary" })}
              >
                <Sparkles size={15} aria-hidden="true" />
                <span>
                  {busyAction === "summary"
                    ? "Summarizing..."
                    : "Generate Combined Summary"}
                </span>
              </button>
            </div>
          </aside>

          {/* Right Analysis Workspace */}
          <section className="card stack-md">
            <div className="tablist" role="tablist" aria-label="Multi-document views">
              <button
                type="button"
                role="tab"
                aria-selected={activeTab === "contradictions"}
                className="tab-btn"
                onClick={() => setActiveTab("contradictions")}
              >
                Contradictions (
                {(compareResult?.contradictions.length ?? 0) + savedConflicts.length})
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={activeTab === "comparisons"}
                className="tab-btn"
                onClick={() => setActiveTab("comparisons")}
              >
                Fact / Date / Number Tables
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={activeTab === "summary"}
                className="tab-btn"
                onClick={() => setActiveTab("summary")}
              >
                Combined Summary
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={activeTab === "qa"}
                className="tab-btn"
                onClick={() => setActiveTab("qa")}
              >
                Cross-Document Q&amp;A
              </button>
            </div>

            {activeTab === "contradictions" ? (
              <div className="stack-md">
                {compareResult?.contradictions.length ? (
                  compareResult.contradictions.map((c, idx) => (
                    <article
                      key={c.id || idx}
                      className="card"
                      style={{ borderColor: "#fecaca" }}
                    >
                      <div
                        style={{
                          display: "flex",
                          flexWrap: "wrap",
                          alignItems: "center",
                          gap: "0.5rem",
                          marginBottom: "0.45rem",
                        }}
                      >
                        <ShieldAlert size={16} color="#b91c1c" aria-hidden="true" />
                        <StatusBadge value={c.severity} />
                        <span className="badge badge-neutral">{c.conflict_type}</span>
                      </div>
                      <p style={{ margin: 0, fontWeight: 500 }}>{c.description}</p>
                      <div className="contradiction-grid">
                        {renderSideBox("Source A", c.source_a ?? c.evidence_a)}
                        {renderSideBox("Source B", c.source_b ?? c.evidence_b)}
                      </div>
                    </article>
                  ))
                ) : null}

                {savedConflicts.length > 0 ? (
                  <div className="stack-sm">
                    <h2 className="card-title">
                      Persisted Workspace Contradictions ({savedConflicts.length})
                    </h2>
                    {savedConflicts.map((conflict) => (
                      <article key={conflict.id} className="card">
                        <div
                          style={{
                            display: "flex",
                            flexWrap: "wrap",
                            alignItems: "center",
                            gap: "0.5rem",
                            marginBottom: "0.45rem",
                          }}
                        >
                          <StatusBadge value={conflict.severity} />
                          <span className="badge badge-neutral">{conflict.conflict_type}</span>
                          <span className="badge badge-neutral">
                            {conflict.detection_method}
                          </span>
                          <span className="badge badge-neutral">
                            {conflict.resolution_status}
                          </span>
                        </div>
                        <p style={{ margin: 0, fontWeight: 500 }}>{conflict.description}</p>
                        <div className="contradiction-grid">
                          {renderSideBox("Source A (Evidence A)", conflict.evidence_a)}
                          {renderSideBox("Source B (Evidence B)", conflict.evidence_b)}
                        </div>
                      </article>
                    ))}
                  </div>
                ) : null}

                {(!compareResult || compareResult.contradictions.length === 0) &&
                savedConflicts.length === 0 ? (
                  <div className="empty-state">
                    Select at least 2 documents and click{" "}
                    <strong>Compare &amp; Detect Contradictions</strong> to analyze discrepancies
                    side by side.
                  </div>
                ) : null}
              </div>
            ) : activeTab === "comparisons" ? (
              !compareResult ? (
                <div className="empty-state">
                  Run <strong>Compare &amp; Detect Contradictions</strong> to populate fact, date,
                  and numerical comparison tables.
                </div>
              ) : (
                <div className="stack-md">
                  {compareResult.insufficient_evidence ? (
                    <div role="status" className="alert alert-warning">
                      <AlertTriangle size={16} aria-hidden="true" />
                      <span>
                        Insufficient overlapping evidence found across the selected documents for
                        some topics.
                      </span>
                    </div>
                  ) : null}

                  {compareResult.common_themes.length > 0 ? (
                    <div>
                      <h2 className="card-title">Common Themes</h2>
                      <div style={{ display: "flex", flexWrap: "wrap", gap: "0.4rem", marginTop: "0.4rem" }}>
                        {compareResult.common_themes.map((t, i) => (
                          <span
                            key={i}
                            className="badge badge-info"
                            title={typeof t === "string" ? undefined : t.summary}
                          >
                            {typeof t === "string" ? t : t.theme}
                          </span>
                        ))}
                      </div>
                    </div>
                  ) : null}

                  {compareResult.comparisons.length > 0 ? (
                    <div
                      tabIndex={0}
                      role="region"
                      aria-label="Topic comparison table"
                      className="table-wrapper"
                    >
                      <table className="data-table">
                        <caption>Topic &amp; Fact Comparisons</caption>
                        <thead>
                          <tr>
                            <th scope="col">Dimension / Topic</th>
                            <th scope="col">Comparison Summary</th>
                            <th scope="col">Per-Document Positions &amp; Citations</th>
                          </tr>
                        </thead>
                        <tbody>
                          {compareResult.comparisons.map((row, idx) => (
                            <tr key={idx}>
                              <th scope="row" style={{ fontWeight: 600 }}>
                                {row.dimension || row.topic || ""}
                              </th>
                              <td>{row.summary}</td>
                              <td>
                                {row.per_document?.map((pd, pIdx) => (
                                  <div key={pIdx} style={{ marginBottom: "0.35rem" }}>
                                    <strong>{pd.filename}:</strong> {pd.position || pd.stance_or_value || ""}
                                    {pd.page_number ? (
                                      <button
                                        type="button"
                                        className="citation-chip"
                                        style={{ marginInlineStart: "0.4rem" }}
                                        onClick={() =>
                                          onOpenViewer({
                                            documentId: pd.document_id,
                                            pageNumber: pd.page_number ?? 1,
                                          })
                                        }
                                      >
                                        p. {pd.page_number}
                                      </button>
                                    ) : null}
                                    {pd.citations && pd.citations.length > 0 ? (
                                      <div className="citation-list">
                                        {pd.citations.map((cit, cIdx) => (
                                          <CitationChip
                                            key={cit.citation_id || cIdx}
                                            citation={cit}
                                            onOpenViewer={onOpenViewer}
                                          />
                                        ))}
                                      </div>
                                    ) : null}
                                  </div>
                                ))}
                                {row.citations && row.citations.length > 0 ? (
                                  <div className="citation-list">
                                    {row.citations.map((cit, cIdx) => (
                                      <CitationChip
                                        key={cIdx}
                                        citation={cit}
                                        onOpenViewer={onOpenViewer}
                                      />
                                    ))}
                                  </div>
                                ) : null}
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  ) : null}

                  {compareResult.numerical_comparisons.length > 0 ? (
                    <div
                      tabIndex={0}
                      role="region"
                      aria-label="Numerical comparison table"
                      className="table-wrapper"
                    >
                      <table className="data-table">
                        <caption>Numerical Comparisons</caption>
                        <thead>
                          <tr>
                            <th scope="col">Metric</th>
                            <th scope="col">Document Values</th>
                          </tr>
                        </thead>
                        <tbody>
                          {compareResult.numerical_comparisons.map((num, idx) => {
                            const entries = num.entries ?? num.values ?? [];
                            return (
                              <tr key={idx}>
                                <th scope="row" style={{ fontWeight: 600 }}>
                                  <div>{num.metric}</div>
                                  {num.variance_note ? (
                                    <div className="field-hint" style={{ fontWeight: 400 }}>
                                      {num.variance_note}
                                    </div>
                                  ) : null}
                                </th>
                                <td>
                                  {entries.map((v, vIdx) => (
                                    <div key={vIdx} style={{ marginBottom: "0.25rem" }}>
                                      <strong>{v.filename}:</strong> {v.value}
                                      {v.unit ? ` ${v.unit}` : ""}
                                      {v.period ? ` (${v.period})` : ""}
                                      {v.page_number ? ` · p. ${v.page_number}` : ""}
                                      {v.citations && v.citations.length > 0 ? (
                                        <div className="citation-list">
                                          {v.citations.map((cit, cIdx) => (
                                            <CitationChip
                                              key={cit.citation_id || cIdx}
                                              citation={cit}
                                              onOpenViewer={onOpenViewer}
                                            />
                                          ))}
                                        </div>
                                      ) : null}
                                    </div>
                                  ))}
                                </td>
                              </tr>
                            );
                          })}
                        </tbody>
                      </table>
                    </div>
                  ) : null}

                  {compareResult.important_dates.length > 0 ? (
                    <div>
                      <h2 className="card-title">Important Dates Across Documents</h2>
                      <ul style={{ margin: "0.4rem 0 0", paddingInlineStart: "1.2rem" }}>
                        {compareResult.important_dates.map((d, idx) => (
                          <li key={idx}>
                            <strong>{d.date}:</strong> {d.event || d.description || ""}
                          </li>
                        ))}
                      </ul>
                    </div>
                  ) : null}
                </div>
              )
            ) : activeTab === "summary" ? (
              !combinedSummary ? (
                <div className="empty-state">
                  Select documents on the left and click{" "}
                  <strong>Generate Combined Summary</strong>.
                </div>
              ) : (
                <div className="stack-md">
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                    <h2 className="card-title">Combined Executive Summary</h2>
                    {combinedSummary.usage ? (
                      <span className="badge badge-neutral">
                        {(combinedSummary.usage.total_tokens ?? 0).toLocaleString()} tokens ·{" "}
                        {formatCostUsd(combinedSummary.usage.estimated_cost_usd ?? 0)}
                      </span>
                    ) : null}
                  </div>
                  <p style={{ margin: 0, whiteSpace: "pre-wrap" }}>
                    {combinedSummary.executive_summary || combinedSummary.summary_text}
                  </p>
                  {combinedSummary.key_findings && combinedSummary.key_findings.length > 0 ? (
                    <div>
                      <h3 style={{ margin: "0 0 0.4rem", fontSize: "0.95rem" }}>
                        Combined Key Findings
                      </h3>
                      <ul style={{ margin: 0, paddingInlineStart: "1.2rem" }}>
                        {combinedSummary.key_findings.map((f, idx) => (
                          <li key={idx}>
                            {typeof f === "string" ? f : f.finding || f.text || ""}
                          </li>
                        ))}
                      </ul>
                    </div>
                  ) : null}
                  {combinedSummary.citations && combinedSummary.citations.length > 0 ? (
                    <div className="citation-list">
                      {combinedSummary.citations.map((c, idx) => (
                        <CitationChip
                          key={c.citation_id || idx}
                          citation={c}
                          onOpenViewer={onOpenViewer}
                        />
                      ))}
                    </div>
                  ) : null}
                </div>
              )
            ) : (
              /* Cross-Document Q&A */
              <div className="stack-md">
                <div className="chat-messages" aria-live="polite">
                  {qaMessages.length === 0 ? (
                    <div className="empty-state">
                      Ask a question across the {selectedIds.length} selected document
                      {selectedIds.length === 1 ? "" : "s"}.
                    </div>
                  ) : (
                    qaMessages.map((msg) => (
                      <div key={msg.id} className={`chat-bubble ${msg.role}`}>
                        {msg.insufficient_evidence ? (
                          <div
                            className="alert alert-warning"
                            style={{ marginBottom: "0.45rem", padding: "0.4rem 0.6rem" }}
                          >
                            Insufficient evidence across the selected documents.
                          </div>
                        ) : null}
                        <div>{msg.content}</div>
                        {msg.role === "assistant" && msg.citations && msg.citations.length > 0 ? (
                          <div className="citation-list">
                            {msg.citations.map((cit, idx) => (
                              <CitationChip
                                key={cit.citation_id || idx}
                                citation={cit}
                                onOpenViewer={onOpenViewer}
                              />
                            ))}
                          </div>
                        ) : null}
                      </div>
                    ))
                  )}
                </div>

                <form onSubmit={handleQaSubmit} className="stack-sm">
                  <div className="field">
                    <label htmlFor={qaInputId}>
                      Cross-Document Question ({selectedIds.length} selected)
                    </label>
                    <textarea
                      id={qaInputId}
                      className="textarea"
                      value={qaDraft}
                      onChange={(e) => setQaDraft(e.target.value)}
                      onKeyDown={handleQaKeyDown}
                      placeholder="e.g. Where do the two reports disagree on 2025 operating expenses?"
                      disabled={busyAction !== null || selectedIds.length === 0}
                    />
                  </div>
                  <div style={{ display: "flex", justifyContent: "flex-end" }}>
                    <button
                      type="submit"
                      className="btn btn-primary"
                      disabled={!qaDraft.trim() || busyAction !== null || selectedIds.length === 0}
                    >
                      <Send size={14} aria-hidden="true" />
                      <span>{busyAction === "qa" ? "Asking Grok..." : "Ask Across Documents"}</span>
                    </button>
                  </div>
                </form>
              </div>
            )}
          </section>
        </div>
      )}

      <ConsentDialog
        open={pendingAction !== null}
        actionLabel={
          pendingAction?.kind === "compare"
            ? "Multi-Document Comparison & Contradiction Analysis"
            : pendingAction?.kind === "summary"
            ? "Combined Multi-Document Summary"
            : "Cross-Document Q&A"
        }
        documentNames={selectedDocNames}
        onCancel={() => setPendingAction(null)}
        onConfirm={(remember) => {
          const act = pendingAction;
          setPendingAction(null);
          if (remember) onGrantSessionConsent();
          if (!act) return;
          if (act.kind === "compare") void executeCompare();
          else if (act.kind === "summary") void executeCombinedSummary();
          else void executeCrossDocQa(act.question);
        }}
      />
    </div>
  );
}
