import { useEffect, useId, useRef, useState } from "react";
import type { FormEvent } from "react";

interface CreateWorkspaceDialogProps {
  open: boolean;
  busy: boolean;
  error: string | null;
  onSubmit: (name: string, description: string, ocrMode: "auto" | "always" | "never") => void;
  onCancel: () => void;
}

export function CreateWorkspaceDialog({
  open,
  busy,
  error,
  onSubmit,
  onCancel,
}: CreateWorkspaceDialogProps) {
  const dialogRef = useRef<HTMLDialogElement>(null);
  const titleId = useId();
  const nameId = useId();
  const descId = useId();
  const ocrId = useId();

  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [ocrMode, setOcrMode] = useState<"auto" | "always" | "never">("auto");
  const [touched, setTouched] = useState(false);

  useEffect(() => {
    const dialog = dialogRef.current;
    if (!dialog) return;
    if (open && !dialog.open) {
      setName("");
      setDescription("");
      setOcrMode("auto");
      setTouched(false);
      dialog.showModal();
    } else if (!open && dialog.open) {
      dialog.close();
    }
  }, [open]);

  const trimmedName = name.trim();
  const nameInvalid = touched && trimmedName.length === 0;

  function handleSubmit(e: FormEvent) {
    e.preventDefault();
    setTouched(true);
    if (!trimmedName) return;
    onSubmit(trimmedName, description.trim(), ocrMode);
  }

  return (
    <dialog
      ref={dialogRef}
      className="app-dialog"
      aria-labelledby={titleId}
      onClose={() => {
        const dialog = dialogRef.current;
        if (dialog) dialog.returnValue = "";
        if (open && !busy) onCancel();
      }}
    >
      <h1 id={titleId}>Create Workspace</h1>
      <form className="stack-md" onSubmit={handleSubmit} noValidate>
        <div className="field">
          <label htmlFor={nameId}>
            Workspace Name <span aria-hidden="true">*</span>
          </label>
          <input
            id={nameId}
            name="name"
            className="input"
            type="text"
            value={name}
            onChange={(e) => setName(e.target.value)}
            onBlur={() => setTouched(true)}
            required
            maxLength={255}
            aria-invalid={nameInvalid ? "true" : undefined}
            aria-describedby={nameInvalid ? `${nameId}-err` : undefined}
            autoFocus
            placeholder="e.g. Q4 Audit & Contracts"
          />
          {nameInvalid ? (
            <span id={`${nameId}-err`} className="field-hint" style={{ color: "#b91c1c" }}>
              Workspace name is required.
            </span>
          ) : null}
        </div>

        <div className="field">
          <label htmlFor={descId}>Description</label>
          <textarea
            id={descId}
            name="description"
            className="textarea"
            value={description}
            onChange={(e) => setDescription(e.target.value)}
            maxLength={2000}
            placeholder="Optional scope or project notes"
          />
        </div>

        <div className="field">
          <label htmlFor={ocrId}>OCR Mode</label>
          <select
            id={ocrId}
            name="ocr_mode"
            className="select"
            value={ocrMode}
            onChange={(e) => setOcrMode(e.target.value as "auto" | "always" | "never")}
          >
            <option value="auto">Auto (OCR scanned/image pages only)</option>
            <option value="always">Always run OCR on pages</option>
            <option value="never">Never run OCR (digital text only)</option>
          </select>
        </div>

        {error ? (
          <div role="alert" className="alert alert-danger">
            {error}
          </div>
        ) : null}

        <div className="dialog-actions">
          <button type="button" className="btn" onClick={onCancel} disabled={busy}>
            Cancel
          </button>
          <button type="submit" className="btn btn-primary" disabled={busy}>
            {busy ? "Creating..." : "Create Workspace"}
          </button>
        </div>
      </form>
    </dialog>
  );
}
