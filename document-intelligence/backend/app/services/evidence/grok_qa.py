"""Grok-powered single-doc and multi-doc Q&A with conversation memory and CitationValidator."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import logging
import time
from typing import Any, Sequence
import uuid
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai_providers.base import AIProvider, AIUsageMetrics
from app.ai_providers.exceptions import AIProviderError, AIValidationError
from app.models.entities import Citation, Claim
from app.services.document.storage import StorageBackend
from app.services.verification.citation_validator import (
    CitationValidator,
    VerifiedCitation,
    build_document_context,
)
from app.services.verification.persistence_helpers import (
    ensure_transmission_consent,
    get_optional_entity,
    log_ai_usage,
    resolve_ai_provider,
    resolve_workspace_documents,
)

logger = logging.getLogger(__name__)

_QA_CITATION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "document_id",
        "filename",
        "page_number",
        "sheet_name",
        "cell_ref",
        "quoted_text",
    ],
    "properties": {
        "document_id": {"type": "string"},
        "filename": {"type": "string"},
        "page_number": {"type": ["integer", "null"]},
        "sheet_name": {"type": ["string", "null"]},
        "cell_ref": {"type": ["string", "null"]},
        "quoted_text": {"type": "string"},
    },
}

QA_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["answer_text", "insufficient_evidence", "claims", "citations"],
    "properties": {
        "answer_text": {"type": "string"},
        "insufficient_evidence": {"type": "boolean"},
        "claims": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["claim_text", "citations"],
                "properties": {
                    "claim_text": {"type": "string"},
                    "citations": {"type": "array", "items": _QA_CITATION_SCHEMA},
                },
            },
        },
        "citations": {"type": "array", "items": _QA_CITATION_SCHEMA},
    },
}


def _dedupe_verified_citations(citations: list[VerifiedCitation]) -> list[VerifiedCitation]:
    seen: set[tuple[str, int | None, str | None, str]] = set()
    unique: list[VerifiedCitation] = []
    for c in citations:
        key = (
            str(c.document_id or c.raw_document_id),
            c.page_number,
            c.cell_ref,
            c.quoted_text.strip(),
        )
        if key not in seen:
            seen.add(key)
            unique.append(c)
    return unique


async def _load_conversation_and_history(
    db: AsyncSession,
    *,
    workspace_id: UUID,
    conversation_id: UUID | None,
    max_history_turns: int,
) -> tuple[Any | None, list[Any]]:
    conv_cls = get_optional_entity("Conversation")
    msg_cls = get_optional_entity("ConversationMessage")
    if conv_cls is None:
        return None, []
    if conversation_id is None:
        return None, []

    try:
        async with db.begin_nested():
            conv = (
                await db.execute(select(conv_cls).where(conv_cls.id == conversation_id))
            ).scalar_one_or_none()
    except Exception as exc:
        logger.debug("Conversation lookup skipped (%s)", type(exc).__name__)
        return None, []

    if conv is None:
        raise AIValidationError(
            f"Conversation {conversation_id} was not found.",
            status_code=404,
            details={"conversation_id": str(conversation_id)},
        )
    if conv.workspace_id != workspace_id:
        raise AIValidationError(
            f"Conversation {conversation_id} does not belong to workspace {workspace_id}.",
            status_code=404,
        )

    history: list[Any] = []
    if msg_cls is not None and max_history_turns > 0:
        try:
            async with db.begin_nested():
                rows = list(
                    (
                        await db.execute(
                            select(msg_cls)
                            .where(msg_cls.conversation_id == conversation_id)
                            .order_by(msg_cls.created_at.asc())
                        )
                    )
                    .scalars()
                    .all()
                )
                history = rows[-(max_history_turns * 2) :]
        except Exception as exc:
            logger.debug("ConversationMessage history skipped (%s)", type(exc).__name__)
    return conv, history


async def ask_question(
    db: AsyncSession,
    *,
    workspace_id: UUID,
    document_ids: Sequence[UUID | str] | None = None,
    question: str,
    conversation_id: UUID | None = None,
    transmission_consent: bool = False,
    provider: AIProvider | None = None,
    model: str | None = None,
    storage: StorageBackend | None = None,
    max_history_turns: int = 8,
    auto_commit: bool = True,
) -> dict[str, Any]:
    """Answer a single-doc or multi-doc question using Grok + bounded history + CitationValidator."""
    started = time.perf_counter()
    cleaned_question = (question or "").strip()
    if len(cleaned_question) < 1:
        raise AIValidationError("question must be a non-empty string.")
    if len(cleaned_question) > 4000:
        raise AIValidationError("question exceeds maximum length of 4000 characters.")

    await ensure_transmission_consent(db, transmission_consent)

    existing_conv, prior_messages = await _load_conversation_and_history(
        db,
        workspace_id=workspace_id,
        conversation_id=conversation_id,
        max_history_turns=max_history_turns,
    )

    effective_doc_ids: Sequence[UUID | str] | None = document_ids
    if not effective_doc_ids and existing_conv is not None:
        conv_doc_ids = getattr(existing_conv, "document_ids", None)
        if conv_doc_ids:
            effective_doc_ids = list(conv_doc_ids)

    docs = await resolve_workspace_documents(db, workspace_id, effective_doc_ids, min_documents=1)
    ordered_doc_ids = [d.id for d in docs]
    allowed_doc_set = set(ordered_doc_ids)
    operation = "QA" if len(ordered_doc_ids) == 1 else "MULTI_DOC_QA"

    active_provider = resolve_ai_provider(provider, model=model)
    context_bundle = await build_document_context(
        db,
        ordered_doc_ids,
        provider=active_provider,
        storage=storage,
        transmission_consent=transmission_consent,
    )

    conv_id = existing_conv.id if existing_conv is not None else (conversation_id or uuid.uuid4())
    doc_manifest = "\n".join(
        f"- document_id={m.document_id} | filename={m.filename} | pages={m.page_count} | mode={m.dispatch_strategy}"
        for m in context_bundle.documents
    )

    system_prompt = (
        "You are a strict evidence-first Document Intelligence Q&A assistant. "
        "Answer the user's question ONLY using facts explicitly present in the provided documents. "
        "Every factual claim must include exact citations referencing `document_id`, `filename`, "
        "`page_number` (1-based), optional `sheet_name` and `cell_ref`, and a verbatim `quoted_text` "
        "copied directly from that page. "
        "If the provided documents do not contain enough evidence to answer the question reliably, "
        "set `insufficient_evidence` to true, explain honestly what information is missing, "
        "and return empty citations instead of guessing or inventing page numbers.\n\n"
        f"Documents in scope:\n{doc_manifest}\n\n"
        f"Page-tagged document context:\n{context_bundle.context_text}"
    )

    messages: list[dict[str, Any]] = [{"role": "system", "content": system_prompt}]
    for msg in prior_messages:
        role = str(getattr(msg, "role", "user"))
        if role not in {"user", "assistant"}:
            continue
        content = str(getattr(msg, "content", "") or "").strip()
        if content:
            messages.append({"role": role, "content": content})
    messages.append({"role": "user", "content": cleaned_question})

    try:
        ai_response = await active_provider.generate_response(
            messages=messages,
            model=model,
            file_ids=context_bundle.file_ids or None,
            json_schema=QA_JSON_SCHEMA,
            schema_name="qa_answer_response",
            prompt_cache_key=str(conv_id),
            temperature=0.1,
        )
    except AIProviderError as exc:
        await log_ai_usage(
            db,
            workspace_id=workspace_id,
            document_id=ordered_doc_ids[0] if len(ordered_doc_ids) == 1 else None,
            operation=operation,
            usage=AIUsageMetrics(provider=active_provider.provider_name, model=model or "grok-4.7"),
            status="ERROR",
            error_code=exc.error_code,
        )
        if auto_commit:
            await db.commit()
        raise

    parsed: dict[str, Any]
    if isinstance(ai_response.parsed_json, dict):
        parsed = dict(ai_response.parsed_json)
    else:
        try:
            loaded = json.loads(ai_response.text)
            if not isinstance(loaded, dict):
                raise AIValidationError("Grok Q&A output was not a JSON object.")
            parsed = loaded
        except json.JSONDecodeError as exc:
            raise AIValidationError(f"Grok Q&A output was not valid JSON: {exc.msg}") from exc

    answer_text = str(parsed.get("answer_text") or "").strip()
    insufficient_evidence = bool(parsed.get("insufficient_evidence", False))

    raw_claims = parsed.get("claims")
    if not isinstance(raw_claims, list):
        raw_claims = []
    raw_top_citations = parsed.get("citations")
    if not isinstance(raw_top_citations, list):
        raw_top_citations = []

    all_raw_cits: list[dict[str, Any]] = []
    claim_cit_ranges: list[tuple[str, int, int]] = []

    for cl in raw_claims:
        if not isinstance(cl, dict):
            continue
        ctext = str(cl.get("claim_text") or "").strip()
        ccits = [c for c in (cl.get("citations") or []) if isinstance(c, dict)]
        start_idx = len(all_raw_cits)
        all_raw_cits.extend(ccits)
        end_idx = len(all_raw_cits)
        if ctext:
            claim_cit_ranges.append((ctext, start_idx, end_idx))

    top_start = len(all_raw_cits)
    top_dict_cits = [c for c in raw_top_citations if isinstance(c, dict)]
    all_raw_cits.extend(top_dict_cits)
    top_end = len(all_raw_cits)

    verified_all = await CitationValidator.validate_citations(
        db, all_raw_cits, allowed_doc_ids=allowed_doc_set
    )

    verified_claims_out: list[dict[str, Any]] = []
    claim_persistence_specs: list[tuple[UUID, str, str, float, list[VerifiedCitation]]] = []

    for ctext, s_idx, e_idx in claim_cit_ranges:
        cits = verified_all[s_idx:e_idx]
        if cits and all(c.verification_status == "VERIFIED" for c in cits):
            c_status = "VERIFIED"
            c_conf = round(sum(c.support_score for c in cits) / len(cits), 4)
        elif any(c.verification_status in {"VERIFIED", "PARTIALLY_SUPPORTED"} for c in cits):
            c_status = "PARTIALLY_SUPPORTED"
            c_conf = round(sum(c.support_score for c in cits) / len(cits), 4)
        else:
            c_status = "UNSUPPORTED"
            c_conf = 0.0

        cid = uuid.uuid4()
        claim_persistence_specs.append((cid, ctext, c_status, c_conf, cits))
        verified_claims_out.append(
            {
                "claim_id": cid,
                "claim_text": ctext,
                "verification_status": c_status,
                "confidence": c_conf,
                "citations": [c.model_dump(mode="json") for c in cits],
            }
        )

    combined_verified = _dedupe_verified_citations(verified_all)
    grounded_cits = [
        c
        for c in combined_verified
        if c.verification_status in {"VERIFIED", "PARTIALLY_SUPPORTED"}
    ]

    # Integrity guardrail: never pretend an answer has sufficient evidence when citations fail grounding
    if not insufficient_evidence and not grounded_cits:
        insufficient_evidence = True
        if verified_all:
            answer_text = (
                "Insufficient grounded evidence in the selected documents to verify an answer. "
                "The candidate citations could not be confirmed against persisted document pages."
            )
        elif not answer_text:
            answer_text = "Insufficient evidence in the selected documents to answer this question."

    if not answer_text:
        answer_text = "Insufficient evidence in the selected documents to answer this question."

    assistant_msg_id = uuid.uuid4()
    conv_cls = get_optional_entity("Conversation")
    msg_cls = get_optional_entity("ConversationMessage")
    serialized_citations = [c.model_dump(mode="json") for c in combined_verified]
    usage_dict = ai_response.usage.model_dump(mode="json")
    usage_dict["prompt_tokens"] = ai_response.usage.input_tokens
    usage_dict["completion_tokens"] = ai_response.usage.output_tokens

    if conv_cls is not None:
        try:
            async with db.begin_nested():
                if existing_conv is None:
                    conv_row = conv_cls(
                        id=conv_id,
                        workspace_id=workspace_id,
                        scope_type="DOCUMENT" if len(ordered_doc_ids) == 1 else "MULTI_DOCUMENT",
                        document_ids=ordered_doc_ids,
                        title=cleaned_question[:120],
                    )
                    db.add(conv_row)
                    await db.flush()
                else:
                    existing_conv.updated_at = datetime.now(timezone.utc)

                if msg_cls is not None:
                    user_msg = msg_cls(
                        id=uuid.uuid4(),
                        conversation_id=conv_id,
                        role="user",
                        content=cleaned_question,
                        insufficient_evidence=False,
                        citations=[],
                        usage={},
                    )
                    assistant_msg = msg_cls(
                        id=assistant_msg_id,
                        conversation_id=conv_id,
                        role="assistant",
                        content=answer_text,
                        insufficient_evidence=insufficient_evidence,
                        citations=serialized_citations,
                        usage=usage_dict,
                    )
                    db.add(user_msg)
                    db.add(assistant_msg)
                    await db.flush()
        except Exception as exc:
            logger.debug("Skipping Conversation persistence (%s)", type(exc).__name__)

    # Persist Claim + Citation rows for grounded claims (polymorphic QA_ANSWER parent)
    if not claim_persistence_specs and grounded_cits:
        claim_persistence_specs.append(
            (
                uuid.uuid4(),
                answer_text[:500],
                "VERIFIED"
                if all(c.verification_status == "VERIFIED" for c in grounded_cits)
                else "PARTIALLY_SUPPORTED",
                round(sum(c.support_score for c in grounded_cits) / len(grounded_cits), 4),
                grounded_cits,
            )
        )

    for idx, (claim_id, ctext, c_status, c_conf, cits) in enumerate(claim_persistence_specs):
        claim_row = Claim(
            id=claim_id,
            workspace_id=workspace_id,
            source_type="QA_ANSWER",
            source_id=assistant_msg_id,
            collection_summary_id=None,
            document_summary_id=None,
            claim_index=idx,
            claim_text=ctext,
            verification_status=c_status,
            confidence=c_conf,
        )
        db.add(claim_row)
        await db.flush()

        for vcit in cits:
            if (
                vcit.document_id is None
                or vcit.page_id is None
                or vcit.page_number is None
                or vcit.page_number < 1
            ):
                continue
            loc_meta = dict(vcit.location_metadata)
            loc_meta["verification_status"] = vcit.verification_status
            loc_meta["filename"] = vcit.filename
            db.add(
                Citation(
                    workspace_id=workspace_id,
                    claim_id=claim_id,
                    document_id=vcit.document_id,
                    page_id=vcit.page_id,
                    element_id=vcit.element_id,
                    page_number=vcit.page_number,
                    quoted_text=vcit.quoted_text or "(empty quote)",
                    location_metadata=loc_meta,
                    support_score=vcit.support_score,
                )
            )

    await log_ai_usage(
        db,
        workspace_id=workspace_id,
        document_id=ordered_doc_ids[0] if len(ordered_doc_ids) == 1 else None,
        operation=operation,
        usage=ai_response.usage,
        status="SUCCESS",
    )

    if auto_commit:
        await db.commit()
    else:
        await db.flush()

    total_latency_ms = int((time.perf_counter() - started) * 1000)
    return {
        "conversation_id": conv_id,
        "message_id": assistant_msg_id,
        "workspace_id": workspace_id,
        "document_ids": ordered_doc_ids,
        "question": cleaned_question,
        "answer_text": answer_text,
        "insufficient_evidence": insufficient_evidence,
        "citations": serialized_citations,
        "claims": verified_claims_out,
        "usage": usage_dict,
        "model": ai_response.model,
        "latency_ms": total_latency_ms,
    }


async def list_conversations(
    db: AsyncSession,
    *,
    workspace_id: UUID | None = None,
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any]:
    """List persisted Q&A conversations optionally filtered by workspace_id."""
    conv_cls = get_optional_entity("Conversation")
    if conv_cls is None:
        return {"conversations": []}
    try:
        async with db.begin_nested():
            stmt = select(conv_cls).order_by(conv_cls.updated_at.desc()).limit(limit).offset(offset)
            if workspace_id is not None:
                stmt = stmt.where(conv_cls.workspace_id == workspace_id)
            rows = list((await db.execute(stmt)).scalars().all())
            return {
                "conversations": [
                    {
                        "id": row.id,
                        "workspace_id": row.workspace_id,
                        "scope_type": row.scope_type,
                        "document_ids": list(row.document_ids or []),
                        "title": row.title,
                        "created_at": row.created_at,
                        "updated_at": row.updated_at,
                    }
                    for row in rows
                ]
            }
    except Exception as exc:
        logger.debug("list_conversations fallback (%s)", type(exc).__name__)
        return {"conversations": []}


async def get_conversation(
    db: AsyncSession,
    *,
    conversation_id: UUID,
    workspace_id: UUID | None = None,
) -> dict[str, Any] | None:
    """Retrieve a persisted Q&A conversation with ordered messages."""
    conv_cls = get_optional_entity("Conversation")
    msg_cls = get_optional_entity("ConversationMessage")
    if conv_cls is None:
        return None
    try:
        async with db.begin_nested():
            stmt = select(conv_cls).where(conv_cls.id == conversation_id)
            if workspace_id is not None:
                stmt = stmt.where(conv_cls.workspace_id == workspace_id)
            conv = (await db.execute(stmt)).scalar_one_or_none()
            if conv is None:
                return None

            messages: list[dict[str, Any]] = []
            if msg_cls is not None:
                msg_rows = list(
                    (
                        await db.execute(
                            select(msg_cls)
                            .where(msg_cls.conversation_id == conversation_id)
                            .order_by(msg_cls.created_at.asc())
                        )
                    )
                    .scalars()
                    .all()
                )
                messages = [
                    {
                        "id": m.id,
                        "conversation_id": m.conversation_id,
                        "role": m.role,
                        "content": m.content,
                        "insufficient_evidence": bool(getattr(m, "insufficient_evidence", False)),
                        "citations": list(getattr(m, "citations", None) or []),
                        "usage": dict(getattr(m, "usage", None) or {}),
                        "created_at": m.created_at,
                    }
                    for m in msg_rows
                ]

            return {
                "id": conv.id,
                "workspace_id": conv.workspace_id,
                "scope_type": conv.scope_type,
                "document_ids": list(conv.document_ids or []),
                "title": conv.title,
                "messages": messages,
                "created_at": conv.created_at,
                "updated_at": conv.updated_at,
            }
    except Exception as exc:
        logger.debug("get_conversation fallback (%s)", type(exc).__name__)
        return None
