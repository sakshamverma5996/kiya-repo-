import type {
  ConflictSeverity,
  IngestionStatus,
  JobStatus,
  VerificationStatus,
} from "../types/api";

interface StatusBadgeProps {
  value: IngestionStatus | JobStatus | VerificationStatus | ConflictSeverity | string;
}

export function StatusBadge({ value }: StatusBadgeProps) {
  const upper = value.toUpperCase();
  let cls = "badge badge-neutral";

  if (
    upper === "INDEXED" ||
    upper === "COMPLETED" ||
    upper === "VERIFIED" ||
    upper === "OK"
  ) {
    cls = "badge badge-success";
  } else if (upper === "PROCESSING" || upper === "RUNNING" || upper === "QUEUED") {
    cls = "badge badge-info";
  } else if (
    upper === "PARTIAL_SUCCESS" ||
    upper === "PARTIALLY_SUPPORTED" ||
    upper === "MEDIUM" ||
    upper === "PENDING"
  ) {
    cls = "badge badge-warning";
  } else if (
    upper === "FAILED" ||
    upper === "UNSUPPORTED" ||
    upper === "CONFLICTING" ||
    upper === "CRITICAL" ||
    upper === "HIGH" ||
    upper === "CANCELLED"
  ) {
    cls = "badge badge-danger";
  }

  return <span className={cls}>{value.replace(/_/g, " ")}</span>;
}
