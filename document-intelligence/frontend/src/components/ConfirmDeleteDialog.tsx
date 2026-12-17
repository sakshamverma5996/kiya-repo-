import { useEffect, useId, useRef, useState } from "react";
import { Trash2 } from "lucide-react";
import type { DocumentLibraryItem } from "../types/api";

interface ConfirmDeleteDialogProps {
  document: DocumentLibraryItem | null;
  busy: boolean;
  onConfirm: (deleteRemoteFiles: boolean) => void;
  onCancel: () => void;
}

export function ConfirmDeleteDialog({
  document: doc,
  busy,
  onConfirm,
  onCancel,
}: ConfirmDeleteDialogProps) {
  const dialogRef = useRef<HTMLDialogElement>(null);
  const titleId = useId();
  const remoteCheckboxId = useId();
  const [deleteRemote, setDeleteRemote] = useState(true);

  useEffect(() => {
    const dialog = dialogRef.current;
    if (!dialog) return;
    if (doc && !dialog.open) {
      setDeleteRemote(true);
      dialog.showModal();
    } else if (!doc && dialog.open) {
      dialog.close();
    }
  }, [doc]);

  return (
    <dialog
      ref={dialogRef}
      className="app-dialog"
      aria-labelledby={titleId}
      onClose={() => {
        const dialog = dialogRef.current;
        if (dialog) dialog.returnValue = "";
        if (doc && !busy) onCancel();
      }}
    >
      <h1 id={titleId} style={{ display: "flex", alignItems: "center", gap: "0.5rem" }}>
        <Trash2 size={20} color="#b91c1c" aria-hidden="true" />
        <span>Delete Document</span>
      </h1>
      <p style={{ margin: "0.4rem 0 0.75rem", fontSize: "0.9rem", color: "#334155" }}>
        Permanently delete <strong>{doc?.filename}</strong> from your local SQLite database,
        extracted index, and local AppData storage? This cannot be undone.
      </p>

      <div
        style={{
          background: "#f8fafc",
          border: "1px solid #e2e8f0",
          borderRadius: "6px",
          padding: "0.65rem 0.8rem",
        }}
      >
        <label className="checkbox-row" htmlFor={remoteCheckboxId}>
          <input
            id={remoteCheckboxId}
            type="checkbox"
            checked={deleteRemote}
            onChange={(e) => setDeleteRemote(e.target.checked)}
            disabled={busy}
          />
          <span>
            Also delete tracked remote xAI files (<span className="mono">DELETE /v1/files</span>)
          </span>
        </label>
        <div className="field-hint" style={{ marginTop: "0.25rem", marginInlineStart: "1.45rem" }}>
          Uncheck if you only want to delete local copies or keep remote file cleanup separate.
        </div>
      </div>

      <div className="dialog-actions">
        <button type="button" className="btn" onClick={onCancel} disabled={busy} autoFocus>
          Cancel
        </button>
        <button
          type="button"
          className="btn btn-danger"
          disabled={busy}
          onClick={() => onConfirm(deleteRemote)}
        >
          {busy ? "Deleting..." : "Delete Document"}
        </button>
      </div>
    </dialog>
  );
}
