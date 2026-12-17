import type {
  AppSettingsResponse,
  AskQuestionRequest,
  AskQuestionResponse,
  CancelJobResponse,
  CompareDocumentsRequest,
  CompareDocumentsResponse,
  ConversationDetailResponse,
  ConversationListResponse,
  CreateWorkspaceRequest,
  DeleteDocumentResponse,
  DocumentDetailResponse,
  DocumentLibraryResponse,
  DocumentPageDetailResponse,
  DocumentSearchResponse,
  ErrorResponseEnvelope,
  GenerateSummaryRequest,
  HealthResponse,
  JobListResponse,
  ProcessingJobStatusResponse,
  ReadinessResponse,
  RemoteFilesCleanupResponse,
  SummaryDetailResponse,
  SummaryListResponse,
  TestGrokConnectionRequest,
  TestGrokConnectionResponse,
  UpdateSettingsRequest,
  UploadDocumentsResponse,
  WorkspaceConflictsResponse,
  WorkspaceCoverageResponse,
  WorkspaceListResponse,
  WorkspaceResponse,
} from "../types/api";

export class ApiError extends Error {
  public readonly status: number;
  public readonly code: string;
  public readonly details?: Array<{ field: string; issue: string }> | null;
  public readonly requestId?: string;

  constructor(
    status: number,
    code: string,
    message: string,
    details?: Array<{ field: string; issue: string }> | null,
    requestId?: string
  ) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.details = details;
    this.requestId = requestId;
  }
}

export function getRuntimeConfig(): {
  apiBaseUrl: string;
  ipcToken: string;
  isDesktop: boolean;
  desktopPlatform: string;
  appDataDir: string;
} {
  const bridge = typeof window !== "undefined" ? window.desktopBridge : undefined;
  const rawBase =
    bridge?.apiBaseUrl ||
    import.meta.env.VITE_API_BASE_URL ||
    "http://127.0.0.1:8000/api/v1";
  const apiBaseUrl = rawBase.replace(/\/+$/, "");
  return {
    apiBaseUrl,
    ipcToken: bridge?.ipcToken || "",
    isDesktop: Boolean(bridge && bridge.ipcToken),
    desktopPlatform: bridge?.desktopPlatform || "web",
    appDataDir: bridge?.appDataDir || "",
  };
}

export function getApiOrigin(): string {
  const { apiBaseUrl } = getRuntimeConfig();
  try {
    return new URL(apiBaseUrl).origin;
  } catch {
    return "http://127.0.0.1:8000";
  }
}

export function buildAssetUrl(pathOrUrl: string | null | undefined): string {
  if (!pathOrUrl) return "";
  const { ipcToken } = getRuntimeConfig();
  const origin = getApiOrigin();
  const full = pathOrUrl.startsWith("http")
    ? pathOrUrl
    : `${origin}${pathOrUrl.startsWith("/") ? "" : "/"}${pathOrUrl}`;

  if (!ipcToken) return full;
  const sep = full.includes("?") ? "&" : "?";
  return `${full}${sep}token=${encodeURIComponent(ipcToken)}`;
}

async function requestJson<T>(
  path: string,
  init: RequestInit = {}
): Promise<T> {
  const { apiBaseUrl, ipcToken } = getRuntimeConfig();
  const url = `${apiBaseUrl}${path.startsWith("/") ? path : `/${path}`}`;

  const headers = new Headers(init.headers);
  if (!headers.has("Content-Type") && init.body && !(init.body instanceof FormData)) {
    headers.set("Content-Type", "application/json");
  }
  if (ipcToken) {
    headers.set("X-Desktop-Token", ipcToken);
  }

  let response: Response;
  try {
    response = await fetch(url, { ...init, headers });
  } catch (err) {
    throw new ApiError(
      0,
      "NETWORK_ERROR",
      err instanceof Error ? `Cannot reach local API (${err.message})` : "Cannot reach local API."
    );
  }

  if (!response.ok) {
    let parsed: ErrorResponseEnvelope | null = null;
    try {
      parsed = (await response.json()) as ErrorResponseEnvelope;
    } catch {
      parsed = null;
    }

    if (parsed && parsed.error) {
      throw new ApiError(
        response.status,
        parsed.error.code,
        parsed.error.message,
        parsed.error.details ?? null,
        parsed.error.request_id
      );
    }

    throw new ApiError(
      response.status,
      "HTTP_ERROR",
      `Request failed with status ${response.status} (${response.statusText || "Error"}).`
    );
  }

  if (response.status === 204) {
    return undefined as T;
  }

  return (await response.json()) as T;
}

function buildQuery(params: Record<string, string | number | boolean | undefined | null>): string {
  const qs = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v !== undefined && v !== null && v !== "") {
      qs.set(k, String(v));
    }
  }
  const encoded = qs.toString();
  return encoded ? `?${encoded}` : "";
}

export const apiClient = {
  getHealth(): Promise<HealthResponse> {
    return requestJson<HealthResponse>("/health");
  },

  getReady(): Promise<ReadinessResponse> {
    return requestJson<ReadinessResponse>("/ready");
  },

  listWorkspaces(): Promise<WorkspaceListResponse> {
    return requestJson<WorkspaceListResponse>("/workspaces");
  },

  createWorkspace(payload: CreateWorkspaceRequest): Promise<WorkspaceResponse> {
    return requestJson<WorkspaceResponse>("/workspaces", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  getWorkspaceCoverage(workspaceId: string): Promise<WorkspaceCoverageResponse> {
    return requestJson<WorkspaceCoverageResponse>(`/workspaces/${workspaceId}/coverage`);
  },

  uploadDocuments(
    workspaceId: string,
    files: File[],
    options: { forceOcr?: boolean; allowDuplicate?: boolean } = {},
    onProgress?: (percent: number) => void
  ): Promise<UploadDocumentsResponse> {
    const { apiBaseUrl, ipcToken } = getRuntimeConfig();
    const url = `${apiBaseUrl}/documents/upload`;
    const formData = new FormData();
    formData.append("workspace_id", workspaceId);
    formData.append("force_ocr", String(Boolean(options.forceOcr)));
    formData.append("allow_duplicate", String(Boolean(options.allowDuplicate)));
    for (const file of files) {
      formData.append("files", file);
    }

    return new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      xhr.open("POST", url, true);
      if (ipcToken) {
        xhr.setRequestHeader("X-Desktop-Token", ipcToken);
      }

      xhr.upload.onprogress = (event) => {
        if (event.lengthComputable && onProgress) {
          onProgress(Math.round((event.loaded / event.total) * 100));
        }
      };

      xhr.onload = () => {
        const raw = xhr.responseText || "";
        if (xhr.status >= 200 && xhr.status < 300) {
          try {
            resolve(JSON.parse(raw) as UploadDocumentsResponse);
          } catch {
            reject(new ApiError(xhr.status, "PARSE_ERROR", "Invalid JSON returned from upload API."));
          }
          return;
        }
        try {
          const errEnv = JSON.parse(raw) as ErrorResponseEnvelope;
          if (errEnv?.error) {
            reject(
              new ApiError(
                xhr.status,
                errEnv.error.code,
                errEnv.error.message,
                errEnv.error.details ?? null,
                errEnv.error.request_id
              )
            );
            return;
          }
        } catch {
          // fallback below
        }
        reject(new ApiError(xhr.status, "UPLOAD_FAILED", `Upload failed (${xhr.status}).`));
      };

      xhr.onerror = () => {
        reject(new ApiError(0, "NETWORK_ERROR", "Network error while uploading documents."));
      };

      xhr.send(formData);
    });
  },

  listDocuments(params: {
    workspace_id?: string;
    search?: string;
    status?: string;
    file_extension?: string;
    limit?: number;
    offset?: number;
  }): Promise<DocumentLibraryResponse> {
    return requestJson<DocumentLibraryResponse>(`/documents${buildQuery(params)}`);
  },

  getDocumentDetail(
    documentId: string,
    params: { include_pages?: boolean; page_offset?: number; page_limit?: number } = {}
  ): Promise<DocumentDetailResponse> {
    return requestJson<DocumentDetailResponse>(`/documents/${documentId}${buildQuery(params)}`);
  },

  getDocumentPage(documentId: string, pageNumber: number): Promise<DocumentPageDetailResponse> {
    return requestJson<DocumentPageDetailResponse>(
      `/documents/${documentId}/pages/${pageNumber}`
    );
  },

  searchDocument(documentId: string, query: string): Promise<DocumentSearchResponse> {
    return requestJson<DocumentSearchResponse>(
      `/documents/${documentId}/search${buildQuery({ q: query })}`
    );
  },

  deleteDocument(
    documentId: string,
    deleteRemoteFiles = false
  ): Promise<DeleteDocumentResponse> {
    return requestJson<DeleteDocumentResponse>(
      `/documents/${documentId}${buildQuery({ delete_remote_files: deleteRemoteFiles })}`,
      { method: "DELETE" }
    );
  },

  cleanupRemoteFiles(documentId: string): Promise<RemoteFilesCleanupResponse> {
    return requestJson<RemoteFilesCleanupResponse>(
      `/documents/${documentId}/remote-files/cleanup`,
      { method: "POST" }
    );
  },

  getDocumentContentUrl(documentId: string): string {
    return buildAssetUrl(`/api/v1/documents/${documentId}/content`);
  },

  getDocumentPageImageUrl(documentId: string, pageNumber: number): string {
    return buildAssetUrl(`/api/v1/documents/${documentId}/pages/${pageNumber}/image`);
  },

  listJobs(workspaceId?: string, limit = 25): Promise<JobListResponse> {
    return requestJson<JobListResponse>(
      `/jobs${buildQuery({ workspace_id: workspaceId, limit })}`
    );
  },

  getJob(jobId: string): Promise<ProcessingJobStatusResponse> {
    return requestJson<ProcessingJobStatusResponse>(`/jobs/${jobId}`);
  },

  cancelJob(jobId: string): Promise<CancelJobResponse> {
    return requestJson<CancelJobResponse>(`/jobs/${jobId}/cancel`, {
      method: "POST",
    });
  },

  generateSummary(payload: GenerateSummaryRequest): Promise<SummaryDetailResponse> {
    return requestJson<SummaryDetailResponse>("/summaries/generate", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  listSummaries(workspaceId: string, documentId?: string): Promise<SummaryListResponse> {
    return requestJson<SummaryListResponse>(
      `/summaries${buildQuery({ workspace_id: workspaceId, document_id: documentId })}`
    );
  },

  getSummary(summaryId: string): Promise<SummaryDetailResponse> {
    return requestJson<SummaryDetailResponse>(`/summaries/${summaryId}`);
  },

  askQuestion(payload: AskQuestionRequest): Promise<AskQuestionResponse> {
    return requestJson<AskQuestionResponse>("/questions/ask", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  listConversations(workspaceId: string): Promise<ConversationListResponse> {
    return requestJson<ConversationListResponse>(
      `/conversations${buildQuery({ workspace_id: workspaceId })}`
    );
  },

  getConversation(conversationId: string): Promise<ConversationDetailResponse> {
    return requestJson<ConversationDetailResponse>(`/conversations/${conversationId}`);
  },

  compareWorkspaceDocuments(
    workspaceId: string,
    payload: CompareDocumentsRequest
  ): Promise<CompareDocumentsResponse> {
    return requestJson<CompareDocumentsResponse>(`/workspaces/${workspaceId}/compare`, {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  listConflicts(
    workspaceId: string,
    params: { severity?: string; status?: string; limit?: number; offset?: number } = {}
  ): Promise<WorkspaceConflictsResponse> {
    return requestJson<WorkspaceConflictsResponse>(
      `/conflicts/${workspaceId}${buildQuery(params)}`
    );
  },

  getSettings(): Promise<AppSettingsResponse> {
    return requestJson<AppSettingsResponse>("/settings");
  },

  updateSettings(payload: UpdateSettingsRequest): Promise<AppSettingsResponse> {
    return requestJson<AppSettingsResponse>("/settings", {
      method: "PUT",
      body: JSON.stringify(payload),
    });
  },

  testGrokConnection(
    payload: TestGrokConnectionRequest = {}
  ): Promise<TestGrokConnectionResponse> {
    return requestJson<TestGrokConnectionResponse>("/settings/test-grok", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },
};
