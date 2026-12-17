"""Defensive ORM lookup, consent verification, and AI usage logging helpers."""

from __future__ import annotations

import importlib
import logging
from typing import Any, Sequence
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai_providers.base import AIProvider, AIUsageMetrics
from app.ai_providers.exceptions import AIValidationError
from app.ai_providers.grok_provider import GrokProvider
from app.ai_providers.provider_config import ProviderSettings
from app.models.entities import Document, Page, Workspace

logger = logging.getLogger(__name__)


def get_optional_entity(name: str) -> type[Any] | None:
    """Dynamically resolve optional Desktop/Grok ORM classes (e.g., AIUsageLog, Conversation)."""
    for mod_name in ("app.models.entities", "app.models"):
        try:
            mod = importlib.import_module(mod_name)
        except ImportError:
            continue
        cls = getattr(mod, name, None)
        if cls is not None:
            return cls
    return None


def resolve_ai_provider(
    provider: AIProvider | None = None,
    *,
    model: str | None = None,
) -> AIProvider:
    """Return an explicit provider or construct a default GrokProvider."""
    if provider is not None:
        return provider
    settings = ProviderSettings()
    if model and model.strip():
        settings = settings.model_copy(update={"default_model": model.strip()})
    return GrokProvider(settings=settings)


async def is_transmission_consent_required(db: AsyncSession) -> bool:
    """Check AppSetting('require_transmission_consent'), defaulting safely to True."""
    app_setting_cls = get_optional_entity("AppSetting")
    if app_setting_cls is None:
        return True
    try:
        async with db.begin_nested():
            stmt = select(app_setting_cls).where(
                app_setting_cls.key == "require_transmission_consent"
            )
            res = await db.execute(stmt)
            row = res.scalar_one_or_none()
            if row is not None and isinstance(row.value, dict) and "enabled" in row.value:
                return bool(row.value["enabled"])
            if row is not None and isinstance(row.value, bool):
                return bool(row.value)
    except Exception as exc:
        logger.debug("AppSetting lookup skipped (%s); defaulting consent=True", type(exc).__name__)
    return True


async def ensure_transmission_consent(db: AsyncSession, transmission_consent: bool) -> None:
    """Enforce explicit user consent before transmitting document data to xAI."""
    if transmission_consent:
        return
    if await is_transmission_consent_required(db):
        raise AIValidationError(
            "Explicit transmission_consent=true is required before sending document content to Grok.",
            status_code=400,
            details={"field": "transmission_consent"},
        )


async def resolve_workspace_documents(
    db: AsyncSession,
    workspace_id: UUID,
    document_ids: Sequence[UUID | str] | None = None,
    *,
    min_documents: int = 1,
) -> list[Document]:
    """Fetch and validate documents belonging to `workspace_id` that have extracted pages."""
    ws = (
        await db.execute(select(Workspace).where(Workspace.id == workspace_id))
    ).scalar_one_or_none()
    if ws is None:
        raise AIValidationError(
            f"Workspace {workspace_id} was not found.",
            status_code=404,
            details={"workspace_id": str(workspace_id)},
        )

    parsed_ids: list[UUID] = []
    if document_ids:
        seen: set[UUID] = set()
        for raw_id in document_ids:
            try:
                uid = raw_id if isinstance(raw_id, UUID) else UUID(str(raw_id))
            except (ValueError, TypeError) as exc:
                raise AIValidationError(f"Invalid document_id UUID: {raw_id!r}") from exc
            if uid not in seen:
                seen.add(uid)
                parsed_ids.append(uid)

    stmt = select(Document).where(Document.workspace_id == workspace_id)
    if parsed_ids:
        stmt = stmt.where(Document.id.in_(parsed_ids))
    else:
        stmt = stmt.where(Document.ingestion_status.in_(("INDEXED", "PARTIAL_SUCCESS")))
    stmt = stmt.order_by(Document.created_at.asc(), Document.id.asc())

    docs = list((await db.execute(stmt)).scalars().all())
    if parsed_ids:
        by_id = {doc.id: doc for doc in docs}
        missing = [str(uid) for uid in parsed_ids if uid not in by_id]
        if missing:
            raise AIValidationError(
                f"Document(s) not found in workspace {workspace_id}: {', '.join(missing)}",
                status_code=404,
                details={"missing_document_ids": missing},
            )
        docs = [by_id[uid] for uid in parsed_ids]

    if len(docs) < min_documents:
        raise AIValidationError(
            f"At least {min_documents} indexed document(s) required in workspace {workspace_id}.",
            status_code=422,
        )

    # Verify at least one extracted Page exists across the selected documents
    doc_ids = [doc.id for doc in docs]
    page_exists = (
        await db.execute(select(Page.id).where(Page.document_id.in_(doc_ids)).limit(1))
    ).scalar_one_or_none()
    if page_exists is None:
        raise AIValidationError(
            "Selected document(s) have zero extracted pages available for analysis.",
            status_code=422,
        )

    return docs


async def log_ai_usage(
    db: AsyncSession,
    *,
    workspace_id: UUID | None,
    document_id: UUID | None,
    operation: str,
    usage: AIUsageMetrics,
    status: str = "SUCCESS",
    error_code: str | None = None,
) -> None:
    """Persist an AIUsageLog row when the optional table exists, using a savepoint."""
    usage_log_cls = get_optional_entity("AIUsageLog")
    if usage_log_cls is None:
        return

    try:
        async with db.begin_nested():
            row = usage_log_cls(
                workspace_id=workspace_id,
                document_id=document_id,
                provider=usage.provider or "grok",
                model=usage.model or "grok-4.7",
                operation=operation,
                input_tokens=int(usage.input_tokens),
                cached_tokens=int(usage.cached_tokens),
                output_tokens=int(usage.output_tokens),
                reasoning_tokens=int(usage.reasoning_tokens),
                total_tokens=int(usage.total_tokens),
                estimated_cost_usd=float(usage.estimated_cost_usd),
                latency_ms=float(usage.latency_ms),
                status=status,
                error_code=error_code,
            )
            db.add(row)
            await db.flush()
    except Exception as exc:
        logger.debug("Skipping AIUsageLog persistence (%s): %s", operation, type(exc).__name__)
