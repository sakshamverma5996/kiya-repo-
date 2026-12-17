import {
  BrainCircuit,
  FileSearch,
  FolderKanban,
  GitCompareArrows,
  LayoutDashboard,
  Library,
  Settings,
} from "lucide-react";
import type { AppScreen, WorkspaceResponse } from "../types/api";

interface SidebarProps {
  activeScreen: AppScreen;
  onNavigate: (screen: AppScreen) => void;
  activeWorkspace: WorkspaceResponse | null;
  backendHealthy: boolean | null;
  runtimeLabel: string;
}

const NAV_ITEMS: Array<{
  id: AppScreen;
  label: string;
  icon: typeof LayoutDashboard;
}> = [
  { id: "dashboard", label: "Dashboard", icon: LayoutDashboard },
  { id: "library", label: "Document Library", icon: Library },
  { id: "viewer", label: "Document Viewer", icon: FileSearch },
  { id: "intelligence", label: "Document Intelligence", icon: BrainCircuit },
  { id: "workspace", label: "Multi-Doc Workspace", icon: GitCompareArrows },
  { id: "settings", label: "Settings", icon: Settings },
];

export function Sidebar({
  activeScreen,
  onNavigate,
  activeWorkspace,
  backendHealthy,
  runtimeLabel,
}: SidebarProps) {
  return (
    <aside className="sidebar">
      <div className="sidebar-brand">
        <div className="sidebar-title-row">
          <div className="sidebar-brand-icon" aria-hidden="true">
            <FolderKanban size={18} />
          </div>
          <span>Document Intelligence</span>
        </div>
        <div className="sidebar-subtitle">
          <span>xAI Grok + Local Evidence</span>
          <span>{runtimeLabel}</span>
        </div>
      </div>

      <div className="sidebar-workspace">
        <div className="sidebar-workspace-label">Active Workspace</div>
        <div className="sidebar-workspace-name">
          {activeWorkspace ? activeWorkspace.name : "No workspace selected"}
        </div>
      </div>

      <nav className="sidebar-nav" aria-label="Primary">
        <ul>
          {NAV_ITEMS.map((item) => {
            const Icon = item.icon;
            const current = activeScreen === item.id;
            return (
              <li key={item.id}>
                <button
                  type="button"
                  className="nav-button"
                  aria-current={current ? "page" : undefined}
                  onClick={() => onNavigate(item.id)}
                >
                  <Icon size={17} aria-hidden="true" />
                  <span>{item.label}</span>
                </button>
              </li>
            );
          })}
        </ul>
      </nav>

      <div className="sidebar-footer">
        <div className="health-row">
          <span
            className={`health-dot ${
              backendHealthy === true ? "ok" : backendHealthy === false ? "error" : ""
            }`}
            aria-hidden="true"
          />
          <span>
            Local API:{" "}
            {backendHealthy === true
              ? "Connected"
              : backendHealthy === false
              ? "Unreachable"
              : "Checking..."}
          </span>
        </div>
        <div>Bound to 127.0.0.1</div>
      </div>
    </aside>
  );
}
