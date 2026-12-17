export type IngestionStatus =
  | "PENDING"
  | "PROCESSING"
  | "INDEXED"
  | "PARTIAL_SUCCESS"
  | "FAILED";

export type AllowedExtension =
  | "pdf"
  | "docx"
  | "xlsx"
  | "csv"
  | "txt"
  | "png"
  | "jpg"
  | "jpeg"
  | "tiff";

export type ExtractionMethod =
  | "PYMUPDF"
  | "DOCLING"
  | "PADDLEOCR"
  | "OPENPYXL"
  | "CSV_TEXT"
  | "HYBRID";

export type JobType = "INGESTION" | "SUMMARIZATION" | "CONFLICT_SCAN" | "EVALUATION";

export type JobStatus =
  | "QUEUED"
  | "RUNNING"
  | "PARTIAL_SUCCESS"
  | "COMPLETED"
  | "FAILED"
  | "CANCELLED";

export type JobStage =
  | "QUEUED"
  | "UPLOADED"
  | "PARSING"
  | "OCR"
  | "EVIDENCE_EXTRACTION"
  | "INDEXING"
  | "SUMMARIZING"
  | "VERIFYING"
  | "DONE";

export type VerificationStatus =
  | "VERIFIED"
  | "PARTIALLY_SUPPORTED"
  | "UNSUPPORTED"
  | "CONFLICTING";

export type ConflictSeverity = "CRITICAL" | "HIGH" | "MEDIUM" | "LOW";

export type ConflictStatus = "OPEN" | "ACKNOWLEDGED" | "RESOLVED_EXPLAINED";

export type SummaryDetailLevel = "brief" | "standard" | "detailed";

export interface ErrorDetailDTO {
  field: string;
  issue: string;
  [key: string]: unknown;
}

export interface ErrorResponseEnvelope {
  error: {
    code: string;
    message: string;
    details?: ErrorDetailDTO[] | null;
    request_id: string;
    timestamp: string;
  };
}

export interface HealthResponse {
  status: "ok";
  service: string;
  version: string;
  integrity_mode: string;
  timestamp: string;
}

export interface ReadinessResponse {
  status: "ready" | "degraded";
  checks: {
    database: { status: string; detail?: string | null };
    storage: { status: string; detail?: string | null };
  };
  timestamp: string;
}

export interface WorkspaceConfigDTO {
  llm_model?: string | null;
  embedding_model?: string | null;
  ocr_mode?: "auto" | "always" | "never";
  chunk_size_tokens?: number | null;
  chunk_overlap_tokens?: number | null;
}

export interface WorkspaceResponse {
  id: string;
  name: string;
  description: string | null;
  status: "ACTIVE" | "ARCHIVED";
  config: Record<string, unknown>;
  created_at: string;
  updated_at: string;
  document_count?: number;
  total_pages?: number;
}

export interface WorkspaceListResponse {
  workspaces: WorkspaceResponse[];
}

export interface CreateWorkspaceRequest {
  name: string;
  description?: string | null;
  config?: WorkspaceConfigDTO;
}

export interface FailedOrSkippedItemDTO {
  page_number: number;
  sheet_name: string | null;
  status: "SKIPPED" | "FAILED";
  error_reason: string | null;
}

export interface DocumentCoverageItemDTO {
  document_id: string;
  filename: string;
  total_pages: number;
  covered_pages: number;
  failed_pages: number;
  coverage_percentage: number;
  failed_or_skipped_items: FailedOrSkippedItemDTO[];
}

export interface WorkspaceCoverageResponse {
  workspace_id: string;
  total_documents: number;
  total_pages: number;
  indexed_pages: number;
  ocr_applied_pages: number;
  skipped_pages: number;
  failed_pages: number;
  coverage_percentage: number;
  documents: DocumentCoverageItemDTO[];
}

export interface UploadedDocumentItemDTO {
  document_id: string;
  filename: string;
  mime_type: string;
  file_size_bytes: number;
  sha256_checksum: string;
  ingestion_status: IngestionStatus;
  job_id: string;
}

export interface UploadDocumentsResponse {
  workspace_id: string;
  documents: UploadedDocumentItemDTO[];
}

export interface DocumentLibraryItem {
  id: string;
  workspace_id: string;
  filename: string;
  mime_type: string;
  file_extension: AllowedExtension;
  file_size_bytes: number;
  sha256_checksum?: string;
  is_duplicate?: boolean;
  page_count: number;
  ingestion_status: IngestionStatus;
  error_message?: string | null;
  metadata?: Record<string, unknown>;
  created_at: string;
  updated_at: string;
}

export interface DocumentLibraryResponse {
  items: DocumentLibraryItem[];
  total: number;
}

export interface DocumentPageSummaryDTO {
  page_id: string;
  page_number: number;
  sheet_name: string | null;
  extraction_method: ExtractionMethod;
  width: number | null;
  height: number | null;
  rendered_image_url: string | null;
  ocr_confidence: number | null;
  element_count: number;
}

export interface DocumentDetailResponse {
  id: string;
  workspace_id: string;
  filename: string;
  mime_type: string;
  file_extension: AllowedExtension;
  file_size_bytes: number;
  sha256_checksum: string;
  page_count: number;
  ingestion_status: IngestionStatus;
  metadata: Record<string, unknown>;
  pages: DocumentPageSummaryDTO[];
  created_at: string;
  updated_at: string;
}

export interface BoundingBoxDTO {
  x0: number;
  y0: number;
  x1: number;
  y1: number;
  unit?: "pt" | "px";
}

export interface SpreadsheetRefDTO {
  sheet_name?: string;
  row_index?: number;
  column_index?: number;
  cell_range?: string;
  cell_ref?: string;
  column_header?: string | null;
  formula?: string | null;
}

export interface PageElementDTO {
  id?: string;
  element_id?: string;
  element_type: string;
  order_index?: number;
  text_content?: string;
  content?: string;
  bbox?: BoundingBoxDTO | null;
  spreadsheet_ref?: SpreadsheetRefDTO | null;
  table_data?: unknown;
  metadata?: Record<string, unknown>;
}

export interface DocumentPageDetailResponse {
  page_id?: string;
  document_id?: string;
  page_number: number;
  sheet_name: string | null;
  extraction_method?: ExtractionMethod;
  raw_text: string;
  rendered_image_url: string | null;
  ocr_confidence: number | null;
  width?: number | null;
  height?: number | null;
  elements: PageElementDTO[];
}

export interface DocumentSearchMatchDTO {
  page_number: number;
  sheet_name: string | null;
  element_id: string | null;
  snippet: string;
}

export interface DocumentSearchResponse {
  document_id: string;
  query: string;
  matches: DocumentSearchMatchDTO[];
}

export interface DeleteDocumentResponse {
  document_id: string;
  local_deleted: boolean;
  remote_files_deleted: string[];
  remote_files_failed: Array<Record<string, unknown>>;
}

export interface RemoteFilesCleanupResponse {
  document_id?: string;
  remote_files_deleted: string[];
  remote_files_failed: Array<Record<string, unknown>>;
}

export interface ProcessingJobStatusResponse {
  id: string;
  workspace_id: string;
  document_id: string | null;
  job_type: JobType;
  status: JobStatus;
  current_stage: JobStage;
  progress_percent: number;
  total_units: number;
  processed_units: number;
  failed_units: number;
  error_details: Record<string, unknown> | null;
  started_at: string | null;
  completed_at: string | null;
  created_at: string;
}

export interface JobListResponse {
  jobs: ProcessingJobStatusResponse[];
}

export interface CancelJobResponse {
  job_id: string;
  status: JobStatus | string;
  cancelled: boolean;
}

export interface VerifiedCitationDTO {
  citation_id?: string;
  document_id: string;
  filename?: string;
  document_name?: string;
  page_number: number | null;
  sheet_name?: string | null;
  cell_ref?: string | null;
  element_id?: string | null;
  evidence_id?: string | null;
  quoted_text: string;
  verification_status?: VerificationStatus;
  location_metadata?: Record<string, unknown>;
}

export interface AIUsageSummaryDTO {
  model?: string | null;
  input_tokens?: number;
  output_tokens?: number;
  prompt_tokens?: number;
  completion_tokens?: number;
  cached_tokens?: number;
  reasoning_tokens?: number;
  total_tokens: number;
  estimated_cost_usd: number;
  latency_ms?: number;
}

export interface UsageTotalsDTO {
  total_requests: number;
  total_input_tokens: number;
  total_cached_tokens: number;
  total_output_tokens: number;
  total_reasoning_tokens?: number;
  total_tokens: number;
  total_estimated_cost_usd: number;
}

export interface SummarySectionDTO {
  title: string;
  summary: string;
  content?: string;
  document_id?: string | null;
  page_start?: number | null;
  page_end?: number | null;
  page_range?: string | null;
  citations?: VerifiedCitationDTO[];
}

export interface SummaryImportantDateDTO {
  date: string;
  event?: string;
  description?: string;
  citations?: VerifiedCitationDTO[];
}

export interface SummaryImportantFigureDTO {
  label: string;
  value: string;
  unit?: string | null;
  context?: string | null;
  citations?: VerifiedCitationDTO[];
}

export interface SummaryEntityDTO {
  name: string;
  entity_type?: string;
  role_or_context?: string;
}

export interface GenerateSummaryRequest {
  workspace_id: string;
  document_id?: string | null;
  document_ids?: string[] | null;
  detail_level?: SummaryDetailLevel;
  transmission_consent: boolean;
  title?: string;
}

export interface SummaryDetailResponse {
  id: string;
  summary_id?: string;
  workspace_id: string;
  document_id?: string | null;
  document_ids?: string[];
  detail_level?: SummaryDetailLevel;
  title?: string;
  summary_text?: string;
  executive_summary?: string;
  section_summaries?: SummarySectionDTO[];
  key_findings?: Array<string | { finding?: string; text?: string; citations?: VerifiedCitationDTO[] }>;
  important_dates?: SummaryImportantDateDTO[];
  important_figures?: SummaryImportantFigureDTO[];
  entities?: Array<string | SummaryEntityDTO>;
  action_items?: Array<
    string | { action?: string; text?: string; owner?: string | null; deadline?: string | null; due_date?: string | null; citations?: VerifiedCitationDTO[] }
  >;
  conclusions?: Array<string | { conclusion?: string; text?: string; citations?: VerifiedCitationDTO[] }>;
  citations?: VerifiedCitationDTO[];
  insufficient_evidence?: boolean;
  usage?: AIUsageSummaryDTO | null;
  created_at: string;
}

export interface SummaryListResponse {
  summaries: SummaryDetailResponse[];
}

export interface AskQuestionRequest {
  workspace_id: string;
  document_ids?: string[] | null;
  question: string;
  conversation_id?: string | null;
  transmission_consent: boolean;
}

export interface AskQuestionResponse {
  conversation_id?: string;
  message_id?: string;
  query_id?: string;
  workspace_id?: string;
  question?: string;
  answer_text: string;
  insufficient_evidence: boolean;
  citations?: VerifiedCitationDTO[];
  claims?: Array<{
    claim_id: string;
    claim_text: string;
    verification_status: VerificationStatus;
    confidence: number;
    citations: VerifiedCitationDTO[];
  }>;
  usage?: AIUsageSummaryDTO | null;
  latency_ms: number;
}

export interface ConversationSummaryDTO {
  id: string;
  workspace_id: string;
  title?: string | null;
  document_ids?: string[];
  message_count?: number;
  created_at: string;
  updated_at: string;
}

export interface ConversationMessageDTO {
  id: string;
  role: "user" | "assistant";
  content: string;
  insufficient_evidence?: boolean;
  citations?: VerifiedCitationDTO[];
  usage?: AIUsageSummaryDTO | null;
  latency_ms?: number | null;
  created_at: string;
}

export interface ConversationDetailResponse {
  id: string;
  workspace_id: string;
  title?: string | null;
  document_ids?: string[];
  messages: ConversationMessageDTO[];
  created_at: string;
  updated_at: string;
}

export interface ConversationListResponse {
  conversations: ConversationSummaryDTO[];
}

export interface CompareDocumentsRequest {
  document_ids: string[];
  focus_topic?: string | null;
  transmission_consent: boolean;
}

export interface ComparisonItemDTO {
  dimension?: string;
  topic?: string;
  summary: string;
  per_document?: Array<{
    document_id: string;
    filename: string;
    position?: string;
    stance_or_value?: string;
    page_number?: number | null;
    citations?: VerifiedCitationDTO[];
  }>;
  citations?: VerifiedCitationDTO[];
}

export interface NumericalComparisonEntryDTO {
  document_id: string;
  filename: string;
  value: string;
  unit?: string | null;
  period?: string | null;
  page_number?: number | null;
  citations?: VerifiedCitationDTO[];
}

export interface NumericalComparisonDTO {
  metric: string;
  variance_note?: string;
  entries: NumericalComparisonEntryDTO[];
  values?: NumericalComparisonEntryDTO[];
}

export interface ContradictionSourceSide {
  document_id?: string;
  filename?: string;
  page_number?: number | null;
  sheet_name?: string | null;
  cell_ref?: string | null;
  quoted_text?: string;
  claim_summary?: string;
  claim_or_value?: string;
  verification_status?: VerificationStatus;
  citation?: VerifiedCitationDTO | null;
}

export interface ContradictionItemDTO {
  id?: string;
  conflict_type: string;
  severity: ConflictSeverity;
  topic?: string;
  description: string;
  detection_method?: string;
  resolution_status?: ConflictStatus;
  source_a?: ContradictionSourceSide;
  source_b?: ContradictionSourceSide;
  evidence_a?: EvidenceRecordDTO;
  evidence_b?: EvidenceRecordDTO;
}

export interface CommonThemeItemDTO {
  theme: string;
  summary?: string;
  citations?: VerifiedCitationDTO[];
}

export interface CompareDocumentsResponse {
  workspace_id?: string;
  document_ids?: string[];
  common_themes: Array<string | CommonThemeItemDTO>;
  comparisons: ComparisonItemDTO[];
  important_dates: SummaryImportantDateDTO[];
  numerical_comparisons: NumericalComparisonDTO[];
  contradictions: ContradictionItemDTO[];
  insufficient_evidence: boolean;
  usage?: AIUsageSummaryDTO | null;
}

export interface EvidenceRecordDTO {
  evidence_id: string;
  workspace_id: string;
  document_id: string;
  page_number: number;
  element_id: string;
  element_type: string;
  subject: string;
  predicate: string;
  value: string;
  unit: string | null;
  reporting_period: string | null;
  exact_source_text: string;
  extraction_confidence: number;
  metadata: Record<string, unknown>;
}

export interface ConflictRecordDTO {
  id: string;
  conflict_type: string;
  detection_method: string;
  severity: ConflictSeverity;
  description: string;
  resolution_status: ConflictStatus;
  evidence_a: EvidenceRecordDTO;
  evidence_b: EvidenceRecordDTO;
  metadata: Record<string, unknown>;
  created_at?: string;
}

export interface WorkspaceConflictsResponse {
  workspace_id: string;
  total: number;
  conflicts: ConflictRecordDTO[];
}

export interface AppSettingsResponse {
  api_key_configured: boolean;
  api_key_last4: string | null;
  credential_backend: string;
  selected_model: string;
  available_models: string[];
  storage_path: string;
  database_path: string;
  execution_mode: string;
  require_transmission_consent: boolean;
  auto_delete_remote_files: boolean;
  usage_summary: UsageTotalsDTO;
}

export interface UpdateSettingsRequest {
  selected_model?: string;
  storage_path?: string;
  require_transmission_consent?: boolean;
  auto_delete_remote_files?: boolean;
  api_key?: string;
  clear_api_key?: boolean;
}

export interface TestGrokConnectionRequest {
  api_key?: string;
  model?: string;
}

export interface TestGrokConnectionResponse {
  ok: boolean;
  model: string;
  latency_ms: number;
  message: string;
}

export interface ViewerNavigationTarget {
  documentId: string;
  pageNumber?: number;
  highlightText?: string;
}

export type AppScreen =
  | "dashboard"
  | "library"
  | "viewer"
  | "intelligence"
  | "workspace"
  | "settings";

export interface DesktopBridge {
  apiBaseUrl: string;
  ipcToken: string;
  desktopPlatform: string;
  appDataDir?: string;
  getConfig?: () => Promise<{
    apiBaseUrl: string;
    ipcToken: string;
    desktopPlatform: string;
    appDataDir?: string;
  }>;
  openExternalUrl?: (url: string) => Promise<boolean>;
}

declare global {
  interface Window {
    desktopBridge?: DesktopBridge;
  }
}
