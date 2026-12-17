import { useEffect, useId, useRef, useState } from "react";
import { ShieldAlert } from "lucide-react";

interface ConsentDialogProps {
  open: boolean;
  actionLabel: string;
  documentNames: string[];
  onConfirm: (rememberForSession: boolean) => void;
  onCancel: () => void;
}

export function ConsentDialog({
  open,
  actionLabel,
  documentNames,
  onConfirm,
  onCancel,
}: ConsentDialogProps) {
  const dialogRef = useRef<HTMLDialogElement>(null);
  const titleId = useId();
  const checkboxId = useId();
  const [remember, setRemember] = useState(false);

  useEffect(() => {
    const dialog = dialogRef.current;
    if (!dialog) return;
    if (open && !dialog.open) {
      setRemember(false);
      dialog.showModal();
    } else if (!open && dialog.open) {
      dialog.close();
    }
  }, [open]);

  return (
    <dialog
      ref={dialogRef}
      className="app-dialog"
      aria-labelledby={titleId}
      onClose={() => {
        const dialog = dialogRef.current;
        if (dialog) dialog.returnValue = "";
        if (open) onCancel();
      }}
    >
      <h1 id={titleId} style={{ display: "flex", alignItems: "center", gap: "0.5rem" }}>
        <ShieldAlert size={20} color="#b45309" aria-hidden="true" />
        <span>xAI Upload &amp; Transmission Consent</span>
      </h1>
      <p style={{ margin: "0.4rem 0 0.75rem", fontSize: "0.9rem", color: "#334155" }}>
        You are about to run <strong>{actionLabel}</strong> using the xAI Grok API (
        <span className="mono">https://api.x.ai/v1</span>). Relevant document text, excerpts, or
        original files will be transmitted securely over TLS to xAI for processing.
      </p>

      {documentNames.length > 0 ? (
        <div
          style={{
            background: "#f8fafc",
            border: "1px solid #e2e8f0",
            borderRadius: "6px",
            padding: "0.6rem 0.75rem",
            marginBottom: "0.85rem",
            maxHeight: "130px",
            overflowY: "auto",
            fontSize: "0.84rem",
          }}
        >
          <div style={{ fontWeight: 600, marginBottom: "0.25rem" }}>
            Documents included ({documentNames.length}):
          </div>
          <ul style={{ margin: 0, paddingInlineStart: "1.2rem" }}>
            {documentNames.map((name, i) => (
              <li key={`${name}-${i}`}>{name}</li>
            ))}
          </ul>
        </div>
      ) : null}

      <label className="checkbox-row" htmlFor={checkboxId}>
        <input
          id={checkboxId}
          type="checkbox"
          checked={remember}
          onChange={(e) => setRemember(e.target.checked)}
        />
        <span>Remember transmission consent for this desktop session</span>
      </label>

      <div className="dialog-actions">
        <button type="button" className="btn" onClick={onCancel} autoFocus>
          Cancel
        </button>
        <button
          type="button"
          className="btn btn-primary"
          onClick={() => onConfirm(remember)}
        >
          Confirm &amp; Send to xAI
        </button>
      </div>
    </dialog>
  );
}
