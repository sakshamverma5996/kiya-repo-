"""Verification and citation grounding package."""

from app.services.verification.citation_validator import (
    CitationValidator,
    DocumentContextBundle,
    DocumentContextMeta,
    VerifiedCitation,
    build_document_context,
)
from app.services.verification.persistence_helpers import (
    ensure_transmission_consent,
    get_optional_entity,
    is_transmission_consent_required,
    log_ai_usage,
    resolve_ai_provider,
    resolve_workspace_documents,
)

__all__ = [
    "CitationValidator",
    "DocumentContextBundle",
    "DocumentContextMeta",
    "VerifiedCitation",
    "build_document_context",
    "ensure_transmission_consent",
    "get_optional_entity",
    "is_transmission_consent_required",
    "log_ai_usage",
    "resolve_ai_provider",
    "resolve_workspace_documents",
]
