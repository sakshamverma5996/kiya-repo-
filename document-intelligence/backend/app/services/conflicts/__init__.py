"""Conflict detection and multi-document comparison services package."""

from app.services.conflicts.grok_comparator import (
    COMPARE_JSON_SCHEMA,
    compare_and_detect_contradictions,
    list_conflicts,
)

__all__ = [
    "COMPARE_JSON_SCHEMA",
    "compare_and_detect_contradictions",
    "list_conflicts",
]
