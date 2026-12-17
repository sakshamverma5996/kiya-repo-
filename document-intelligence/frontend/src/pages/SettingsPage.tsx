import { useCallback, useEffect, useId, useState } from "react";
import type { FormEvent } from "react";
import {
  CheckCircle2,
  Eye,
  EyeOff,
  KeyRound,
  PlugZap,
  Save,
  Trash2,
} from "lucide-react";
import { apiClient, getRuntimeConfig } from "../api/client";
import { StatusBadge } from "../components/StatusBadge";
import type {
  AppSettingsResponse,
  TestGrokConnectionResponse,
} from "../types/api";
import { formatCostUsd, formatErrorMessage } from "../utils/format";

interface SettingsPageProps {
  onSettingsUpdated: (settings: AppSettingsResponse) => void;
}

export function SettingsPage({ onSettingsUpdated }: SettingsPageProps) {
  const apiKeyId = useId();
  const modelId = useId();
  const storageId = useId();
  const consentId = useId();
  const autoDeleteId = useId();

  const [settings, setSettings] = useState<AppSettingsResponse | null>(null);
  const [apiKeyInput, setApiKeyInput] = useState("");
  const [showKey, setShowKey] = useState(false);
  const [selectedModel, setSelectedModel] = useState("grok-4.7");
  const [storagePath, setStoragePath] = useState("");
  const [requireConsent, setRequireConsent] = useState(true);
  const [autoDeleteRemote, setAutoDeleteRemote] = useState(false);

  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState<TestGrokConnectionResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const runtime = getRuntimeConfig();

  const loadSettings = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await apiClient.getSettings();
      setSettings(res);
      setSelectedModel(res.selected_model);
      setStoragePath(res.storage_path);
      setRequireConsent(res.require_transmission_consent);
      setAutoDeleteRemote(res.auto_delete_remote_files);
      onSettingsUpdated(res);
    } catch (err) {
      setError(formatErrorMessage(err));
    } finally {
      setLoading(false);
    }
  }, [onSettingsUpdated]);

  useEffect(() => {
    void loadSettings();
  }, [loadSettings]);

  async function handleSave(e: FormEvent) {
    e.preventDefault();
    setSaving(true);
    setError(null);
    setNotice(null);
    try {
      const updated = await apiClient.updateSettings({
        selected_model: selectedModel,
        storage_path: storagePath.trim() || undefined,
        require_transmission_consent: requireConsent,
        auto_delete_remote_files: autoDeleteRemote,
        api_key: apiKeyInput.trim() ? apiKeyInput.trim() : undefined,
      });
      setSettings(updated);
      setApiKeyInput("");
      setShowKey(false);
      onSettingsUpdated(updated);
      setNotice("Settings saved securely.");
    } catch (err) {
      setError(formatErrorMessage(err));
    } finally {
      setSaving(false);
    }
  }

  async function handleClearApiKey() {
    setSaving(true);
    setError(null);
    setNotice(null);
    try {
      const updated = await apiClient.updateSettings({ clear_api_key: true });
      setSettings(updated);
      setApiKeyInput("");
      setTestResult(null);
      onSettingsUpdated(updated);
      setNotice("Stored xAI API key cleared.");
    } catch (err) {
      setError(formatErrorMessage(err));
    } finally {
      setSaving(false);
    }
  }

  async function handleTestConnection() {
    setTesting(true);
    setError(null);
    setTestResult(null);
    try {
      const res = await apiClient.testGrokConnection({
        api_key: apiKeyInput.trim() || undefined,
        model: selectedModel,
      });
      setTestResult(res);
    } catch (err) {
      setError(formatErrorMessage(err));
    } finally {
      setTesting(false);
    }
  }

  const availableModels =
    settings && settings.available_models.length > 0
      ? settings.available_models
      : ["grok-4.7", "grok-4", "grok-4-fast"];

  return (
    <div className="stack-md">
      <div className="page-header">
        <div>
          <h1>Settings &amp; Credentials</h1>
          <p className="page-subtitle">
            Manage xAI Grok credentials, model defaults, privacy controls, and local AppData paths.
          </p>
        </div>
      </div>

      {error ? (
        <div role="alert" className="alert alert-danger">
          {error}
        </div>
      ) : null}

      {notice ? (
        <div role="status" className="alert alert-success">
          <CheckCircle2 size={16} aria-hidden="true" />
          <span>{notice}</span>
        </div>
      ) : null}

      {loading && !settings ? (
        <div className="card">Loading settings...</div>
      ) : (
        <form onSubmit={handleSave} className="stack-md">
          {/* Grok API Key Card */}
          <section className="card stack-md">
            <div className="card-header" style={{ marginBottom: 0 }}>
              <h2 className="card-title">
                <KeyRound size={18} aria-hidden="true" />
                <span>xAI Grok API Key</span>
              </h2>
              {settings ? (
                <StatusBadge
                  value={
                    settings.api_key_configured
                      ? `CONFIGURED (...${settings.api_key_last4 || "****"})`
                      : "NOT CONFIGURED"
                  }
                />
              ) : null}
            </div>

            <div className="field-hint">
              Stored in <strong>{settings?.credential_backend || "Windows Credential Manager"}</strong>.
              Secrets are never stored in SQLite or re-displayed in the UI.
            </div>

            <div className="field">
              <label htmlFor={apiKeyId}>
                {settings?.api_key_configured ? "Replace xAI API Key" : "Enter xAI API Key"}
              </label>
              <div style={{ display: "flex", gap: "0.5rem", alignItems: "center" }}>
                <input
                  id={apiKeyId}
                  name="api_key"
                  type={showKey ? "text" : "password"}
                  className="input"
                  style={{ flex: 1 }}
                  value={apiKeyInput}
                  onChange={(e) => setApiKeyInput(e.target.value)}
                  autoComplete="new-password"
                  autoCorrect="off"
                  autoCapitalize="none"
                  spellCheck={false}
                  placeholder={
                    settings?.api_key_configured
                      ? `Current key ends in ••••${settings.api_key_last4 || ""}`
                      : "xai-..."
                  }
                />
                <button
                  type="button"
                  className="btn"
                  aria-pressed={showKey}
                  aria-label={showKey ? "Hide API key input" : "Show API key input"}
                  onClick={() => setShowKey((s) => !s)}
                >
                  {showKey ? <EyeOff size={15} aria-hidden="true" /> : <Eye size={15} aria-hidden="true" />}
                </button>
              </div>
            </div>

            <div style={{ display: "flex", flexWrap: "wrap", gap: "0.65rem" }}>
              <button
                type="button"
                className="btn"
                disabled={testing || (!apiKeyInput.trim() && !settings?.api_key_configured)}
                onClick={() => void handleTestConnection()}
              >
                <PlugZap size={15} aria-hidden="true" />
                <span>{testing ? "Testing Connection..." : "Test Connection"}</span>
              </button>

              {settings?.api_key_configured ? (
                <button
                  type="button"
                  className="btn btn-danger"
                  disabled={saving}
                  onClick={() => void handleClearApiKey()}
                >
                  <Trash2 size={14} aria-hidden="true" />
                  <span>Clear Saved Key</span>
                </button>
              ) : null}
            </div>

            {testResult ? (
              <div
                role="status"
                className={`alert ${testResult.ok ? "alert-success" : "alert-danger"}`}
              >
                <div>
                  <strong>{testResult.ok ? "Connection Succeeded" : "Connection Failed"}</strong>{" "}
                  ({testResult.model} · {testResult.latency_ms} ms): {testResult.message}
                </div>
              </div>
            ) : null}
          </section>

          {/* Model & Privacy Controls */}
          <div className="grid-2">
            <section className="card stack-md">
              <h2 className="card-title">Model &amp; Privacy Controls</h2>

              <div className="field">
                <label htmlFor={modelId}>Default Grok Model</label>
                <select
                  id={modelId}
                  className="select"
                  value={selectedModel}
                  onChange={(e) => setSelectedModel(e.target.value)}
                >
                  {availableModels.map((m) => (
                    <option key={m} value={m}>
                      {m}
                    </option>
                  ))}
                </select>
              </div>

              <label className="checkbox-row" htmlFor={consentId}>
                <input
                  id={consentId}
                  type="checkbox"
                  checked={requireConsent}
                  onChange={(e) => setRequireConsent(e.target.checked)}
                />
                <span>
                  Require explicit xAI upload &amp; transmission consent dialog before sending data
                </span>
              </label>

              <label className="checkbox-row" htmlFor={autoDeleteId}>
                <input
                  id={autoDeleteId}
                  type="checkbox"
                  checked={autoDeleteRemote}
                  onChange={(e) => setAutoDeleteRemote(e.target.checked)}
                />
                <span>
                  Auto-delete uploaded remote xAI files after analysis completes
                </span>
              </label>
            </section>

            <section className="card stack-md">
              <h2 className="card-title">Usage Telemetry</h2>
              {settings ? (
                <div className="kpi-grid" style={{ marginBottom: 0 }}>
                  <div className="kpi-card">
                    <div className="kpi-label">Total Requests</div>
                    <div className="kpi-value">
                      {settings.usage_summary.total_requests.toLocaleString()}
                    </div>
                  </div>
                  <div className="kpi-card">
                    <div className="kpi-label">Total Tokens</div>
                    <div className="kpi-value">
                      {(settings.usage_summary.total_tokens ?? 0).toLocaleString()}
                    </div>
                    <div className="kpi-meta">
                      {(settings.usage_summary.total_input_tokens ?? 0).toLocaleString()} in ·{" "}
                      {(settings.usage_summary.total_output_tokens ?? 0).toLocaleString()} out ·{" "}
                      {(settings.usage_summary.total_cached_tokens ?? 0).toLocaleString()} cached
                    </div>
                  </div>
                  <div className="kpi-card">
                    <div className="kpi-label">Estimated Cost</div>
                    <div className="kpi-value">
                      {formatCostUsd(settings.usage_summary.total_estimated_cost_usd ?? 0)}
                    </div>
                  </div>
                </div>
              ) : null}
            </section>
          </div>

          {/* Local Storage & Runtime Diagnostics */}
          <section className="card stack-md">
            <h2 className="card-title">Local Storage &amp; Desktop Runtime Paths</h2>

            <div className="field">
              <label htmlFor={storageId}>Local Storage Path</label>
              <input
                id={storageId}
                type="text"
                className="input mono"
                value={storagePath}
                onChange={(e) => setStoragePath(e.target.value)}
              />
            </div>

            <div className="stack-sm" style={{ fontSize: "0.85rem" }}>
              <div>
                <strong>SQLite Database Path:</strong>{" "}
                <span className="mono">{settings?.database_path || "—"}</span>
              </div>
              <div>
                <strong>Execution Mode:</strong>{" "}
                <span className="mono">{settings?.execution_mode || "local"}</span>
              </div>
              <div>
                <strong>API Base URL:</strong>{" "}
                <span className="mono">{runtime.apiBaseUrl}</span>
              </div>
              {runtime.appDataDir ? (
                <div>
                  <strong>Windows AppData Directory:</strong>{" "}
                  <span className="mono">{runtime.appDataDir}</span>
                </div>
              ) : null}
            </div>

            <div style={{ display: "flex", justifyContent: "flex-end" }}>
              <button type="submit" className="btn btn-primary" disabled={saving}>
                <Save size={15} aria-hidden="true" />
                <span>{saving ? "Saving..." : "Save Settings"}</span>
              </button>
            </div>
          </section>
        </form>
      )}
    </div>
  );
}
