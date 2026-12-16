"""Structured logging configuration with request correlation IDs."""

from contextvars import ContextVar
from datetime import datetime, timezone
import json
import logging
from typing import Any

request_id_ctx: ContextVar[str] = ContextVar("request_id", default="-")

SAFE_OBSERVABILITY_FIELDS: tuple[str, ...] = (
    "job_id",
    "document_id",
    "task_id",
    "stage",
    "page_range",
    "retry_count",
    "failure_reason",
    "duration_ms",
)


class JsonLogFormatter(logging.Formatter):
    """Format log records as single-line JSON without leaking secrets or document contents."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "level": record.levelname,
            "logger": record.name,
            "request_id": request_id_ctx.get("-"),
            "message": record.getMessage(),
        }
        for field in SAFE_OBSERVABILITY_FIELDS:
            val = getattr(record, field, None)
            if val is not None:
                payload[field] = val
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


def configure_logging(level: str = "INFO") -> None:
    """Configure root logger with structured JSON output."""
    numeric_level = getattr(logging, level.upper(), logging.INFO)
    handler = logging.StreamHandler()
    handler.setFormatter(JsonLogFormatter())

    root_logger = logging.getLogger()
    root_logger.handlers.clear()
    root_logger.addHandler(handler)
    root_logger.setLevel(numeric_level)
