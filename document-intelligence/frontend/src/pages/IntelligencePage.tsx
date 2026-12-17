import { useCallback, useEffect, useId, useState } from "react";
import type { FormEvent, KeyboardEvent } from "react";
import {
  AlertTriangle,
  MessageSquarePlus,
  RefreshCw,
  Send,
  Sparkles,
} from "lucide-react";
import { apiClient } from "../api/client";
import { CitationChip } from "../components/CitationChip";
import { ConsentDialog } from "../components/ConsentDialog";
import { StatusBadge } from "../components/StatusBadge";
import type {
  ConversationDetailResponse,
  ConversationMessageDTO,
  ConversationSummaryDTO,
  DocumentLibraryItem,
  SummaryDetailResponse,
  SummaryDetailLevel,
  VerifiedCitationDTO,
  ViewerNavigationTarget,
  WorkspaceResponse,
} from "../types/api";
import { formatCostUsd, formatDateTime, formatErrorMessage } from "../utils/format";

interface IntelligencePageProps {
  activeWorkspace: WorkspaceResponse | null;
  initialDocumentId: string | null;
  requireConsent: boolean;
  sessionConsentGranted: boolean;
  onGrantSessionConsent: () => void;
  onOpenViewer: (target: ViewerNavigationTarget) => void;
}

type PendingAction =
  | { kind: "summary"; detailLevel: SummaryDetailLevel }
  | { kind: "ask"; question: string };

function normalizeCitations(summary: SummaryDetailResponse): VerifiedCitationDTO[] {
  if (summary.citations && summary.citations.length > 0) return summary.citations;
  const collected: VerifiedCitationDTO[] = [];
  for (const sec of summary.section_summaries ?? []) {
    for (const c of sec.citations ?? []) collected.push(c);
  }
  return collected;
}

export function IntelligencePage({
  activeWorkspace,
  initialDocumentId,
  requireConsent,
  sessionConsentGranted,
  onGrantSessionConsent,
  onOpenViewer,
}: IntelligencePageProps) {
  const docSelectId = useId();
  const detailLevelId = useId();
  const savedSummaryId = useId();
  const questionInputId = useId();

  const [docs, setDocs] = useState<DocumentLibraryItem[]>([]);
  const [selectedDocId, setSelectedDocId] = useState<string>(initialDocumentId ?? "");
  const [activeTab, setActiveTab] = useState<"summary" | "qa">("summary");

  // Summary state
  const [detailLevel, setDetailLevel] = useState<SummaryDetailLevel>("standard");
  const [savedSummaries, setSavedSummaries] = useState<SummaryDetailResponse[]>([]);
  const [activeSummary, setActiveSummary] = useState<SummaryDetailResponse | null>(null);
  const [generatingSummary, setGeneratingSummary] = useState(false);

  // Q&A state
  const [conversations, setConversations] = useState<ConversationSummaryDTO[]>([]);
  const [activeConvId, setActiveConvId] = useState<string | null>(null);
  const [messages, setMessages] = useState<ConversationMessageDTO[]>([]);
  const [questionDraft, setQuestionDraft] = useState("");
  const [asking, setAsking] = useState(false);

  // Consent & Errors
  const [pendingAction, setPendingAction] = useState<PendingAction | null>(null);
  const [error, setError] = useState<string | null>(null);

  const workspaceId = activeWorkspace?.id;

  useEffect(() => {
    if (initialDocumentId) {
      setSelectedDocId(initialDocumentId);
    }
  }, [initialDocumentId]);

  // Load workspace documents
  useEffect(() => {
    if (!workspaceId) {
      setDocs([]);
      return;
    }
    apiClient
      .listDocuments({ workspace_id: workspaceId, limit: 100, offset: 0 })
      .then((res) => {
        setDocs(res.items);
        setSelectedDocId((prev) => {
          if (prev && res.items.some((d) => d.id === prev)) return prev;
          const indexed = res.items.find(
            (d) => d.ingestion_status === "INDEXED" || d.ingestion_status === "PARTIAL_SUCCESS"
          );
          return indexed?.id ?? res.items[0]?.id ?? "";
        });
      })
      .catch((err) => setError(formatErrorMessage(err)));
  }, [workspaceId]);

  const loadSummaries = useCallback(async () => {
    if (!workspaceId || !selectedDocId) {
      setSavedSummaries([]);
      setActiveSummary(null);
      return;
    }
    try {
      const res = await apiClient.listSummaries(workspaceId, selectedDocId);
      setSavedSummaries(res.summaries);
      setActiveSummary(res.summaries[0] ?? null);
    } catch {
      setSavedSummaries([]);
      setActiveSummary(null);
    }
  }, [workspaceId, selectedDocId]);

  const loadConversations = useCallback(async () => {
    if (!workspaceId) {
      setConversations([]);
      return;
    }
    try {
      const res = await apiClient.listConversations(workspaceId);
      setConversations(res.conversations);
    } catch {
      setConversations([]);
    }
  }, [workspaceId]);

  useEffect(() => {
    void loadSummaries();
  }, [loadSummaries]);

  useEffect(() => {
    void loadConversations();
  }, [loadConversations]);

  async function selectConversation(convId: string) {
    setActiveConvId(convId);
    setError(null);
    try {
      const detail: ConversationDetailResponse = await apiClient.getConversation(convId);
      setMessages(detail.messages);
    } catch (err) {
      setError(formatErrorMessage(err));
    }
  }

  async function executeSummary(level: SummaryDetailLevel) {
    if (!workspaceId || !selectedDocId) return;
    setGeneratingSummary(true);
    setError(null);
    try {
      const summary = await apiClient.generateSummary({
        workspace_id: workspaceId,
        document_id: selectedDocId,
        document_ids: [selectedDocId],
        detail_level: level,
        transmission_consent: true,
      });
      setActiveSummary(summary);
      setSavedSummaries((prev) => [
        summary,
        ...prev.filter((s) => s.id !== summary.id),
      ]);
    } catch (err) {
      setError(formatErrorMessage(err));
    } finally {
      setGeneratingSummary(false);
    }
  }

  async function executeAsk(questionText: string) {
    if (!workspaceId || !selectedDocId) return;
    const trimmed = questionText.trim();
    if (!trimmed) return;

    setAsking(true);
    setError(null);
    const optimisticUser: ConversationMessageDTO = {
      id: `local-${Date.now()}`,
      role: "user",
      content: trimmed,
      created_at: new Date().toISOString(),
    };
    setMessages((prev) => [...prev, optimisticUser]);
    setQuestionDraft("");

    try {
      const res = await apiClient.askQuestion({
        workspace_id: workspaceId,
        document_ids: [selectedDocId],
        question: trimmed,
        conversation_id: activeConvId ?? undefined,
        transmission_consent: true,
      });
      if (res.conversation_id) {
        setActiveConvId(res.conversation_id);
      }

      const fallbackCitations =
        res.citations ??
        (res.claims ? res.claims.flatMap((c) => c.citations) : []);

      const assistantMsg: ConversationMessageDTO = {
        id: res.message_id || res.query_id || `assistant-${Date.now()}`,
        role: "assistant",
        content: res.answer_text,
        insufficient_evidence: res.insufficient_evidence,
        citations: fallbackCitations,
        usage: res.usage ?? null,
        latency_ms: res.latency_ms,
        created_at: new Date().toISOString(),
      };
      setMessages((prev) => [...prev, assistantMsg]);
      void loadConversations();
    } catch (err) {
      setError(formatErrorMessage(err));
      setMessages((prev) => prev.filter((m) => m.id !== optimisticUser.id));
      setQuestionDraft(trimmed);
    } finally {
      setAsking(false);
    }
  }

  function requestWithConsent(action: PendingAction) {
    if (!requireConsent || sessionConsentGranted) {
      if (action.kind === "summary") {
        void executeSummary(action.detailLevel);
      } else {
        void executeAsk(action.question);
      }
      return;
    }
    setPendingAction(action);
  }

  function handleQuestionSubmit(e: FormEvent) {
    e.preventDefault();
    if (!questionDraft.trim() || asking) return;
    requestWithConsent({ kind: "ask", question: questionDraft.trim() });
  }

  function handleQuestionKeyDown(e: KeyboardEvent<HTMLTextAreaElement>) {
    if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
      e.preventDefault();
      if (questionDraft.trim() && !asking) {
        requestWithConsent({ kind: "ask", question: questionDraft.trim() });
      }
    }
  }

  const selectedDoc = docs.find((d) => d.id === selectedDocId) ?? null;
  const summaryCitations = activeSummary ? normalizeCitations(activeSummary) : [];

  return (
    <div className="stack-md">
      <div className="page-header">
        <div>
          <h1>Document Intelligence</h1>
          <p className="page-subtitle">
            Generate structured Grok summaries and run citation-grounded conversational Q&amp;A.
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
              onChange={(e) => setSelectedDocId(e.target.value)}
              disabled={docs.length === 0}
              style={{ minWidth: "250px" }}
            >
              {docs.length === 0 ? (
                <option value="">No documents available</option>
              ) : (
                docs.map((d) => (
                  <option key={d.id} value={d.id}>
                    {d.filename} ({d.ingestion_status})
                  </option>
                ))
              )}
            </select>
          </div>
          {selectedDoc ? <StatusBadge value={selectedDoc.ingestion_status} /> : null}
        </div>
      </div>

      {error ? (
        <div role="alert" className="alert alert-danger">
          {error}
        </div>
      ) : null}

      {!activeWorkspace || !selectedDocId ? (
        <div className="empty-state">
          Upload and select an indexed document to run Grok summarization or Q&amp;A.
        </div>
      ) : (
        <>
          <div className="tablist" role="tablist" aria-label="Document Intelligence modes">
            <button
              type="button"
              role="tab"
              aria-selected={activeTab === "summary"}
              className="tab-btn"
              onClick={() => setActiveTab("summary")}
            >
              Structured Summary
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={activeTab === "qa"}
              className="tab-btn"
              onClick={() => setActiveTab("qa")}
            >
              Conversational Q&amp;A
            </button>
          </div>

          {activeTab === "summary" ? (
            <div className="stack-md">
              <section className="card">
                <div
                  style={{
                    display: "flex",
                    flexWrap: "wrap",
                    alignItems: "flex-end",
                    justifyContent: "space-between",
                    gap: "0.85rem",
                  }}
                >
                  <div style={{ display: "flex", flexWrap: "wrap", gap: "0.85rem", alignItems: "flex-end" }}>
                    <div className="field">
                      <label htmlFor={detailLevelId}>Detail Level</label>
                      <select
                        id={detailLevelId}
                        className="select"
                        value={detailLevel}
                        onChange={(e) =>
                          setDetailLevel(e.target.value as SummaryDetailLevel)
                        }
                      >
                        <option value="brief">Brief (Executive Overview)</option>
                        <option value="standard">Standard (Balanced)</option>
                        <option value="detailed">Detailed (Exhaustive)</option>
                      </select>
                    </div>

                    {savedSummaries.length > 0 ? (
                      <div className="field">
                        <label htmlFor={savedSummaryId}>Saved Versions</label>
                        <select
                          id={savedSummaryId}
                          className="select"
                          value={activeSummary?.summary_id || activeSummary?.id || ""}
                          onChange={(e) => {
                            const found = savedSummaries.find(
                              (s) => (s.summary_id || s.id) === e.target.value
                            );
                            if (found) setActiveSummary(found);
                          }}
                        >
                          {savedSummaries.map((s) => {
                            const sid = s.summary_id || s.id;
                            return (
                              <option key={sid} value={sid}>
                                {s.detail_level || "standard"} · {formatDateTime(s.created_at)}
                              </option>
                            );
                          })}
                        </select>
                      </div>
                    ) : null}
                  </div>

                  <button
                    type="button"
                    className="btn btn-primary"
                    disabled={generatingSummary}
                    onClick={() =>
                      requestWithConsent({ kind: "summary", detailLevel })
                    }
                  >
                    {activeSummary ? (
                      <RefreshCw size={15} aria-hidden="true" />
                    ) : (
                      <Sparkles size={15} aria-hidden="true" />
                    )}
                    <span>
                      {generatingSummary
                        ? "Generating with Grok..."
                        : activeSummary
                        ? "Regenerate Summary"
                        : "Generate Summary"}
                    </span>
                  </button>
                </div>
              </section>

              {!activeSummary ? (
                <div className="empty-state">
                  No summary generated for <strong>{selectedDoc?.filename}</strong> yet. Select a
                  detail level and click <strong>Generate Summary</strong>.
                </div>
              ) : (
                <div className="stack-md">
                  {activeSummary.insufficient_evidence ? (
                    <div role="status" className="alert alert-warning">
                      <AlertTriangle size={18} aria-hidden="true" />
                      <span>
                        Insufficient verifiable evidence found for parts of this document. Review
                        cited excerpts directly.
                      </span>
                    </div>
                  ) : null}

                  <section className="card stack-sm">
                    <div className="card-header" style={{ marginBottom: 0 }}>
                      <h2 className="card-title">Executive Summary</h2>
                      {activeSummary.usage ? (
                        <span className="badge badge-neutral">
                          {activeSummary.usage.model || "grok"} ·{" "}
                          {(activeSummary.usage.total_tokens ?? 0).toLocaleString()} tokens ·{" "}
                          {formatCostUsd(activeSummary.usage.estimated_cost_usd ?? 0)}
                        </span>
                      ) : null}
                    </div>
                    <p style={{ margin: 0, whiteSpace: "pre-wrap" }}>
                      {activeSummary.executive_summary ||
                        activeSummary.summary_text ||
                        "No executive summary text returned."}
                    </p>
                  </section>

                  {activeSummary.section_summaries &&
                  activeSummary.section_summaries.length > 0 ? (
                    <section className="card stack-sm">
                      <h2 className="card-title">Section Breakdown</h2>
                      {activeSummary.section_summaries.map((sec, idx) => {
                        const pageLabel =
                          sec.page_range ||
                          (sec.page_start
                            ? sec.page_end && sec.page_end !== sec.page_start
                              ? `${sec.page_start}-${sec.page_end}`
                              : `${sec.page_start}`
                            : null);
                        return (
                          <div
                            key={`${sec.title}-${idx}`}
                            style={{
                              padding: "0.75rem",
                              border: "1px solid var(--border-subtle)",
                              borderRadius: "var(--radius-sm)",
                            }}
                          >
                            <div style={{ fontWeight: 600, marginBottom: "0.25rem" }}>
                              {sec.title}
                              {pageLabel ? (
                                <span className="field-hint" style={{ marginInlineStart: "0.5rem" }}>
                                  (Pages {pageLabel})
                                </span>
                              ) : null}
                            </div>
                            <div style={{ fontSize: "0.9rem", whiteSpace: "pre-wrap" }}>
                              {sec.summary || sec.content || ""}
                            </div>
                            {sec.citations && sec.citations.length > 0 ? (
                              <div className="citation-list">
                                {sec.citations.map((cit, cIdx) => (
                                  <CitationChip
                                    key={cit.citation_id || cIdx}
                                    citation={cit}
                                    onOpenViewer={onOpenViewer}
                                  />
                                ))}
                              </div>
                            ) : null}
                          </div>
                        );
                      })}
                    </section>
                  ) : null}

                  <div className="grid-2">
                    <section className="card stack-sm">
                      <h2 className="card-title">Key Findings</h2>
                      {activeSummary.key_findings && activeSummary.key_findings.length > 0 ? (
                        <ul style={{ margin: 0, paddingInlineStart: "1.2rem" }}>
                          {activeSummary.key_findings.map((item, idx) => (
                            <li key={idx} style={{ marginBottom: "0.4rem" }}>
                              {typeof item === "string"
                                ? item
                                : item.finding || item.text || ""}
                            </li>
                          ))}
                        </ul>
                      ) : (
                        <span className="field-hint">None extracted.</span>
                      )}
                    </section>

                    <section className="card stack-sm">
                      <h2 className="card-title">Conclusions &amp; Action Items</h2>
                      {activeSummary.action_items && activeSummary.action_items.length > 0 ? (
                        <>
                          <div style={{ fontWeight: 600, fontSize: "0.84rem" }}>Action Items</div>
                          <ul style={{ margin: 0, paddingInlineStart: "1.2rem" }}>
                            {activeSummary.action_items.map((a, idx) => {
                              const due = typeof a === "string" ? null : a.deadline || a.due_date;
                              return (
                                <li key={idx}>
                                  {typeof a === "string"
                                    ? a
                                    : `${a.action || a.text || ""}${a.owner ? ` (${a.owner})` : ""}${
                                        due ? ` · Due ${due}` : ""
                                      }`}
                                </li>
                              );
                            })}
                          </ul>
                        </>
                      ) : null}
                      {activeSummary.conclusions && activeSummary.conclusions.length > 0 ? (
                        <>
                          <div style={{ fontWeight: 600, fontSize: "0.84rem" }}>Conclusions</div>
                          <ul style={{ margin: 0, paddingInlineStart: "1.2rem" }}>
                            {activeSummary.conclusions.map((c, idx) => (
                              <li key={idx}>
                                {typeof c === "string"
                                  ? c
                                  : c.conclusion || c.text || ""}
                              </li>
                            ))}
                          </ul>
                        </>
                      ) : (
                        <span className="field-hint">No conclusions listed.</span>
                      )}
                    </section>
                  </div>

                  <div className="grid-2">
                    <section className="card stack-sm">
                      <h2 className="card-title">Important Dates &amp; Figures</h2>
                      {activeSummary.important_dates &&
                      activeSummary.important_dates.length > 0 ? (
                        <div>
                          <div style={{ fontWeight: 600, fontSize: "0.84rem" }}>Dates</div>
                          <ul style={{ margin: "0.25rem 0 0.65rem", paddingInlineStart: "1.2rem" }}>
                            {activeSummary.important_dates.map((d, idx) => (
                              <li key={idx}>
                                <strong>{d.date}:</strong> {d.description || d.event || ""}
                              </li>
                            ))}
                          </ul>
                        </div>
                      ) : null}
                      {activeSummary.important_figures &&
                      activeSummary.important_figures.length > 0 ? (
                        <div>
                          <div style={{ fontWeight: 600, fontSize: "0.84rem" }}>Figures</div>
                          <ul style={{ margin: "0.25rem 0 0", paddingInlineStart: "1.2rem" }}>
                            {activeSummary.important_figures.map((f, idx) => (
                              <li key={idx}>
                                <strong>{f.label}:</strong> {f.value}
                                {f.unit ? ` ${f.unit}` : ""}
                                {f.context ? ` — ${f.context}` : ""}
                              </li>
                            ))}
                          </ul>
                        </div>
                      ) : (
                        <span className="field-hint">No key figures extracted.</span>
                      )}
                    </section>

                    <section className="card stack-sm">
                      <h2 className="card-title">Entities</h2>
                      {activeSummary.entities && activeSummary.entities.length > 0 ? (
                        <div style={{ display: "flex", flexWrap: "wrap", gap: "0.4rem" }}>
                          {activeSummary.entities.map((ent, idx) => (
                            <span key={idx} className="badge badge-neutral">
                              {typeof ent === "string"
                                ? ent
                                : `${ent.name}${ent.entity_type ? ` (${ent.entity_type})` : ""}`}
                            </span>
                          ))}
                        </div>
                      ) : (
                        <span className="field-hint">No entities listed.</span>
                      )}
                    </section>
                  </div>

                  <section className="card stack-sm">
                    <h2 className="card-title">
                      Verified Source Citations ({summaryCitations.length})
                    </h2>
                    {summaryCitations.length === 0 ? (
                      <span className="field-hint">No source citations attached.</span>
                    ) : (
                      <div className="citation-list">
                        {summaryCitations.map((cit, idx) => (
                          <CitationChip
                            key={cit.citation_id || idx}
                            citation={cit}
                            onOpenViewer={onOpenViewer}
                          />
                        ))}
                      </div>
                    )}
                  </section>
                </div>
              )}
            </div>
          ) : (
            /* Tab 2: Conversational Q&A */
            <div className="qa-layout">
              <aside className="card stack-sm" aria-label="Conversation history">
                <button
                  type="button"
                  className="btn btn-primary"
                  onClick={() => {
                    setActiveConvId(null);
                    setMessages([]);
                  }}
                >
                  <MessageSquarePlus size={15} aria-hidden="true" />
                  <span>New Conversation</span>
                </button>

                <div style={{ fontSize: "0.8rem", fontWeight: 600, color: "var(--text-muted)" }}>
                  Saved Conversations ({conversations.length})
                </div>

                {conversations.length === 0 ? (
                  <div className="field-hint">No past conversations yet.</div>
                ) : (
                  <div className="stack-sm" style={{ maxHeight: "440px", overflowY: "auto" }}>
                    {conversations.map((conv) => (
                      <button
                        key={conv.id}
                        type="button"
                        className={`page-nav-item${conv.id === activeConvId ? " active" : ""}`}
                        onClick={() => void selectConversation(conv.id)}
                      >
                        <div style={{ fontWeight: 600 }}>
                          {conv.title || "Document Q&A"}
                        </div>
                        <div className="field-hint">
                          {formatDateTime(conv.updated_at)}
                        </div>
                      </button>
                    ))}
                  </div>
                )}
              </aside>

              <section className="card stack-md">
                <div className="chat-messages" aria-live="polite">
                  {messages.length === 0 ? (
                    <div className="empty-state">
                      Ask a question about <strong>{selectedDoc?.filename}</strong>. All claims
                      will be verified locally with clickable page citations.
                    </div>
                  ) : (
                    messages.map((msg) => (
                      <div key={msg.id} className={`chat-bubble ${msg.role}`}>
                        {msg.insufficient_evidence ? (
                          <div
                            className="alert alert-warning"
                            style={{ marginBottom: "0.5rem", padding: "0.45rem 0.65rem" }}
                          >
                            <AlertTriangle size={15} aria-hidden="true" />
                            <span>
                              Insufficient evidence in the selected document to fully answer this
                              question.
                            </span>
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

                        {msg.role === "assistant" && (msg.usage || msg.latency_ms) ? (
                          <div className="field-hint" style={{ marginTop: "0.45rem" }}>
                            {msg.latency_ms ? `${msg.latency_ms} ms` : ""}
                            {msg.usage
                              ? ` · ${msg.usage.total_tokens.toLocaleString()} tokens · ${formatCostUsd(
                                  msg.usage.estimated_cost_usd
                                )}`
                              : ""}
                          </div>
                        ) : null}
                      </div>
                    ))
                  )}
                </div>

                <form onSubmit={handleQuestionSubmit} className="stack-sm">
                  <div className="field">
                    <label htmlFor={questionInputId}>Ask a question about this document</label>
                    <textarea
                      id={questionInputId}
                      className="textarea"
                      value={questionDraft}
                      onChange={(e) => setQuestionDraft(e.target.value)}
                      onKeyDown={handleQuestionKeyDown}
                      placeholder="e.g. What are the termination notice requirements and penalty amounts?"
                      disabled={asking}
                    />
                  </div>
                  <div style={{ display: "flex", justifyContent: "flex-end" }}>
                    <button
                      type="submit"
                      className="btn btn-primary"
                      disabled={!questionDraft.trim() || asking}
                    >
                      <Send size={14} aria-hidden="true" />
                      <span>{asking ? "Querying Grok..." : "Ask Question"}</span>
                    </button>
                  </div>
                </form>
              </section>
            </div>
          )}
        </>
      )}

      <ConsentDialog
        open={pendingAction !== null}
        actionLabel={
          pendingAction?.kind === "summary"
            ? `Document Summarization (${pendingAction.detailLevel})`
            : "Document Q&A"
        }
        documentNames={selectedDoc ? [selectedDoc.filename] : []}
        onCancel={() => setPendingAction(null)}
        onConfirm={(remember) => {
          const action = pendingAction;
          setPendingAction(null);
          if (remember) onGrantSessionConsent();
          if (!action) return;
          if (action.kind === "summary") {
            void executeSummary(action.detailLevel);
          } else {
            void executeAsk(action.question);
          }
        }}
      />
    </div>
  );
}
