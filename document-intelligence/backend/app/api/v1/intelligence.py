"""Grok-powered intelligence routes: summarization, Q&A, conversations, and comparison."""

from __future__ import annotations

from dataclasses import asdict, is_dataclass
import importlib
import inspect
import logging
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.deps import (
    get_app_settings,
    get_db_session,
    get_storage_backend_instance,
)
from app.core.config import Settings
from app.core.errors import (
    AppError,
    BadRequestError,
    DependencyUnavailableError,
    NotFoundError,
    PayloadTooLargeError,
    RateLimitedError,
    ValidationAppError,
)
from app.models.entities import (
    AppSetting,
    CollectionSummary,
    Conflict,
    Conversation,
    DocumentSummary,
    Workspace,
)
from app.schemas.intelligence import (
    AskQuestionRequest,
    CompareWorkspaceRequest,
    ConflictsListResponse,
    ConversationDetailResponse,
    ConversationListResponse,
    ConversationMessageDTO,
    ConversationSummaryDTO,
    GenerateSummaryRequest,
    SummaryListResponse,
)

logger = logging.getLogger(__name__)
router = APIRouter(tags=["intelligence"])


async def _maybe_await(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value


def _to_plain_data(obj: Any) -> Any:
    if isinstance(obj, BaseModel):
        return obj.model_dump(mode="json")
    if is_dataclass(obj) and not isinstance(obj, type):
        return asdict(obj)
    return obj


def _load_module(module_path: str) -> Any | None:
    try:
        return importlib.import_module(module_path)
    except ImportError:
        return None


def _build_optional_provider(model: str | None = None) -> Any | None:
    mod = _load_module("app.ai_providers.grok_provider")
    if mod is None:
        return None
    cls = getattr(mod, "GrokProvider", None)
    if cls is None:
        return None
    try:
        sig = inspect.signature(cls)
        kwargs: dict[str, Any] = {}
        pc = _load_module("app.ai_providers.provider_config")
        if (
            model
            and pc is not None
            and hasattr(pc, "ProviderSettings")
            and "settings" in sig.parameters
        ):
            kwargs["settings"] = pc.ProviderSettings(default_model=model)
        elif model and "model" in sig.parameters:
            kwargs["model"] = model
        return cls(**kwargs)
    except Exception:
        return None


async def _require_workspace(db: AsyncSession, workspace_id: UUID) -> Workspace:
    ws = await db.get(Workspace, workspace_id)
    if ws is None:
        raise NotFoundError(f"Workspace {workspace_id} not found.")
    return ws


async def _get_selected_model(db: AsyncSession, settings: Settings) -> str:
    row = await db.get(AppSetting, "selected_model")
    if row is not None and isinstance(row.value, str) and row.value.strip():
        return row.value.strip()
    return settings.XAI_DEFAULT_MODEL


async def _enforce_transmission_consent(
    db: AsyncSession,
    *,
    transmission_consent: bool,
) -> None:
    row = await db.get(AppSetting, "require_transmission_consent")
    required = True if row is None else bool(row.value)
    if required and not transmission_consent:
        raise ValidationAppError(
            "Explicit transmission_consent=true is required before sending document content to xAI Grok.",
            details=[
                {
                    "field": "transmission_consent",
                    "issue": "Must be true when require_transmission_consent is enabled.",
                }
            ],
        )


def _translate_ai_exception(exc: Exception) -> AppError:
    if isinstance(exc, AppError):
        return exc
    name = type(exc).__name__
    msg = str(exc) or name
    if "Authentication" in name:
        return BadRequestError(msg)
    if "RateLimit" in name:
        return RateLimitedError(msg)
    if "PayloadTooLarge" in name:
        return PayloadTooLargeError(msg)
    if "Validation" in name or isinstance(exc, ValueError):
        return ValidationAppError(msg)
    if isinstance(exc, (LookupError, FileNotFoundError)) or "NotFound" in name:
        return NotFoundError(msg)
    if "Timeout" in name or "AIProvider" in name or "Provider" in name:
        return DependencyUnavailableError(msg)
    return DependencyUnavailableError(f"AI service failed: {msg}")


async def _invoke_agent3(
    fn: Any,
    candidate_kwargs: dict[str, Any],
) -> Any:
    sig = inspect.signature(fn)
    accepts_varkw = any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
    )
    if accepts_varkw:
        kwargs = {k: v for k, v in candidate_kwargs.items() if v is not None or k in sig.parameters}
    else:
        kwargs = {
            k: v for k, v in candidate_kwargs.items() if k in sig.parameters
        }
    try:
        result = await _maybe_await(fn(**kwargs))
        return _to_plain_data(result)
    except AppError:
        raise
    except Exception as exc:
        raise _translate_ai_exception(exc) from exc


@router.post(
    "/summaries/generate",
    status_code=200,
    summary="Generate an evidence-grounded summary via xAI Grok",
)
async def generate_summary(
    payload: GenerateSummaryRequest,
    db: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
) -> Any:
    """Generate a structured, locally verified summary for a workspace or selected documents."""
    await _require_workspace(db, payload.workspace_id)
    await _enforce_transmission_consent(
        db, transmission_consent=payload.transmission_consent
    )

    mod = _load_module("app.services.summarization.grok_summarizer")
    fn = getattr(mod, "generate_summary", None) if mod is not None else None
    if fn is None:
        raise DependencyUnavailableError(
            "Summarization service (grok_summarizer) is not available."
        )

    resolved_doc_ids = payload.document_ids
    if not resolved_doc_ids and payload.document_id is not None:
        resolved_doc_ids = [payload.document_id]

    selected_model = await _get_selected_model(db, settings)
    provider = _build_optional_provider(selected_model)

    candidates: dict[str, Any] = {
        "db": db,
        "session": db,
        "workspace_id": payload.workspace_id,
        "document_id": payload.document_id,
        "document_ids": resolved_doc_ids,
        "detail_level": payload.detail_level,
        "title": payload.title,
        "transmission_consent": payload.transmission_consent,
        "model": selected_model,
        "storage": get_storage_backend_instance(),
    }
    if provider is not None:
        candidates["provider"] = provider

    return await _invoke_agent3(fn, candidates)


@router.get(
    "/summaries",
    status_code=200,
    summary="List persisted summaries",
)
async def list_summaries(
    workspace_id: UUID | None = Query(default=None),
    document_id: UUID | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: AsyncSession = Depends(get_db_session),
) -> Any:
    """List persisted document or collection summaries for reload."""
    mod = _load_module("app.services.summarization.grok_summarizer")
    fn = getattr(mod, "list_summaries", None) if mod is not None else None
    if fn is not None:
        return await _invoke_agent3(
            fn,
            {
                "db": db,
                "session": db,
                "workspace_id": workspace_id,
                "document_id": document_id,
                "limit": limit,
                "offset": offset,
            },
        )

    # Clean ORM read fallback
    items: list[dict[str, Any]] = []
    if document_id is not None:
        stmt = select(DocumentSummary).where(DocumentSummary.document_id == document_id)
        if workspace_id is not None:
            stmt = stmt.where(DocumentSummary.workspace_id == workspace_id)
        rows = list(
            (
                await db.execute(
                    stmt.order_by(DocumentSummary.created_at.desc())
                    .offset(offset)
                    .limit(limit)
                )
            )
            .scalars()
            .all()
        )
        for row in rows:
            items.append(
                {
                    "summary_id": row.id,
                    "workspace_id": row.workspace_id,
                    "document_id": row.document_id,
                    "summary_level": row.summary_level,
                    "executive_summary": row.summary_text,
                    "structured_payload": row.structured_payload,
                    "verification_status": row.verification_status,
                    "created_at": row.created_at,
                }
            )
    else:
        stmt_c = select(CollectionSummary)
        if workspace_id is not None:
            stmt_c = stmt_c.where(CollectionSummary.workspace_id == workspace_id)
        rows_c = list(
            (
                await db.execute(
                    stmt_c.order_by(CollectionSummary.created_at.desc())
                    .offset(offset)
                    .limit(limit)
                )
            )
            .scalars()
            .all()
        )
        for row in rows_c:
            items.append(
                {
                    "summary_id": row.id,
                    "workspace_id": row.workspace_id,
                    "title": row.title,
                    "executive_summary": row.summary_text,
                    "structured_payload": row.structured_payload,
                    "verification_status": row.verification_status,
                    "model_name": row.model_name,
                    "created_at": row.created_at,
                }
            )
    return SummaryListResponse(summaries=items, total=len(items))


@router.get(
    "/summaries/{summary_id}",
    status_code=200,
    summary="Retrieve a persisted summary by ID",
)
async def get_summary(
    summary_id: UUID,
    db: AsyncSession = Depends(get_db_session),
) -> Any:
    """Retrieve a persisted document or collection summary by its UUID."""
    mod = _load_module("app.services.summarization.grok_summarizer")
    fn = getattr(mod, "get_summary", None) if mod is not None else None
    if fn is not None:
        result = await _invoke_agent3(
            fn,
            {"db": db, "session": db, "summary_id": summary_id},
        )
        if result is None:
            raise NotFoundError(f"Summary {summary_id} not found.")
        return result

    coll = await db.get(CollectionSummary, summary_id)
    if coll is not None:
        payload = dict(coll.structured_payload or {})
        payload.setdefault("summary_id", coll.id)
        payload.setdefault("workspace_id", coll.workspace_id)
        payload.setdefault("title", coll.title)
        payload.setdefault("executive_summary", coll.summary_text)
        payload.setdefault("verification_status", coll.verification_status)
        payload.setdefault("created_at", coll.created_at)
        return payload

    doc_sum = await db.get(DocumentSummary, summary_id)
    if doc_sum is not None:
        payload = dict(doc_sum.structured_payload or {})
        payload.setdefault("summary_id", doc_sum.id)
        payload.setdefault("workspace_id", doc_sum.workspace_id)
        payload.setdefault("document_id", doc_sum.document_id)
        payload.setdefault("executive_summary", doc_sum.summary_text)
        payload.setdefault("verification_status", doc_sum.verification_status)
        payload.setdefault("created_at", doc_sum.created_at)
        return payload

    raise NotFoundError(f"Summary {summary_id} not found.")


@router.post(
    "/questions/ask",
    status_code=200,
    summary="Ask a single-document or multi-document question via xAI Grok",
)
async def ask_question(
    payload: AskQuestionRequest,
    db: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
) -> Any:
    """Answer a grounded question across selected documents and persist conversation turn."""
    await _require_workspace(db, payload.workspace_id)
    await _enforce_transmission_consent(
        db, transmission_consent=payload.transmission_consent
    )

    mod = _load_module("app.services.evidence.grok_qa")
    fn = getattr(mod, "ask_question", None) if mod is not None else None
    if fn is None:
        raise DependencyUnavailableError(
            "Question-answering service (grok_qa) is not available."
        )

    selected_model = await _get_selected_model(db, settings)
    provider = _build_optional_provider(selected_model)

    candidates: dict[str, Any] = {
        "db": db,
        "session": db,
        "workspace_id": payload.workspace_id,
        "document_ids": payload.document_ids,
        "question": payload.question,
        "conversation_id": payload.conversation_id,
        "transmission_consent": payload.transmission_consent,
        "model": selected_model,
        "storage": get_storage_backend_instance(),
    }
    if provider is not None:
        candidates["provider"] = provider

    return await _invoke_agent3(fn, candidates)


@router.get(
    "/conversations",
    status_code=200,
    summary="List persisted Q&A conversations",
)
async def list_conversations(
    workspace_id: UUID | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: AsyncSession = Depends(get_db_session),
) -> Any:
    """List persisted Q&A conversations optionally filtered by workspace_id."""
    mod = _load_module("app.services.evidence.grok_qa")
    fn = getattr(mod, "list_conversations", None) if mod is not None else None
    if fn is not None:
        return await _invoke_agent3(
            fn,
            {
                "db": db,
                "session": db,
                "workspace_id": workspace_id,
                "limit": limit,
                "offset": offset,
            },
        )

    stmt = select(Conversation)
    if workspace_id is not None:
        stmt = stmt.where(Conversation.workspace_id == workspace_id)
    rows = list(
        (
            await db.execute(
                stmt.order_by(Conversation.updated_at.desc())
                .offset(offset)
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )
    return ConversationListResponse(
        conversations=[
            ConversationSummaryDTO.model_validate(conv) for conv in rows
        ]
    )


@router.get(
    "/conversations/{conversation_id}",
    status_code=200,
    summary="Retrieve a persisted conversation and its message history",
)
async def get_conversation(
    conversation_id: UUID,
    db: AsyncSession = Depends(get_db_session),
) -> Any:
    """Return a conversation with all ordered user and assistant messages."""
    mod = _load_module("app.services.evidence.grok_qa")
    fn = getattr(mod, "get_conversation", None) if mod is not None else None
    if fn is not None:
        result = await _invoke_agent3(
            fn,
            {"db": db, "session": db, "conversation_id": conversation_id},
        )
        if result is None:
            raise NotFoundError(f"Conversation {conversation_id} not found.")
        return result

    conv = (
        await db.execute(
            select(Conversation)
            .options(selectinload(Conversation.messages))
            .where(Conversation.id == conversation_id)
        )
    ).scalar_one_or_none()
    if conv is None:
        raise NotFoundError(f"Conversation {conversation_id} not found.")

    return ConversationDetailResponse(
        id=conv.id,
        workspace_id=conv.workspace_id,
        scope_type=conv.scope_type,  # type: ignore[arg-type]
        document_ids=list(conv.document_ids or []),
        title=conv.title,
        created_at=conv.created_at,
        updated_at=conv.updated_at,
        messages=[ConversationMessageDTO.model_validate(m) for m in conv.messages],
    )


@router.post(
    "/workspaces/{workspace_id}/compare",
    status_code=200,
    summary="Compare documents and detect contradictions via xAI Grok",
)
async def compare_workspace_documents(
    workspace_id: UUID,
    payload: CompareWorkspaceRequest,
    db: AsyncSession = Depends(get_db_session),
    settings: Settings = Depends(get_app_settings),
) -> Any:
    """Run multi-document comparison and contradiction detection preserving both sources."""
    await _require_workspace(db, workspace_id)
    await _enforce_transmission_consent(
        db, transmission_consent=payload.transmission_consent
    )

    mod = _load_module("app.services.conflicts.grok_comparator")
    fn = (
        getattr(mod, "compare_and_detect_contradictions", None)
        if mod is not None
        else None
    )
    if fn is None:
        raise DependencyUnavailableError(
            "Comparison and conflict detection service (grok_comparator) is not available."
        )

    selected_model = await _get_selected_model(db, settings)
    provider = _build_optional_provider(selected_model)

    candidates: dict[str, Any] = {
        "db": db,
        "session": db,
        "workspace_id": workspace_id,
        "document_ids": payload.document_ids,
        "focus_topic": payload.focus_topic,
        "transmission_consent": payload.transmission_consent,
        "model": selected_model,
        "storage": get_storage_backend_instance(),
    }
    if provider is not None:
        candidates["provider"] = provider

    return await _invoke_agent3(fn, candidates)


@router.get(
    "/conflicts/{workspace_id}",
    status_code=200,
    summary="List persisted contradictions in a workspace",
)
async def list_workspace_conflicts(
    workspace_id: UUID,
    severity: Literal["CRITICAL", "HIGH", "MEDIUM", "LOW"] | None = Query(default=None),
    status: Literal["OPEN", "ACKNOWLEDGED", "RESOLVED_EXPLAINED"] | None = Query(
        default=None
    ),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: AsyncSession = Depends(get_db_session),
) -> Any:
    """List detected contradictions in a workspace preserving both evidence records."""
    await _require_workspace(db, workspace_id)

    mod = _load_module("app.services.conflicts.grok_comparator")
    fn = getattr(mod, "list_conflicts", None) if mod is not None else None
    if fn is not None:
        return await _invoke_agent3(
            fn,
            {
                "db": db,
                "session": db,
                "workspace_id": workspace_id,
                "severity": severity,
                "status": status,
                "resolution_status": status,
                "limit": limit,
                "offset": offset,
            },
        )

    stmt = (
        select(Conflict)
        .options(selectinload(Conflict.evidence_a), selectinload(Conflict.evidence_b))
        .where(Conflict.workspace_id == workspace_id)
    )
    if severity is not None:
        stmt = stmt.where(Conflict.severity == severity)
    if status is not None:
        stmt = stmt.where(Conflict.resolution_status == status)

    rows = list(
        (
            await db.execute(
                stmt.order_by(Conflict.created_at.desc()).offset(offset).limit(limit)
            )
        )
        .scalars()
        .all()
    )

    def _ev_dict(ev: Any) -> dict[str, Any] | None:
        if ev is None:
            return None
        return {
            "evidence_id": ev.evidence_id,
            "workspace_id": ev.workspace_id,
            "document_id": ev.document_id,
            "page_number": ev.page_number,
            "element_id": ev.element_id,
            "element_type": ev.element_type,
            "subject": ev.subject,
            "predicate": ev.predicate,
            "value": ev.value,
            "unit": ev.unit,
            "reporting_period": ev.reporting_period,
            "exact_source_text": ev.exact_source_text,
            "extraction_confidence": ev.extraction_confidence,
            "metadata": ev.metadata_,
        }

    return ConflictsListResponse(
        workspace_id=workspace_id,
        total=len(rows),
        conflicts=[
            {
                "id": c.id,
                "conflict_type": c.conflict_type,
                "detection_method": c.detection_method,
                "severity": c.severity,
                "description": c.description,
                "resolution_status": c.resolution_status,
                "evidence_a": _ev_dict(c.evidence_a),
                "evidence_b": _ev_dict(c.evidence_b),
                "metadata": c.metadata_,
            }
            for c in rows
        ],
    )
