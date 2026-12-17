import { useCallback, useEffect, useState } from "react";
import { apiClient, getRuntimeConfig } from "./api/client";
import { Sidebar } from "./components/Sidebar";
import { DashboardPage } from "./pages/DashboardPage";
import { DocumentViewerPage } from "./pages/DocumentViewerPage";
import { IntelligencePage } from "./pages/IntelligencePage";
import { LibraryPage } from "./pages/LibraryPage";
import { MultiDocWorkspacePage } from "./pages/MultiDocWorkspacePage";
import { SettingsPage } from "./pages/SettingsPage";
import type {
  AppScreen,
  AppSettingsResponse,
  ViewerNavigationTarget,
  WorkspaceResponse,
} from "./types/api";
import { formatErrorMessage } from "./utils/format";

const SCREEN_TITLES: Record<AppScreen, string> = {
  dashboard: "Dashboard | Document Intelligence",
  library: "Document Library | Document Intelligence",
  viewer: "Document Viewer | Document Intelligence",
  intelligence: "Document Intelligence | Document Intelligence",
  workspace: "Multi-Doc Workspace | Document Intelligence",
  settings: "Settings | Document Intelligence",
};

export function App() {
  const [activeScreen, setActiveScreen] = useState<AppScreen>("dashboard");
  const [workspaces, setWorkspaces] = useState<WorkspaceResponse[]>([]);
  const [activeWorkspaceId, setActiveWorkspaceId] = useState<string>("");
  const [backendHealthy, setBackendHealthy] = useState<boolean | null>(null);
  const [bootError, setBootError] = useState<string | null>(null);

  const [viewerTarget, setViewerTarget] = useState<ViewerNavigationTarget | null>(null);
  const [intelligenceDocId, setIntelligenceDocId] = useState<string | null>(null);

  const [requireConsent, setRequireConsent] = useState<boolean>(true);
  const [sessionConsentGranted, setSessionConsentGranted] = useState<boolean>(false);

  const runtime = getRuntimeConfig();

  useEffect(() => {
    document.title = SCREEN_TITLES[activeScreen];
  }, [activeScreen]);

  const loadWorkspaces = useCallback(async (preferredId?: string) => {
    try {
      const res = await apiClient.listWorkspaces();
      setWorkspaces(res.workspaces);
      setActiveWorkspaceId((prev) => {
        if (preferredId && res.workspaces.some((w) => w.id === preferredId)) {
          return preferredId;
        }
        if (prev && res.workspaces.some((w) => w.id === prev)) {
          return prev;
        }
        return res.workspaces[0]?.id ?? "";
      });
    } catch (err) {
      setBootError(formatErrorMessage(err));
    }
  }, []);

  useEffect(() => {
    let active = true;

    async function init() {
      try {
        await apiClient.getHealth();
        if (!active) return;
        setBackendHealthy(true);
        setBootError(null);
      } catch (err) {
        if (!active) return;
        setBackendHealthy(false);
        setBootError(formatErrorMessage(err));
      }

      await loadWorkspaces();

      try {
        const settingsRes = await apiClient.getSettings();
        if (active) {
          setRequireConsent(settingsRes.require_transmission_consent);
        }
      } catch {
        // Optional until settings endpoint is ready
      }
    }

    void init();

    const healthTimer = window.setInterval(() => {
      apiClient
        .getHealth()
        .then(() => {
          if (active) setBackendHealthy(true);
        })
        .catch(() => {
          if (active) setBackendHealthy(false);
        });
    }, 15000);

    return () => {
      active = false;
      window.clearInterval(healthTimer);
    };
  }, [loadWorkspaces]);

  const activeWorkspace =
    workspaces.find((w) => w.id === activeWorkspaceId) ?? workspaces[0] ?? null;

  function openViewer(target: ViewerNavigationTarget) {
    setViewerTarget({ ...target });
    setActiveScreen("viewer");
  }

  function openIntelligence(documentId: string) {
    setIntelligenceDocId(documentId);
    setActiveScreen("intelligence");
  }

  function handleSettingsUpdated(updated: AppSettingsResponse) {
    setRequireConsent(updated.require_transmission_consent);
  }

  return (
    <div className="app-shell">
      <a href="#main-content" className="visually-hidden">
        Skip to main content
      </a>

      <Sidebar
        activeScreen={activeScreen}
        onNavigate={setActiveScreen}
        activeWorkspace={activeWorkspace}
        backendHealthy={backendHealthy}
        runtimeLabel={runtime.isDesktop ? "Windows Desktop" : "Web Mode"}
      />

      <main id="main-content" className="main-pane" tabIndex={-1}>
        {bootError && backendHealthy === false ? (
          <div role="alert" className="alert alert-danger" style={{ marginBottom: "1rem" }}>
            <div>
              <strong>Local Backend Unreachable:</strong> {bootError}
            </div>
          </div>
        ) : null}

        {activeScreen === "dashboard" ? (
          <DashboardPage
            workspaces={workspaces}
            activeWorkspace={activeWorkspace}
            onSelectWorkspace={(id) => setActiveWorkspaceId(id)}
            onWorkspacesChanged={loadWorkspaces}
            onOpenViewer={(docId) => openViewer({ documentId: docId, pageNumber: 1 })}
            onOpenIntelligence={openIntelligence}
          />
        ) : activeScreen === "library" ? (
          <LibraryPage
            activeWorkspace={activeWorkspace}
            onOpenViewer={(docId) => openViewer({ documentId: docId, pageNumber: 1 })}
            onOpenIntelligence={openIntelligence}
          />
        ) : activeScreen === "viewer" ? (
          <DocumentViewerPage
            activeWorkspace={activeWorkspace}
            navigationTarget={viewerTarget}
            onOpenIntelligence={openIntelligence}
          />
        ) : activeScreen === "intelligence" ? (
          <IntelligencePage
            activeWorkspace={activeWorkspace}
            initialDocumentId={intelligenceDocId}
            requireConsent={requireConsent}
            sessionConsentGranted={sessionConsentGranted}
            onGrantSessionConsent={() => setSessionConsentGranted(true)}
            onOpenViewer={openViewer}
          />
        ) : activeScreen === "workspace" ? (
          <MultiDocWorkspacePage
            activeWorkspace={activeWorkspace}
            requireConsent={requireConsent}
            sessionConsentGranted={sessionConsentGranted}
            onGrantSessionConsent={() => setSessionConsentGranted(true)}
            onOpenViewer={openViewer}
          />
        ) : (
          <SettingsPage onSettingsUpdated={handleSettingsUpdated} />
        )}
      </main>
    </div>
  );
}

export default App;
