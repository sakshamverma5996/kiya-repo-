"""Explicit ProcessingJob lifecycle state machine and transition validation."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

TERMINAL_JOB_STATUSES: frozenset[str] = frozenset(
    {"COMPLETED", "PARTIAL_SUCCESS", "FAILED", "CANCELLED"}
)

NON_RETRYABLE_TERMINAL_STATUSES: frozenset[str] = frozenset(
    {"COMPLETED", "CANCELLED"}
)

ALLOWED_JOB_TRANSITIONS: dict[str, frozenset[str]] = {
    "QUEUED": frozenset({"RUNNING", "FAILED", "CANCELLED"}),
    "RUNNING": frozenset({"RUNNING", "COMPLETED", "PARTIAL_SUCCESS", "FAILED", "CANCELLED"}),
    "PARTIAL_SUCCESS": frozenset({"RUNNING"}),
    "FAILED": frozenset({"RUNNING"}),
    "COMPLETED": frozenset(),
    "CANCELLED": frozenset(),
}


class InvalidJobStateTransitionError(RuntimeError):
    """Raised when attempting an illegal ProcessingJob state transition."""

    def __init__(self, current_status: str, target_status: str) -> None:
        self.current_status = current_status
        self.target_status = target_status
        super().__init__(
            f"Invalid ProcessingJob state transition: {current_status!r} -> {target_status!r}"
        )


def validate_job_transition(current_status: str, target_status: str) -> None:
    """Ensure current_status -> target_status obeys the canonical lifecycle."""
    allowed = ALLOWED_JOB_TRANSITIONS.get(current_status)
    if allowed is None or target_status not in allowed:
        raise InvalidJobStateTransitionError(current_status, target_status)


def transition_job_state(
    job: Any,
    target_status: str,
    *,
    current_stage: str | None = None,
    progress_percent: float | None = None,
    total_units: int | None = None,
    processed_units: int | None = None,
    failed_units: int | None = None,
    error_details: dict[str, Any] | None = None,
    clear_error_details: bool = False,
) -> None:
    """Validate and apply a ProcessingJob state transition with timestamps."""
    current = str(job.status)
    validate_job_transition(current, target_status)

    now = datetime.now(timezone.utc)
    job.status = target_status
    if current_stage is not None:
        job.current_stage = current_stage
    if progress_percent is not None:
        job.progress_percent = max(0.0, min(100.0, float(progress_percent)))
    if total_units is not None:
        job.total_units = max(0, int(total_units))
    if processed_units is not None:
        job.processed_units = max(0, int(processed_units))
    if failed_units is not None:
        job.failed_units = max(0, int(failed_units))

    if target_status == "RUNNING":
        if getattr(job, "started_at", None) is None:
            job.started_at = now
        job.completed_at = None
    elif target_status in TERMINAL_JOB_STATUSES:
        job.completed_at = now

    if clear_error_details:
        job.error_details = None
    elif error_details is not None:
        job.error_details = error_details
