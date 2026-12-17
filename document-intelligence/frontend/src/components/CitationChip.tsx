import { AlertTriangle, CheckCircle2, FileText } from "lucide-react";
import type { VerifiedCitationDTO, ViewerNavigationTarget } from "../types/api";

interface CitationChipProps {
  citation: VerifiedCitationDTO;
  onOpenViewer: (target: ViewerNavigationTarget) => void;
}

export function CitationChip({ citation, onOpenViewer }: CitationChipProps) {
  const label = citation.filename || citation.document_name || "Document";
  const page = citation.page_number ?? 1;
  const locationParts = [`p. ${page}`];
  if (citation.sheet_name) locationParts.push(citation.sheet_name);
  if (citation.cell_ref) locationParts.push(citation.cell_ref);

  const isUnsupported = citation.verification_status === "UNSUPPORTED";
  const isVerified = citation.verification_status === "VERIFIED";

  return (
    <button
      type="button"
      className={`citation-chip${isUnsupported ? " unverified" : ""}`}
      onClick={() =>
        onOpenViewer({
          documentId: citation.document_id,
          pageNumber: page,
          highlightText: citation.quoted_text,
        })
      }
      aria-label={`Open ${label} ${locationParts.join(" ")} in Document Viewer`}
    >
      {isVerified ? (
        <CheckCircle2 size={13} aria-hidden="true" />
      ) : isUnsupported ? (
        <AlertTriangle size={13} aria-hidden="true" />
      ) : (
        <FileText size={13} aria-hidden="true" />
      )}
      <span>
        {label} · {locationParts.join(" · ")}
      </span>
      {citation.verification_status ? (
        <span className="badge badge-neutral" style={{ padding: "0 0.35rem", fontSize: "0.68rem" }}>
          {citation.verification_status}
        </span>
      ) : null}
    </button>
  );
}
